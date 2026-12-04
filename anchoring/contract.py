"""Contrat d'ancrage FedTrace v2 — version Python.

Ce module est le MIROIR EXACT du chaincode JavaScript (`fabric/chaincode/lib/fedtrace.js`) :
mêmes fonctions, mêmes clés, mêmes règles, mêmes codes d'erreur, dans le même ordre de
vérification. Il sert de moteur au registre local (hash-chaîné, sans infrastructure) : on valide
toute la logique ici, puis on la porte sur Fabric (progression recommandée par le sujet, §7).

Une série de « vecteurs de conformité » (tests/vectors/contract_vectors.json) est rejouée à la
fois par pytest (ce fichier) et par `node --test` (le chaincode) : si les deux moteurs donnent
exactement les mêmes réponses et le même état final, ils ont le même comportement.

Rien de personnel n'est jamais écrit : le contrat REFUSE tout champ qui n'est pas dans le schéma
(aucun moyen de glisser une donnée patient dans une transaction).

Clés du registre
    CLINICKEY:<clinique>                 clé publique de signature d'une clinique
    CONTRIB:<fed>:<round>:<clinique>     contribution (empreinte + signature) ; round sur 6 chiffres
    ROUND:<fed>:<round>                  enregistrement d'un round (modèle global, stratégie, retenues/écartées…)
    MODEL:<fed>:<empreinte>              index : quel round a produit ce modèle, certifié ou révoqué
    DECISION:<identifiant>               décision diagnostique (pseudonyme, empreintes du modèle et de l'explication)

Les données patient et les poids des modèles ne sont JAMAIS écrits : seulement des empreintes.
"""
from __future__ import annotations

import json
import re
from typing import Callable, Optional, Protocol

from anchoring import errors as E
from anchoring.errors import ContractError
from common import signing

# ---------------------------------------------------------------------------- constantes
AGGREGATOR_MSP = "AggregatorMSP"
CLINIC_MSP_RE = re.compile(r"^Clinic([0-9]{1,3})MSP$")
HASH_RE = re.compile(r"^[0-9a-f]{64}$")
PUBKEY_RE = re.compile(r"^[0-9a-f]{88}$")
SIG_RE = re.compile(r"^[0-9a-f]{128}$")
FED_RE = re.compile(r"^[A-Za-z0-9_.-]{1,40}$")
CLINIC_RE = re.compile(r"^clinic_[0-9]{1,3}$")
DECISION_RE = re.compile(r"^DEC-[0-9a-f]{16}$")
PSEUDONYM_RE = re.compile(r"^CASE-[0-9a-f]{16}$")
STRATEGY_RE = re.compile(r"^[a-z0-9_.-]{1,40}$")
PRIVACY_RE = re.compile(r"^[A-Za-z0-9 _.:=,+/-]{1,120}$")
TEXT_RE = re.compile(r"^[\x20-\x7e]{1,300}$")
METRIC_KEY_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,30}$")
METRIC_STR_RE = re.compile(r"^[A-Za-z0-9 _.:=,+/-]{1,40}$")
INT_RE = re.compile(r"^(0|[1-9][0-9]{0,9})$")
PROB_RE = re.compile(r"^(0|1|0\.[0-9]{1,9}|1\.0{1,9})$")

MAX_ROUND = 999999
MAX_CLINICS = 200
STATUSES = ("pending", "validated", "rejected")
HISTORY_PREFIXES = ("CLINICKEY:", "CONTRIB:", "ROUND:", "MODEL:", "DECISION:")

ROUND_FIELDS = {"round", "recordHash", "modelHash", "parentRound", "parentModelHash", "scalerHash",
                "strategy", "accepted", "rejected", "contributions", "metrics"}

PUBLIC_FUNCTIONS = (
    "WhoAmI", "RegisterClinicKey", "GetClinicKey", "AnchorContribution", "GetContribution", "AnchorRound",
    "GetRound", "ListRounds", "VerifyModel", "RevokeModel", "AnchorDecision", "UpdateDecisionStatus",
    "GetDecision", "VerifyDecision", "ListDecisions", "GetModelProvenance", "GetHistory", "GetSummary",
)


# ---------------------------------------------------------------------------- l'environnement d'exécution
class Stub(Protocol):
    """Ce que le moteur (registre local ou Fabric) met à disposition du contrat."""

    def get_state(self, key: str) -> Optional[str]: ...
    def put_state(self, key: str, value: str) -> None: ...
    def get_state_by_range(self, start: str, end: str) -> list: ...     # [(clé, valeur)] triées
    def get_history(self, key: str) -> list: ...                         # [{txId, timestamp, isDelete, value}]
    def tx_id(self) -> str: ...
    def tx_time(self) -> str: ...                                        # ISO 8601 UTC, millisecondes
    def caller_msp(self) -> str: ...


# ---------------------------------------------------------------------------- utilitaires
def stable(obj) -> str:
    """JSON canonique (clés triées, sans espace) : sert aux comparaisons et au stockage."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def _bad(msg: str) -> ContractError:
    return ContractError(E.E_BAD_ARGUMENT, msg)


def parse_json(text, name: str):
    def refuse(const):
        raise ValueError(const)
    try:
        return json.loads(text, parse_constant=refuse)
    except (ValueError, TypeError):
        raise _bad(f"{name} : JSON invalide")


def pad(n: int) -> str:
    return str(n).zfill(6)


def k_clinic_key(clinic: str) -> str:
    return f"CLINICKEY:{clinic}"


def k_contrib(fed: str, r: int, clinic: str) -> str:
    return f"CONTRIB:{fed}:{pad(r)}:{clinic}"


def k_contrib_prefix(fed: str, r: int) -> str:
    return f"CONTRIB:{fed}:{pad(r)}:"


def k_round(fed: str, r: int) -> str:
    return f"ROUND:{fed}:{pad(r)}"


def k_round_prefix(fed: str) -> str:
    return f"ROUND:{fed}:"


def k_model(fed: str, h: str) -> str:
    return f"MODEL:{fed}:{h}"


def k_decision(decision_id: str) -> str:
    return f"DECISION:{decision_id}"


def range_end(prefix: str) -> str:
    return prefix + "~"


def check_hash(value, name: str) -> str:
    h = str(value if value is not None else "").strip().lower()
    if not HASH_RE.match(h):
        raise _bad(f"{name} : empreinte SHA-256 (64 caractères hexadécimaux) attendue")
    return h


def check_int(value, name: str, minimum: int, maximum: int = MAX_ROUND) -> int:
    s = value if isinstance(value, str) else str(value)
    if not INT_RE.match(s):
        raise _bad(f"{name} : entier attendu")
    n = int(s)
    if n < minimum or n > maximum:
        raise _bad(f"{name} : entier entre {minimum} et {maximum} attendu")
    return n


def check_federation(value) -> str:
    s = str(value if value is not None else "")
    if not FED_RE.match(s):
        raise _bad("federationId : 1 à 40 caractères A-Z a-z 0-9 _ . -")
    return s


def check_clinic_id(value, name: str) -> str:
    s = str(value if value is not None else "")
    if not CLINIC_RE.match(s):
        raise _bad(f"{name} : identifiant de clinique attendu (clinic_N)")
    return s


def _is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _is_number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v == v and v not in (float("inf"), float("-inf"))


def same_content(a: dict, b: dict, fields) -> bool:
    return stable({f: a.get(f) for f in fields}) == stable({f: b.get(f) for f in fields})


# ---------------------------------------------------------------------------- le contrat
CONTRIB_FIELDS = ("federationId", "round", "clinicId", "contributionHash", "nSamples", "privacy",
                  "baseModelHash", "signature")
ROUND_CONTENT_FIELDS = ("federationId", "round", "recordHash", "modelHash", "parentRound", "parentModelHash",
                        "scalerHash", "strategy", "accepted", "rejected", "contributions", "metrics")
DECISION_CONTENT_FIELDS = ("federationId", "decisionId", "clinicId", "casePseudonym", "modelHash",
                           "explanationHash", "predictedClass", "probability")


class FedTraceContract:
    """Toutes les fonctions publiques. Chaque méthode prend le `stub` puis des arguments TEXTE
    (comme dans Fabric) et renvoie du JSON TEXTE."""

    # ------------------------------------------------------------ appel générique
    def invoke(self, stub: Stub, fn: str, args: list) -> str:
        if fn not in PUBLIC_FUNCTIONS:
            raise _bad(f"fonction inconnue : {fn}")
        method: Callable = getattr(self, fn)
        return method(stub, *[("" if a is None else str(a)) for a in args])

    # ------------------------------------------------------------ identités
    @staticmethod
    def _caller(stub: Stub) -> dict:
        msp = stub.caller_msp()
        if msp == AGGREGATOR_MSP:
            return {"msp": msp, "role": "aggregator", "clinicId": None}
        m = CLINIC_MSP_RE.match(msp)
        if m:
            return {"msp": msp, "role": "clinic", "clinicId": f"clinic_{int(m.group(1))}"}
        return {"msp": msp, "role": "unknown", "clinicId": None}

    def _require_clinic(self, stub: Stub) -> dict:
        who = self._caller(stub)
        if who["role"] != "clinic":
            raise ContractError(E.E_UNAUTHORIZED, f"seule une clinique peut faire cela (identité de l'appelant : {who['msp']})")
        return who

    def _require_aggregator(self, stub: Stub) -> dict:
        who = self._caller(stub)
        if who["role"] != "aggregator":
            raise ContractError(E.E_UNAUTHORIZED, f"seul l'agrégateur peut faire cela (identité de l'appelant : {who['msp']})")
        return who

    @staticmethod
    def _read(stub: Stub, key: str):
        raw = stub.get_state(key)
        return None if raw is None or raw == "" else json.loads(raw)

    @staticmethod
    def _write(stub: Stub, key: str, obj) -> None:
        stub.put_state(key, stable(obj))

    @staticmethod
    def _tx_meta(stub: Stub) -> dict:
        return {"txId": stub.tx_id(), "timestamp": stub.tx_time()}

    def WhoAmI(self, stub: Stub) -> str:
        return stable(self._caller(stub))

    # ------------------------------------------------------------ clés publiques des cliniques
    def RegisterClinicKey(self, stub: Stub, public_key: str) -> str:
        who = self._require_clinic(stub)
        key_hex = str(public_key).strip().lower()
        if not PUBKEY_RE.match(key_hex) or not key_hex.startswith(signing.SPKI_PREFIX_HEX):
            raise _bad("publicKey : clé publique Ed25519 (DER SPKI, 88 caractères hexadécimaux) attendue")
        key = k_clinic_key(who["clinicId"])
        existing = self._read(stub, key)
        if existing:
            if existing["publicKey"] == key_hex:
                return stable({**existing, "idempotent": True})
            raise ContractError(E.E_KEY_CONFLICT, f"{who['clinicId']} a déjà une autre clé publique enregistrée")
        record = {"docType": "clinicKey", "clinicId": who["clinicId"], "publicKey": key_hex,
                  "submitterMSP": who["msp"], **self._tx_meta(stub)}
        self._write(stub, key, record)
        return stable(record)

    def GetClinicKey(self, stub: Stub, clinic_id: str) -> str:
        record = self._read(stub, k_clinic_key(check_clinic_id(clinic_id, "clinicId")))
        if not record:
            raise ContractError(E.E_NOT_FOUND, f"aucune clé publique enregistrée pour {clinic_id}")
        return stable(record)

    # ------------------------------------------------------------ contributions
    def AnchorContribution(self, stub: Stub, federation: str, round_no: str, contribution_hash: str,
                           n_samples: str, privacy: str, base_model_hash: str, signature: str) -> str:
        who = self._require_clinic(stub)                                                   # 1. identité
        fed = check_federation(federation)                                                 # 2. arguments
        r = check_int(round_no, "round", 0)
        h = check_hash(contribution_hash, "contributionHash")
        n = check_int(n_samples, "nSamples", 1, 2_000_000_000)
        if not PRIVACY_RE.match(privacy or ""):
            raise _bad("privacy : texte de 1 à 120 caractères (lettres, chiffres, espace, _ . : = , + / -)")
        base = "" if (base_model_hash or "") == "" else check_hash(base_model_hash, "baseModelHash")
        if r == 0 and base != "":
            raise _bad("baseModelHash doit être vide au round 0 (pas de modèle de départ)")
        if r > 0 and base == "":
            raise _bad("baseModelHash obligatoire à partir du round 1")
        sig = str(signature or "").strip().lower()
        if sig == "":
            raise ContractError(E.E_SIGNATURE_REQUIRED, "la contribution doit être signée par la clinique")
        if not SIG_RE.match(sig):
            raise _bad("signature : 128 caractères hexadécimaux attendus")

        key = k_contrib(fed, r, who["clinicId"])
        candidate = {"federationId": fed, "round": r, "clinicId": who["clinicId"], "contributionHash": h,
                     "nSamples": n, "privacy": privacy, "baseModelHash": base, "signature": sig}
        existing = self._read(stub, key)                                                   # 3. déjà ancré ?
        if existing:
            if same_content(existing, candidate, CONTRIB_FIELDS):
                return stable({**existing, "idempotent": True})
            raise ContractError(E.E_ALREADY_ANCHORED,
                                f"contribution de {who['clinicId']} au round {r} déjà ancrée avec un autre contenu : aucun écrasement possible")
        if self._read(stub, k_round(fed, r)):                                              # 4. round fermé ?
            raise ContractError(E.E_ROUND_CLOSED, f"round {r} déjà agrégé : une contribution doit être ancrée AVANT l'agrégation")
        if r > 0:                                                                          # 5. chaînage
            parent = self._read(stub, k_round(fed, r - 1))
            if not parent:
                raise ContractError(E.E_PARENT_MISSING, f"round {r - 1} absent du registre : impossible de contribuer au round {r}")
            if parent["modelHash"] != base:
                raise ContractError(E.E_PARENT_MISMATCH, f"la contribution part d'un modèle qui n'est pas celui certifié au round {r - 1}")
        key_record = self._read(stub, k_clinic_key(who["clinicId"]))                      # 6. signature
        if not key_record:
            raise ContractError(E.E_KEY_MISSING, f"{who['clinicId']} n'a pas enregistré sa clé publique")
        message = signing.contribution_message(round_no=r, clinic_id=who["clinicId"], contribution_hash=h, n_samples=n,
                                               privacy=privacy, base_model_hash=base, federation=fed)
        if not signing.verify(key_record["publicKey"], message, sig):
            raise ContractError(E.E_SIGNATURE_INVALID, "la signature ne correspond pas à la clé publique de la clinique")

        record = {"docType": "contribution", **candidate, "submitterMSP": who["msp"], **self._tx_meta(stub)}
        self._write(stub, key, record)
        return stable(record)

    def GetContribution(self, stub: Stub, federation: str, round_no: str, clinic_id: str) -> str:
        fed = check_federation(federation)
        r = check_int(round_no, "round", 0)
        record = self._read(stub, k_contrib(fed, r, check_clinic_id(clinic_id, "clinicId")))
        if not record:
            raise ContractError(E.E_NOT_FOUND, f"aucune contribution de {clinic_id} au round {r}")
        return stable(record)

    # ------------------------------------------------------------ rounds
    @staticmethod
    def _validate_round_payload(raw: str) -> dict:
        p = parse_json(raw, "round")
        if not isinstance(p, dict):
            raise _bad("round : objet JSON attendu")
        unknown = sorted(set(p) - ROUND_FIELDS)
        if unknown:
            raise _bad(f"round : champ(s) non prévu(s) au schéma : {', '.join(unknown)}")
        for f in ("round", "recordHash", "modelHash", "scalerHash", "strategy", "accepted", "rejected", "contributions", "metrics"):
            if f not in p:
                raise _bad(f"round : champ manquant : {f}")
        if not _is_int(p["round"]) or not 0 <= p["round"] <= MAX_ROUND:
            raise _bad("round.round : entier attendu")
        out = {"round": p["round"],
               "recordHash": check_hash(p["recordHash"], "round.recordHash"),
               "modelHash": check_hash(p["modelHash"], "round.modelHash"),
               "scalerHash": check_hash(p["scalerHash"], "round.scalerHash")}
        parent_round = p.get("parentRound")
        parent_hash = p.get("parentModelHash")
        if out["round"] == 0:
            if parent_round is not None or parent_hash is not None:
                raise _bad("le round 0 n'a pas de parent")
            out["parentRound"], out["parentModelHash"] = None, None
        else:
            if not _is_int(parent_round) or parent_round != out["round"] - 1:
                raise _bad("round.parentRound doit valoir round - 1")
            out["parentRound"] = parent_round
            out["parentModelHash"] = check_hash(parent_hash, "round.parentModelHash")
        if not isinstance(p["strategy"], str) or not STRATEGY_RE.match(p["strategy"]):
            raise _bad("round.strategy : identifiant de stratégie attendu")
        out["strategy"] = p["strategy"]

        if not isinstance(p["accepted"], list) or len(p["accepted"]) > MAX_CLINICS:
            raise _bad("round.accepted : liste de cliniques attendue")
        out["accepted"] = [check_clinic_id(c, "round.accepted") for c in p["accepted"]]
        if len(set(out["accepted"])) != len(out["accepted"]):
            raise _bad("round.accepted : doublon")

        if not isinstance(p["rejected"], list) or len(p["rejected"]) > MAX_CLINICS:
            raise _bad("round.rejected : liste attendue")
        rejected = []
        for item in p["rejected"]:
            if not isinstance(item, dict) or set(item) != {"clinicId", "reason"}:
                raise _bad("round.rejected : éléments {clinicId, reason} attendus")
            reason = item["reason"]
            if not isinstance(reason, str) or not TEXT_RE.match(reason):
                raise _bad("round.rejected.reason : texte ASCII de 1 à 300 caractères attendu")
            rejected.append({"clinicId": check_clinic_id(item["clinicId"], "round.rejected"), "reason": reason})
        out["rejected"] = rejected
        rejected_ids = [x["clinicId"] for x in rejected]
        if len(set(rejected_ids)) != len(rejected_ids):
            raise _bad("round.rejected : doublon")
        if set(rejected_ids) & set(out["accepted"]):
            raise _bad("une clinique ne peut pas être à la fois retenue et écartée")

        if not isinstance(p["contributions"], list) or len(p["contributions"]) > MAX_CLINICS:
            raise _bad("round.contributions : liste attendue")
        contributions = []
        for item in p["contributions"]:
            if not isinstance(item, dict) or not {"clinicId", "contributionHash"} <= set(item) <= {"clinicId", "contributionHash", "nSamples"}:
                raise _bad("round.contributions : éléments {clinicId, contributionHash[, nSamples]} attendus")
            entry = {"clinicId": check_clinic_id(item["clinicId"], "round.contributions"),
                     "contributionHash": check_hash(item["contributionHash"], "round.contributions.contributionHash")}
            if "nSamples" in item:
                if not _is_int(item["nSamples"]) or not 1 <= item["nSamples"] <= 2_000_000_000:
                    raise _bad("round.contributions.nSamples : entier >= 1 attendu")
                entry["nSamples"] = item["nSamples"]
            contributions.append(entry)
        out["contributions"] = contributions
        listed = [c["clinicId"] for c in contributions]
        if len(set(listed)) != len(listed):
            raise _bad("round.contributions : doublon")
        if listed and set(listed) != set(out["accepted"]) | set(rejected_ids):
            raise _bad("round : retenues + écartées doivent couvrir exactement les contributions listées")

        metrics = p["metrics"]
        if not isinstance(metrics, dict) or len(metrics) > 12:
            raise _bad("round.metrics : objet de 12 entrées au plus attendu")
        clean_metrics = {}
        for k, v in metrics.items():
            if not METRIC_KEY_RE.match(k):
                raise _bad(f"round.metrics : nom de métrique invalide : {k}")
            if isinstance(v, str):
                if not METRIC_STR_RE.match(v):
                    raise _bad(f"round.metrics.{k} : texte invalide")
            elif not _is_number(v):
                raise _bad(f"round.metrics.{k} : nombre ou texte court attendu")
            clean_metrics[k] = v
        out["metrics"] = clean_metrics
        return out

    def AnchorRound(self, stub: Stub, federation: str, payload_json: str) -> str:
        who = self._require_aggregator(stub)                                               # 1. identité
        fed = check_federation(federation)                                                 # 2. arguments
        p = self._validate_round_payload(payload_json)
        r = p["round"]
        candidate = {"federationId": fed, **p}

        key = k_round(fed, r)
        existing = self._read(stub, key)                                                   # 3. déjà ancré ?
        if existing:
            if same_content(existing, candidate, ROUND_CONTENT_FIELDS):
                return stable({**existing, "idempotent": True})
            raise ContractError(E.E_ALREADY_ANCHORED, f"round {r} déjà ancré avec un autre contenu : aucun écrasement possible")

        if r > 0:                                                                          # 4. chaînage
            parent = self._read(stub, k_round(fed, r - 1))
            if not parent:
                raise ContractError(E.E_PARENT_MISSING, f"round {r - 1} absent du registre : impossible d'ancrer le round {r}")
            if parent["modelHash"] != p["parentModelHash"]:
                raise ContractError(E.E_PARENT_MISMATCH, f"le modèle parent cité n'est pas celui certifié au round {r - 1}")

        for c in p["contributions"]:                                                       # 5. contributions citées
            anchored = self._read(stub, k_contrib(fed, r, c["clinicId"]))
            if not anchored:
                raise ContractError(E.E_CONTRIB_MISSING, f"contribution de {c['clinicId']} au round {r} pas (encore) ancrée")
            if anchored["contributionHash"] != c["contributionHash"]:
                raise ContractError(E.E_CONTRIB_MISMATCH, f"l'empreinte citée pour {c['clinicId']} diffère de celle qu'elle a ancrée")
            if "nSamples" in c and anchored["nSamples"] != c["nSamples"]:
                raise ContractError(E.E_CONTRIB_MISMATCH, f"l'effectif cité pour {c['clinicId']} diffère de celui qu'elle a déclaré")

        listed = {c["clinicId"] for c in p["contributions"]}                               # 6. omission
        prefix = k_contrib_prefix(fed, r)
        for k, _ in stub.get_state_by_range(prefix, range_end(prefix)):
            clinic = k[len(prefix):]
            if clinic not in listed:
                raise ContractError(E.E_CONTRIB_OMITTED, f"la contribution de {clinic} au round {r} est ancrée mais absente du round : omission interdite")

        record = {"docType": "round", **candidate, "submitterMSP": who["msp"], **self._tx_meta(stub)}   # 7. écriture
        self._write(stub, key, record)
        if not stub.get_state(k_model(fed, p["modelHash"])):
            model = {"docType": "model", "federationId": fed, "modelHash": p["modelHash"], "round": r,
                     "status": "certified", "revokedReason": None, "revokedAt": None, "revokedTx": None,
                     **self._tx_meta(stub)}
            self._write(stub, k_model(fed, p["modelHash"]), model)
        return stable(record)

    def GetRound(self, stub: Stub, federation: str, round_no: str) -> str:
        fed = check_federation(federation)
        record = self._read(stub, k_round(fed, check_int(round_no, "round", 0)))
        if not record:
            raise ContractError(E.E_NOT_FOUND, f"round {round_no} absent du registre")
        return stable(record)

    def ListRounds(self, stub: Stub, federation: str) -> str:
        fed = check_federation(federation)
        prefix = k_round_prefix(fed)
        return stable([json.loads(v) for _, v in stub.get_state_by_range(prefix, range_end(prefix))])

    # ------------------------------------------------------------ modèles : vérification et révocation
    def VerifyModel(self, stub: Stub, federation: str, model_hash: str) -> str:
        fed = check_federation(federation)
        h = check_hash(model_hash, "modelHash")
        model = self._read(stub, k_model(fed, h))
        if not model:
            return stable({"federationId": fed, "modelHash": h, "certified": False, "status": "unknown",
                           "round": None, "recordHash": None, "revokedReason": None})
        record = self._read(stub, k_round(fed, model["round"]))
        return stable({"federationId": fed, "modelHash": h, "certified": model["status"] == "certified",
                       "status": model["status"], "round": model["round"],
                       "recordHash": record["recordHash"] if record else None,
                       "strategy": record["strategy"] if record else None,
                       "revokedReason": model["revokedReason"]})

    def RevokeModel(self, stub: Stub, federation: str, model_hash: str, reason: str) -> str:
        self._require_aggregator(stub)
        fed = check_federation(federation)
        h = check_hash(model_hash, "modelHash")
        if not TEXT_RE.match(reason or ""):
            raise _bad("reason : texte ASCII de 1 à 300 caractères attendu")
        key = k_model(fed, h)
        model = self._read(stub, key)
        if not model:
            raise ContractError(E.E_MODEL_UNKNOWN, "aucun round certifié ne correspond à cette empreinte")
        if model["status"] == "revoked":
            return stable({**model, "idempotent": True})
        meta = self._tx_meta(stub)
        updated = {**model, "status": "revoked", "revokedReason": reason, "revokedAt": meta["timestamp"], "revokedTx": meta["txId"]}
        self._write(stub, key, updated)
        return stable(updated)

    # ------------------------------------------------------------ décisions
    def AnchorDecision(self, stub: Stub, federation: str, decision_id: str, case_pseudonym: str, model_hash: str,
                       explanation_hash: str, predicted_class: str, probability: str, status: str) -> str:
        who = self._require_clinic(stub)
        fed = check_federation(federation)
        if not DECISION_RE.match(decision_id or ""):
            raise _bad("decisionId : forme DEC-<16 hexadécimaux> attendue")
        if not PSEUDONYM_RE.match(case_pseudonym or ""):
            raise _bad("casePseudonym : forme CASE-<16 hexadécimaux> attendue (jamais d'identifiant réel)")
        mh = check_hash(model_hash, "modelHash")
        eh = check_hash(explanation_hash, "explanationHash")
        cls = check_int(predicted_class, "predictedClass", 0, 99)
        if not PROB_RE.match(probability or ""):
            raise _bad("probability : nombre entre 0 et 1 attendu")
        if status != "pending":
            raise ContractError(E.E_BAD_STATUS, "une décision est ancrée au statut « pending »")
        candidate = {"federationId": fed, "decisionId": decision_id, "clinicId": who["clinicId"],
                     "casePseudonym": case_pseudonym, "modelHash": mh, "explanationHash": eh,
                     "predictedClass": cls, "probability": float(probability)}
        key = k_decision(decision_id)
        existing = self._read(stub, key)
        if existing:
            if same_content(existing, candidate, DECISION_CONTENT_FIELDS):
                return stable({**existing, "idempotent": True})
            raise ContractError(E.E_ALREADY_ANCHORED, f"décision {decision_id} déjà ancrée avec un autre contenu")
        model = self._read(stub, k_model(fed, mh))
        if not model:
            raise ContractError(E.E_MODEL_UNKNOWN, "le modèle de cette décision n'est certifié par aucun round")
        if model["status"] != "certified":
            raise ContractError(E.E_MODEL_REVOKED, "le modèle de cette décision a été révoqué")
        meta = self._tx_meta(stub)
        record = {"docType": "decision", **candidate, "modelRound": model["round"], "status": "pending",
                  "statusHistory": [{"status": "pending", "note": "", **meta}],
                  "submitterMSP": who["msp"], **meta}
        self._write(stub, key, record)
        return stable(record)

    def UpdateDecisionStatus(self, stub: Stub, decision_id: str, new_status: str, note: str) -> str:
        who = self._require_clinic(stub)
        if not DECISION_RE.match(decision_id or ""):
            raise _bad("decisionId : forme DEC-<16 hexadécimaux> attendue")
        if new_status not in ("validated", "rejected"):
            raise ContractError(E.E_BAD_STATUS, "nouveau statut : « validated » ou « rejected »")
        if note != "" and not TEXT_RE.match(note):
            raise _bad("note : texte ASCII de 300 caractères au plus")
        key = k_decision(decision_id)
        record = self._read(stub, key)
        if not record:
            raise ContractError(E.E_NOT_FOUND, f"décision {decision_id} absente du registre")
        if record["clinicId"] != who["clinicId"]:
            raise ContractError(E.E_UNAUTHORIZED, "seule la clinique émettrice peut changer le statut de sa décision")
        if record["status"] == new_status:
            return stable({**record, "idempotent": True})
        if record["status"] != "pending":
            raise ContractError(E.E_BAD_STATUS, f"la décision est déjà « {record['status']} » : statut définitif")
        meta = self._tx_meta(stub)
        updated = {**record, "status": new_status,
                   "statusHistory": [*record["statusHistory"], {"status": new_status, "note": note, **meta}]}
        self._write(stub, key, updated)
        return stable(updated)

    def GetDecision(self, stub: Stub, decision_id: str) -> str:
        if not DECISION_RE.match(decision_id or ""):
            raise _bad("decisionId : forme DEC-<16 hexadécimaux> attendue")
        record = self._read(stub, k_decision(decision_id))
        if not record:
            raise ContractError(E.E_NOT_FOUND, f"décision {decision_id} absente du registre")
        return stable(record)

    def VerifyDecision(self, stub: Stub, decision_id: str, explanation_hash: str) -> str:
        if not DECISION_RE.match(decision_id or ""):
            raise _bad("decisionId : forme DEC-<16 hexadécimaux> attendue")
        eh = check_hash(explanation_hash, "explanationHash")
        record = self._read(stub, k_decision(decision_id))
        if not record:
            return stable({"found": False, "decisionId": decision_id, "explanationMatches": False,
                           "decision": None, "model": None})
        model = self._read(stub, k_model(record["federationId"], record["modelHash"]))
        return stable({"found": True, "decisionId": decision_id,
                       "explanationMatches": record["explanationHash"] == eh,
                       "decision": record,
                       "model": {"status": model["status"], "round": model["round"],
                                 "revokedReason": model["revokedReason"]} if model else None})

    def ListDecisions(self, stub: Stub, federation: str) -> str:
        fed = check_federation(federation)
        items = [json.loads(v) for _, v in stub.get_state_by_range("DECISION:", range_end("DECISION:"))]
        return stable([d for d in items if d["federationId"] == fed])

    # ------------------------------------------------------------ provenance et historique
    def GetModelProvenance(self, stub: Stub, federation: str, model_hash: str) -> str:
        fed = check_federation(federation)
        h = check_hash(model_hash, "modelHash")
        model = self._read(stub, k_model(fed, h))
        if not model:
            raise ContractError(E.E_MODEL_UNKNOWN, "aucun round certifié ne correspond à cette empreinte")
        chain, problems, keys = [], [], {}
        r = model["round"]
        reached_root = False
        while True:
            rnd = self._read(stub, k_round(fed, r))
            if not rnd:
                problems.append(f"round {r} absent du registre")
                break
            prefix = k_contrib_prefix(fed, r)
            contribs = [json.loads(v) for _, v in stub.get_state_by_range(prefix, range_end(prefix))]
            anchored = {c["clinicId"]: c for c in contribs}
            for cited in rnd["contributions"]:
                a = anchored.get(cited["clinicId"])
                if not a:
                    problems.append(f"round {r} : contribution de {cited['clinicId']} absente")
                elif a["contributionHash"] != cited["contributionHash"]:
                    problems.append(f"round {r} : empreinte de {cited['clinicId']} incohérente")
            for c in contribs:
                if c["clinicId"] not in keys:
                    k = self._read(stub, k_clinic_key(c["clinicId"]))
                    if k:
                        keys[c["clinicId"]] = {"publicKey": k["publicKey"], "txId": k["txId"]}
            chain.append({"round": rnd, "contributions": contribs})
            if rnd["parentRound"] is None:
                reached_root = True
                break
            if rnd["parentRound"] >= r:
                problems.append(f"round {r} : référence au parent incohérente")
                break
            r = rnd["parentRound"]
        return stable({"federationId": fed, "model": model, "chain": chain, "clinicKeys": keys,
                       "complete": reached_root and not problems, "problems": problems})

    def GetHistory(self, stub: Stub, key: str) -> str:
        if not any(key.startswith(p) for p in HISTORY_PREFIXES) or len(key) > 200:
            raise _bad("key : clé du registre attendue (CONTRIB:, ROUND:, MODEL:, DECISION:, CLINICKEY:)")
        entries = []
        for h in stub.get_history(key):
            value = None if h["isDelete"] else json.loads(h["value"])
            entries.append({"txId": h["txId"], "timestamp": h["timestamp"], "isDelete": h["isDelete"], "value": value})
        return stable(entries)

    def GetSummary(self, stub: Stub, federation: str) -> str:
        fed = check_federation(federation)
        rounds = [json.loads(v) for _, v in stub.get_state_by_range(k_round_prefix(fed), range_end(k_round_prefix(fed)))]
        contribs = stub.get_state_by_range(f"CONTRIB:{fed}:", range_end(f"CONTRIB:{fed}:"))
        models = [json.loads(v) for _, v in stub.get_state_by_range(f"MODEL:{fed}:", range_end(f"MODEL:{fed}:"))]
        decisions = [json.loads(v) for _, v in stub.get_state_by_range("DECISION:", range_end("DECISION:"))]
        decisions = [d for d in decisions if d["federationId"] == fed]
        return stable({
            "federationId": fed,
            "rounds": len(rounds),
            "latestRound": max((x["round"] for x in rounds), default=None),
            "contributions": len(contribs),
            "models": len(models),
            "revokedModels": sum(1 for m in models if m["status"] == "revoked"),
            "decisions": len(decisions),
        })
