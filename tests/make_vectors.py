"""Génère les vecteurs de conformité du contrat : tests/vectors/contract_vectors.json.

    python -m tests.make_vectors

Chaque scénario est une suite d'appels (appelant, fonction, arguments) avec, pour chacun, le résultat
ATTENDU (« want » : ok / idempotent / un code d'erreur). Le générateur rejoue la suite sur le contrat
Python et REFUSE d'écrire le fichier si un résultat diffère de l'intention : le fichier produit est
donc à la fois une spécification et un jeu de tests. Il contient aussi les réponses complètes et l'état
final du registre, que le chaincode JavaScript doit reproduire à l'identique (npm test).
"""
from __future__ import annotations

import json
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from common import signing
from tests.vector_harness import run_steps

FED = "fedtrace-ra"
OUT = Path(__file__).resolve().parent / "vectors" / "contract_vectors.json"
AGG = "AggregatorMSP"


def H(c: str) -> str:
    return c * 64


def msp(i: int) -> str:
    return f"Clinic{i}MSP"


def clinic(i: int) -> str:
    return f"clinic_{i}"


# clés de test FIXES (graines publiques, JAMAIS à réutiliser ailleurs) : signatures reproductibles
_KEYS = {i: Ed25519PrivateKey.from_private_bytes(bytes([i]) * 32) for i in range(1, 6)}


def pub(i: int) -> str:
    return signing.public_key_hex(_KEYS[i].public_key())


def sig(i: int, r: int, h: str, n: int, privacy: str, base: str, fed: str = FED) -> str:
    msg = signing.contribution_message(round_no=r, clinic_id=clinic(i), contribution_hash=h, n_samples=n,
                                       privacy=privacy, base_model_hash=base, federation=fed)
    return _KEYS[i].sign(msg).hex()


class Script:
    """Petit constructeur de scénario."""

    def __init__(self, name: str, description: str):
        self.name, self.description, self.steps = name, description, []

    def call(self, caller: str, fn: str, args: list, want, note: str = "") -> "Script":
        self.steps.append({"caller": caller, "fn": fn, "args": [str(a) for a in args], "want": want, "note": note})
        return self

    # ---- raccourcis
    def key(self, i: int, want="ok", note="enregistrement de clé"):
        return self.call(msp(i), "RegisterClinicKey", [pub(i)], want, note)

    def contrib(self, i: int, r: int, h: str, n: int, base: str = "", want="ok", privacy: str = "none", note: str = "",
                signature=None, fed: str = FED):
        s = sig(i, r, h, n, privacy, base, fed) if signature is None else signature
        return self.call(msp(i), "AnchorContribution", [fed, r, h, n, privacy, base, s], want, note or f"contribution de {clinic(i)}, round {r}")

    def round(self, payload: dict, want="ok", caller: str = AGG, note: str = "", fed: str = FED):
        return self.call(caller, "AnchorRound", [fed, json.dumps(payload)], want, note or f"round {payload.get('round')}")


def RP(round_no, model, scaler, accepted, rejected=None, contributions=None, parent=None, parent_hash=None,
       strategy="robust", record=None, metrics=None, **extra) -> dict:
    return {
        "round": round_no, "recordHash": record or H("e"), "modelHash": model, "parentRound": parent,
        "parentModelHash": parent_hash, "scalerHash": scaler, "strategy": strategy,
        "accepted": [clinic(i) for i in accepted], "rejected": rejected or [],
        "contributions": contributions or [], "metrics": metrics if metrics is not None else {"accuracy": 0.9, "logLoss": 0.3},
        **extra,
    }


def CT(i: int, h: str, n: int | None = None) -> dict:
    d = {"clinicId": clinic(i), "contributionHash": h}
    if n is not None:
        d["nSamples"] = n
    return d


SC = H("5")                  # empreinte du scaler (fictive)
M0, M1, M2 = H("a"), H("b"), H("c")


def keys_scenario() -> Script:
    s = Script("keys", "Clés publiques des cliniques et identités")
    s.key(1).key(1, "idempotent", "même clé : rien de nouveau")
    s.call(msp(1), "RegisterClinicKey", [pub(2)], "E_KEY_CONFLICT", "autre clé pour la même clinique")
    s.call(AGG, "RegisterClinicKey", [pub(1)], "E_UNAUTHORIZED", "l'agrégateur n'est pas une clinique")
    s.call(msp(2), "RegisterClinicKey", ["abcd"], "E_BAD_ARGUMENT", "clé mal formée")
    s.call(msp(2), "RegisterClinicKey", ["00" * 44], "E_BAD_ARGUMENT", "ce n'est pas une clé Ed25519 DER")
    s.key(2)
    s.call(msp(4), "RegisterClinicKey", [pub(4)], "ok", "n'importe quelle clinique N : Clinic4MSP -> clinic_4")
    s.call("MysteryMSP", "RegisterClinicKey", [pub(5)], "E_UNAUTHORIZED", "identité inconnue")
    s.call(msp(3), "GetClinicKey", [clinic(1)], "ok", "lecture ouverte à tous")
    s.call(msp(3), "GetClinicKey", [clinic(3)], "E_NOT_FOUND")
    s.call(msp(3), "GetClinicKey", ["clinic_x"], "E_BAD_ARGUMENT")
    s.call(msp(2), "WhoAmI", [], "ok")
    s.call(AGG, "WhoAmI", [], "ok")
    s.call("MysteryMSP", "WhoAmI", [], "ok")
    s.call(AGG, "Nope", [], "E_BAD_ARGUMENT", "fonction inexistante")
    return s


def contributions_scenario() -> Script:
    s = Script("contributions", "Ancrage d'une contribution : signature, chaînage, idempotence")
    s.key(1).key(2)
    s.contrib(1, 0, H("1"), 100)
    s.contrib(1, 0, H("1"), 100, want="idempotent", note="rejeu identique : accepté, rien de nouveau")
    s.contrib(1, 0, H("2"), 100, want="E_ALREADY_ANCHORED", note="aucun écrasement : la clinique ne peut pas changer")
    s.contrib(2, 0, H("3"), 120, want="E_SIGNATURE_INVALID", signature=sig(2, 0, H("9"), 120, "none", ""), note="signature d'une autre empreinte")
    s.contrib(2, 0, H("3"), 120, want="E_SIGNATURE_REQUIRED", signature="", note="signature obligatoire")
    s.contrib(2, 0, H("3"), 120, want="E_BAD_ARGUMENT", signature="zz", note="signature mal formée")
    s.contrib(3, 0, H("4"), 90, want="E_KEY_MISSING", note="clinique sans clé enregistrée")
    s.call(AGG, "AnchorContribution", [FED, 0, H("5"), 10, "none", "", "00" * 64], "E_UNAUTHORIZED", "l'agrégateur ne contribue pas")
    s.contrib(2, 1, H("6"), 120, base=M0, want="E_PARENT_MISSING", note="le round 0 n'est pas ancré")
    s.contrib(2, 0, H("3"), 120, base=M0, want="E_BAD_ARGUMENT", note="pas de modèle de départ au round 0")
    s.contrib(2, 1, H("3"), 120, base="", want="E_BAD_ARGUMENT", note="modèle de départ obligatoire dès le round 1")
    s.call(msp(2), "AnchorContribution", [FED, "00", H("3"), 120, "none", "", "0" * 128], "E_BAD_ARGUMENT", "round « 00 » refusé")
    s.call(msp(2), "AnchorContribution", [FED, "1e2", H("3"), 120, "none", "", "0" * 128], "E_BAD_ARGUMENT", "notation scientifique refusée")
    s.call(msp(2), "AnchorContribution", [FED, 0, H("3"), 0, "none", "", "0" * 128], "E_BAD_ARGUMENT", "effectif nul")
    s.call(msp(2), "AnchorContribution", [FED, 0, "abc", 120, "none", "", "0" * 128], "E_BAD_ARGUMENT", "empreinte trop courte")
    s.call(msp(2), "AnchorContribution", [FED, 0, H("3"), 120, "<script>", "", "0" * 128], "E_BAD_ARGUMENT", "texte libre interdit")
    s.call(msp(2), "AnchorContribution", ["a:b", 0, H("3"), 120, "none", "", "0" * 128], "E_BAD_ARGUMENT", "« : » interdit dans l'identifiant de fédération")
    s.contrib(2, 0, H("3"), 120, fed="autre-federation", want="E_SIGNATURE_INVALID", signature=sig(2, 0, H("3"), 120, "none", "", FED),
              note="la signature est liée à la fédération")
    s.contrib(2, 0, H("3"), 120, privacy="dp:eps=1.0", want="E_SIGNATURE_INVALID", signature=sig(2, 0, H("3"), 120, "none", ""),
              note="la signature est liée aux paramètres de confidentialité")
    s.contrib(2, 0, H("3"), 120, privacy="dp:eps=1.0", note="paramètres de confidentialité ancrés")
    s.call(msp(3), "GetContribution", [FED, 0, clinic(1)], "ok")
    s.call(msp(3), "GetContribution", [FED, 0, clinic(3)], "E_NOT_FOUND")
    s.call(msp(3), "GetContribution", [FED, 5, clinic(1)], "E_NOT_FOUND")
    return s


def rounds_scenario() -> Script:
    s = Script("rounds", "Ancrage d'un round : chaînage, omission, preuve d'exclusion, rejeu")
    for i in (1, 2, 3, 4):
        s.key(i)
    a, b, c = H("1"), H("2"), H("3")
    s.contrib(1, 0, a, 100).contrib(2, 0, b, 120).contrib(3, 0, c, 90)
    # --- refus au round 0
    s.round(RP(0, M0, SC, [1, 2], contributions=[CT(1, a, 100), CT(2, b, 120)], strategy="init_zero"),
            "E_CONTRIB_OMITTED", note="clinic_3 a ancré mais n'est pas citée : omission interdite")
    s.round(RP(0, M0, SC, [1, 2, 3], contributions=[CT(1, H("f")), CT(2, b), CT(3, c)], strategy="init_zero"),
            "E_CONTRIB_MISMATCH", note="empreinte citée différente de l'empreinte ancrée")
    s.round(RP(0, M0, SC, [1, 2, 3], contributions=[CT(1, a, 999), CT(2, b), CT(3, c)], strategy="init_zero"),
            "E_CONTRIB_MISMATCH", note="effectif cité différent de l'effectif déclaré")
    s.round(RP(0, M0, SC, [1, 2, 3, 4], contributions=[CT(1, a), CT(2, b), CT(3, c), CT(4, H("7"))], strategy="init_zero"),
            "E_CONTRIB_MISSING", note="clinic_4 citée mais jamais ancrée")
    s.round(RP(0, M0, SC, [1, 2, 3], contributions=[CT(1, a), CT(2, b), CT(3, c)], weights=[0.1, 0.2]),
            "E_BAD_ARGUMENT", note="champ hors schéma : on ne peut rien glisser dans une transaction")
    s.round(RP(0, M0, SC, [1, 2, 3], contributions=[CT(1, a), CT(2, b), CT(3, c)], strategy="init_zero"),
            "E_UNAUTHORIZED", caller=msp(1), note="une clinique n'ancre pas un round")
    s.round(RP(0, M0, SC, [1, 2, 3], parent=0, parent_hash=M0, contributions=[CT(1, a), CT(2, b), CT(3, c)]),
            "E_BAD_ARGUMENT", note="le round 0 n'a pas de parent")
    s.round(RP(0, M0, SC, [1, 2], rejected=[{"clinicId": "clinic_2", "reason": "x"}], contributions=[CT(1, a), CT(2, b)]),
            "E_BAD_ARGUMENT", note="retenue ET écartée")
    s.round(RP(0, M0, SC, [1], contributions=[CT(1, a), CT(2, b), CT(3, c)]),
            "E_BAD_ARGUMENT", note="retenues + écartées doivent couvrir les contributions listées")
    s.round(RP(0, M0, SC, [1, 2, 3], contributions=[CT(1, a, 100), CT(2, b, 120), CT(3, c, 90)], strategy="init_zero",
               metrics={"accuracy": 0.131579, "logLoss": 1.098612, "evalSet": "val"}), "ok", note="round 0 : scaler + modèle initial")
    s.round(RP(0, M0, SC, [1, 2, 3], contributions=[CT(1, a, 100), CT(2, b, 120), CT(3, c, 90)], strategy="init_zero",
               metrics={"accuracy": 0.131579, "logLoss": 1.098612, "evalSet": "val"}), "idempotent", note="rejeu identique")
    s.round(RP(0, H("d"), SC, [1, 2, 3], contributions=[CT(1, a), CT(2, b), CT(3, c)], strategy="init_zero"),
            "E_ALREADY_ANCHORED", note="un round ancré ne se réécrit pas")
    s.contrib(4, 0, H("7"), 80, want="E_ROUND_CLOSED", note="trop tard : le round 0 est agrégé")
    # --- round 1
    d1, d2, d3 = H("4"), H("5"), H("6")
    s.contrib(1, 1, d1, 100, base=M0)
    s.contrib(2, 1, d2, 120, base=M0)
    s.contrib(3, 1, d3, 90, base=H("9"), want="E_PARENT_MISMATCH", note="part d'un modèle qui n'est pas celui du round 0")
    s.contrib(3, 1, d3, 90, base=M0)
    s.round(RP(1, M1, SC, [1, 2, 3], parent=0, parent_hash=H("9"), contributions=[CT(1, d1), CT(2, d2), CT(3, d3)]),
            "E_PARENT_MISMATCH", note="parent cité différent du modèle certifié au round 0")
    s.round(RP(2, M2, SC, [1, 2], parent=1, parent_hash=M1), "E_PARENT_MISSING", note="le round 1 n'est pas ancré")
    s.round(RP(1, M1, SC, [1, 2, 3], parent=3, parent_hash=M0, contributions=[CT(1, d1), CT(2, d2), CT(3, d3)]),
            "E_BAD_ARGUMENT", note="parentRound doit valoir round - 1")
    s.round(RP(1, M1, SC, [1, 2], rejected=[{"clinicId": "clinic_3", "reason": "distance 8.9012 > 3.0 x mediane 0.4001"}],
               parent=0, parent_hash=M0, contributions=[CT(1, d1, 100), CT(2, d2, 120), CT(3, d3, 90)],
               metrics={"accuracy": 0.915789, "logLoss": 0.37019, "f1Macro": 0.771246, "evalSize": 285}),
            "ok", note="preuve d'exclusion : le rejet de clinic_3 est ancré avec sa raison")
    # --- round 2 : mode « modèles seulement » (contributions non ancrées)
    s.round(RP(2, M2, SC, [1, 2, 3], parent=1, parent_hash=M1, strategy="fedavg"), "ok", note="configuration B : round ancré sans contributions")
    # --- round 3 : mêmes poids que le round 0 -> même empreinte de modèle
    s.round(RP(3, M0, SC, [1, 2, 3], parent=2, parent_hash=M2, strategy="fedavg"), "ok",
            note="même empreinte de modèle qu'au round 0 : l'index MODEL garde le premier round")
    s.call(msp(1), "VerifyModel", [FED, M0], "ok", "round 0 (le premier)")
    s.call(msp(1), "ListRounds", [FED], "ok")
    s.call(msp(1), "ListRounds", ["inconnue"], "ok", "fédération inconnue : liste vide")
    s.call(msp(1), "GetRound", [FED, 1], "ok")
    s.call(msp(1), "GetRound", [FED, 7], "E_NOT_FOUND")
    # --- schémas
    s.round(RP(4, H("e"), SC, [1], parent=3, parent_hash=M0, metrics={"bad key": 1}), "E_BAD_ARGUMENT", note="nom de métrique invalide")
    s.round(RP(4, H("e"), SC, [1], parent=3, parent_hash=M0, metrics={"a": {"b": 1}}), "E_BAD_ARGUMENT", note="métrique imbriquée refusée")
    s.round(RP(4, H("e"), SC, [], rejected=[{"clinicId": "clinic_1", "reason": "é"}], parent=3, parent_hash=M0),
            "E_BAD_ARGUMENT", note="raison non ASCII refusée")
    s.call(AGG, "AnchorRound", [FED, "{pas du json"], "E_BAD_ARGUMENT")
    s.call(AGG, "AnchorRound", [FED, "[1,2]"], "E_BAD_ARGUMENT")
    return s


def gate_scenario() -> Script:
    s = Script("gate_and_decisions", "Porte de certification, décisions, statuts, révocation, historique")
    s.key(1).key(2)
    a, b = H("1"), H("2")
    s.contrib(1, 0, a, 100).contrib(2, 0, b, 120)
    s.round(RP(0, M0, SC, [1, 2], contributions=[CT(1, a), CT(2, b)], strategy="init_zero"))
    d1, d2 = H("4"), H("5")
    s.contrib(1, 1, d1, 100, base=M0).contrib(2, 1, d2, 120, base=M0)
    s.round(RP(1, M1, SC, [1, 2], parent=0, parent_hash=M0, contributions=[CT(1, d1), CT(2, d2)]))
    s.call(msp(1), "VerifyModel", [FED, M0], "ok", "certifié, round 0")
    s.call(msp(1), "VerifyModel", [FED, M1], "ok", "certifié, round 1")
    s.call(msp(1), "VerifyModel", [FED, H("f")], "ok", "inconnu : réponse « non certifié », sans erreur")
    s.call(msp(1), "VerifyModel", [FED, "zz"], "E_BAD_ARGUMENT")
    dec = "DEC-0123456789abcdef"
    case = "CASE-fedcba9876543210"
    eh = H("7")
    s.call(msp(1), "AnchorDecision", [FED, dec, case, M1, eh, 1, "0.915", "pending"], "ok", "diagnostic ancré")
    s.call(msp(1), "AnchorDecision", [FED, dec, case, M1, eh, 1, "0.915", "pending"], "idempotent")
    s.call(msp(1), "AnchorDecision", [FED, dec, case, M1, H("8"), 1, "0.915", "pending"], "E_ALREADY_ANCHORED", "explication différente : refusé")
    s.call(msp(1), "AnchorDecision", [FED, "DEC-1111111111111111", case, H("f"), eh, 1, "0.9", "pending"], "E_MODEL_UNKNOWN", "modèle non certifié")
    s.call(msp(1), "AnchorDecision", [FED, "DEC-1111111111111111", "Jean Dupont", M1, eh, 1, "0.9", "pending"], "E_BAD_ARGUMENT", "jamais d'identité réelle")
    s.call(msp(1), "AnchorDecision", [FED, "DEC-1111111111111111", case, M1, eh, 1, "0.9", "validated"], "E_BAD_STATUS", "on ancre au statut pending")
    s.call(msp(1), "AnchorDecision", [FED, "DEC-1111111111111111", case, M1, eh, 1, "1.5", "pending"], "E_BAD_ARGUMENT", "probabilité > 1")
    s.call(msp(1), "AnchorDecision", [FED, "DEC-1111111111111111", case, M1, eh, 1, "abc", "pending"], "E_BAD_ARGUMENT")
    s.call(msp(1), "AnchorDecision", [FED, "DEC-1111111111111111", case, M1, eh, "x", "0.9", "pending"], "E_BAD_ARGUMENT")
    s.call(msp(1), "AnchorDecision", [FED, "DEC-12", case, M1, eh, 1, "0.9", "pending"], "E_BAD_ARGUMENT")
    s.call(AGG, "AnchorDecision", [FED, "DEC-1111111111111111", case, M1, eh, 1, "0.9", "pending"], "E_UNAUTHORIZED", "l'agrégateur ne diagnostique pas")
    s.call(msp(2), "VerifyDecision", [dec, eh], "ok", "l'explication correspond")
    s.call(msp(2), "VerifyDecision", [dec, H("8")], "ok", "explication modifiée : ne correspond pas")
    s.call(msp(2), "VerifyDecision", ["DEC-2222222222222222", eh], "ok", "décision inconnue")
    s.call(msp(2), "UpdateDecisionStatus", [dec, "validated", ""], "E_UNAUTHORIZED", "seule la clinique émettrice")
    s.call(msp(1), "UpdateDecisionStatus", [dec, "validated", "confirme par le medecin referent"], "ok", "validation médicale")
    s.call(msp(1), "UpdateDecisionStatus", [dec, "validated", "confirme par le medecin referent"], "idempotent")
    s.call(msp(1), "UpdateDecisionStatus", [dec, "rejected", ""], "E_BAD_STATUS", "statut définitif")
    s.call(msp(1), "UpdateDecisionStatus", [dec, "pending", ""], "E_BAD_STATUS")
    s.call(msp(1), "UpdateDecisionStatus", ["DEC-2222222222222222", "validated", ""], "E_NOT_FOUND")
    s.call(msp(1), "RevokeModel", [FED, M1, "defaut"], "E_UNAUTHORIZED", "seul l'agrégateur révoque")
    s.call(AGG, "RevokeModel", [FED, H("f"), "defaut"], "E_MODEL_UNKNOWN")
    s.call(AGG, "RevokeModel", [FED, M1, "défaut"], "E_BAD_ARGUMENT", "raison non ASCII")
    s.call(AGG, "RevokeModel", [FED, M1, "poisoning detected after audit"], "ok", "révocation tracée")
    s.call(AGG, "RevokeModel", [FED, M1, "poisoning detected after audit"], "idempotent")
    s.call(msp(1), "VerifyModel", [FED, M1], "ok", "révoqué : plus certifié")
    s.call(msp(1), "AnchorDecision", [FED, "DEC-3333333333333333", case, M1, eh, 1, "0.9", "pending"], "E_MODEL_REVOKED", "pas de nouvelle décision sur un modèle révoqué")
    s.call(msp(2), "VerifyDecision", [dec, eh], "ok", "l'ancienne décision reste, mais son modèle est révoqué")
    s.call(msp(2), "GetDecision", [dec], "ok")
    s.call(msp(2), "GetDecision", ["DEC-2222222222222222"], "E_NOT_FOUND")
    s.call(msp(2), "ListDecisions", [FED], "ok")
    s.call(msp(2), "ListDecisions", ["autre"], "ok")
    s.call(msp(2), "GetHistory", [f"DECISION:{dec}"], "ok", "deux versions : pending puis validated")
    s.call(msp(2), "GetHistory", [f"MODEL:{FED}:{M1}"], "ok", "deux versions : certified puis revoked")
    s.call(msp(2), "GetHistory", [f"ROUND:{FED}:000000"], "ok")
    s.call(msp(2), "GetHistory", ["WHATEVER:x"], "E_BAD_ARGUMENT", "préfixe non autorisé")
    s.call(msp(2), "GetSummary", [FED], "ok")
    return s


def provenance_scenario() -> Script:
    s = Script("provenance", "Arbre de provenance du round 0 au round 2")
    for i in (1, 2, 3):
        s.key(i)
    a, b, c = H("1"), H("2"), H("3")
    s.contrib(1, 0, a, 100).contrib(2, 0, b, 120).contrib(3, 0, c, 90)
    s.round(RP(0, M0, SC, [1, 2, 3], contributions=[CT(1, a, 100), CT(2, b, 120), CT(3, c, 90)], strategy="init_zero", record=H("e")))
    d1, d2, d3 = H("4"), H("5"), H("6")
    s.contrib(1, 1, d1, 100, base=M0).contrib(2, 1, d2, 120, base=M0).contrib(3, 1, d3, 90, base=M0)
    s.round(RP(1, M1, SC, [1, 2, 3], parent=0, parent_hash=M0, contributions=[CT(1, d1), CT(2, d2), CT(3, d3)], record=H("f")))
    f1, f2, f3 = H("7"), H("8"), H("9")
    s.contrib(1, 2, f1, 100, base=M1).contrib(2, 2, f2, 120, base=M1).contrib(3, 2, f3, 90, base=M1)
    s.round(RP(2, M2, SC, [1, 2], rejected=[{"clinicId": "clinic_3", "reason": "distance 9.1 > 3.0 x mediane 0.3"}], parent=1, parent_hash=M1,
               contributions=[CT(1, f1), CT(2, f2), CT(3, f3)], record=H("d")))
    s.call(msp(1), "GetModelProvenance", [FED, M2], "ok", "arbre complet jusqu'au round 0")
    s.call(msp(1), "GetModelProvenance", [FED, M0], "ok", "le round 0 est la racine")
    s.call(msp(1), "GetModelProvenance", [FED, H("f")], "E_MODEL_UNKNOWN")
    s.call(msp(1), "GetSummary", [FED], "ok")
    return s


def build_all() -> list:
    return [keys_scenario(), contributions_scenario(), rounds_scenario(), gate_scenario(), provenance_scenario()]


def main() -> None:
    scenarios = []
    for sc in build_all():
        results, final_state = run_steps(sc.steps)
        for n, (step, res) in enumerate(zip(sc.steps, results), start=1):
            want = step["want"]
            got = res["code"] if not res["ok"] else (
                "idempotent" if isinstance(res["result"], dict) and res["result"].get("idempotent") else "ok")
            if got != want:
                raise SystemExit(f"[{sc.name}] étape {n} ({step['fn']} : {step['note']}) : attendu {want}, obtenu {got}")
        scenarios.append({
            "name": sc.name, "description": sc.description,
            "steps": [{**st, "expect": res} for st, res in zip(sc.steps, results)],
            "finalState": final_state,
        })
        print(f"  {sc.name:<22} {len(sc.steps):>3} appels, {len(final_state):>3} clés dans l'état final")
    doc = {"version": 2, "federation": FED, "clock": "2026-01-01T00:00:00Z + n secondes (n = numéro de l'appel)",
           "scenarios": scenarios}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(doc, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"écrit : {OUT.relative_to(Path(__file__).resolve().parent.parent)}")


if __name__ == "__main__":
    main()
