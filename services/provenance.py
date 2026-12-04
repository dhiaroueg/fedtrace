"""Service de provenance et d'audit : de la décision jusqu'aux cliniques contributrices.

Pour un diagnostic, l'auditeur reconstitue — SANS RÉENTRAÎNER RIEN — l'arbre complet :

    décision  ->  modèle  ->  round n  ->  contributions (retenues / écartées)  ->  round n-1  ->  ...  ->  round 0 (scaler)

et vérifie, à chaque nœud, que le fichier conservé HORS chaîne a la même empreinte que celle ANCRÉE :

    explication      empreinte recalculée  = empreinte ancrée avec la décision ?        sinon : explication FALSIFIÉE
    décision         champs du fichier     = champs ancrés ?                             sinon : fichier de décision modifié
    modèle           empreinte du fichier  = empreinte ancrée ?                          sinon : modèle falsifié
    round            empreinte du compte rendu = `recordHash` ancré ?
    contribution     empreinte du fichier  = empreinte ancrée ? signature de la clinique valide ?
    chaîne           chaque bloc du registre local se vérifie (contenu, chaînage)

Toute différence est une ANOMALIE, signalée avec le nœud concerné. Aucun contrôle ne dépend d'un fichier
local qu'un falsificateur pourrait modifier en même temps que le fichier visé : la référence est le registre.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Optional

from anchoring.errors import ContractError, LedgerUnavailable
from anchoring.crosscheck import crosscheck
from anchoring.ledger import Ledger
from common import signing
from common.fingerprint import fingerprint
from common.workspace import Workspace


@dataclass
class Check:
    id: str
    ok: bool
    label: str
    detail: str = ""
    node: str = ""          # où dans l'arbre : decision / model / round:3 / contribution:3:clinic_2

    def as_dict(self) -> dict:
        return {"id": self.id, "ok": self.ok, "label": self.label, "detail": self.detail, "node": self.node}


@dataclass
class AuditReport:
    subject: str
    checks: list = field(default_factory=list)
    tree: dict = field(default_factory=dict)
    chain: dict = field(default_factory=dict)
    elapsed_ms: float = 0.0

    @property
    def verdict(self) -> str:
        return "VERIFIED" if all(c.ok for c in self.checks) else "ANOMALY"

    @property
    def anomalies(self) -> list:
        return [c for c in self.checks if not c.ok]

    def add(self, check_id: str, ok: bool, label: str, detail: str = "", node: str = "") -> bool:
        self.checks.append(Check(check_id, ok, label, detail, node))
        return ok

    def as_dict(self) -> dict:
        return {"subject": self.subject, "verdict": self.verdict, "checks": [c.as_dict() for c in self.checks],
                "tree": self.tree, "chain": self.chain, "elapsedMs": round(self.elapsed_ms, 2)}


def _load(path) -> Optional[dict]:
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def find_decision_dir(ws: Workspace, decision_id: str):
    matches = sorted(ws.outbox.glob(f"*/decisions/{decision_id}"))
    return matches[0] if matches else None


# ---------------------------------------------------------------------------------------------- chaîne
def check_chain(report: AuditReport, backend, ws: Optional[Workspace] = None) -> bool:
    """Intégrité du registre lui-même (registre local : vérification bloc par bloc, puis recoupement avec les
    accusés de réception que chaque acteur a conservés : détecte aussi une chaîne tronquée)."""
    if backend is not None and hasattr(backend, "verify_chain"):
        rep = backend.verify_chain()
        report.chain = {"ok": rep.ok, "height": rep.height, "head": rep.head, "errors": rep.errors}
        ok = report.add("chain", rep.ok, "chaîne du registre intègre",
                        f"{rep.height} blocs, tête {rep.head[:16]}..." if rep.ok else "; ".join(rep.errors), "ledger")
        if rep.ok and ws is not None:
            cross = crosscheck(ws, backend)
            if cross["checked"]:
                report.chain["receipts"] = cross
                ok = report.add("receipts", not cross["problems"], "accusés de réception des acteurs retrouvés dans le registre",
                                f"{cross['checked']} confirmation(s) recoupée(s)" if not cross["problems"]
                                else "; ".join(cross["problems"]), "ledger") and ok
        return ok
    report.chain = {"ok": True, "note": "intégrité assurée par le consensus de la plateforme"}
    return report.add("chain", True, "registre distribué (intégrité assurée par le consensus)", "", "ledger")


# ---------------------------------------------------------------------------------------------- provenance
def audit_model(ws: Workspace, ledger: Ledger, model_hash: str, report: Optional[AuditReport] = None,
                node_prefix: str = "") -> AuditReport:
    """Vérifie un modèle : certifié ? et tout son arbre de provenance jusqu'au round 0."""
    started = time.perf_counter()
    report = report or AuditReport(subject=model_hash)
    try:
        verdict = ledger.verify_model(model_hash)
    except LedgerUnavailable as e:
        report.add("model_certified", False, "modèle certifié par la fédération", f"registre injoignable : {e}", "model")
        report.elapsed_ms += (time.perf_counter() - started) * 1000
        return report
    certified = verdict["status"] == "certified"
    detail = (f"round {verdict['round']}, stratégie {verdict.get('strategy')}" if certified else
              (f"RÉVOQUÉ : {verdict.get('revokedReason')}" if verdict["status"] == "revoked"
               else "aucun round certifié ne correspond à cette empreinte"))
    report.add("model_certified", certified, "modèle certifié par la fédération", detail, "model")
    report.tree["model"] = {"hash": model_hash, "status": verdict["status"], "round": verdict["round"],
                            "revokedReason": verdict.get("revokedReason")}
    if verdict["status"] == "unknown":
        report.elapsed_ms += (time.perf_counter() - started) * 1000
        return report

    try:
        prov = ledger.get_model_provenance(model_hash)
    except (ContractError, LedgerUnavailable) as e:
        report.add("provenance", False, "provenance complète jusqu'au round 0", str(e), "model")
        report.elapsed_ms += (time.perf_counter() - started) * 1000
        return report
    report.add("provenance", prov["complete"], "provenance complète jusqu'au round 0",
               f"{len(prov['chain'])} round(s) remontés" if prov["complete"] else "; ".join(prov["problems"]), "model")

    keys = prov["clinicKeys"]
    rounds_tree = []
    for item in prov["chain"]:
        rnd, contribs = item["round"], item["contributions"]
        r = rnd["round"]
        node = f"round:{r}"

        # compte rendu du round (hors chaîne) <-> recordHash ancré
        record = _load(ws.round_path(r))
        ok_record = record is not None and fingerprint(record) == rnd["recordHash"]
        report.add("round_record", ok_record, f"compte rendu du round {r} intact",
                   "empreinte identique à celle ancrée" if ok_record else
                   ("fichier absent" if record is None else "empreinte différente de celle ancrée"), node)
        # modèle du round (hors chaîne) <-> modelHash ancré
        model_file = _load(ws.model_path(r))
        ok_model = model_file is not None and fingerprint(model_file) == rnd["modelHash"]
        report.add("model_file", ok_model, f"fichier du modèle du round {r} intact",
                   "empreinte identique à celle ancrée" if ok_model else
                   ("fichier absent" if model_file is None else "empreinte différente de celle ancrée : modèle modifié"), node)

        contrib_nodes = []
        rejected = {x["clinicId"]: x["reason"] for x in rnd["rejected"]}
        for c in contribs:
            clinic = c["clinicId"]
            cnode = f"contribution:{r}:{clinic}"
            path = ws.stats_path(clinic) if r == 0 else ws.update_path(clinic, r)
            payload = _load(path)
            ok_file = payload is not None and fingerprint(payload) == c["contributionHash"]
            report.add("contribution_file", ok_file, f"contribution de {clinic} (round {r}) intacte",
                       "empreinte identique à celle ancrée" if ok_file else
                       ("fichier absent" if payload is None else "empreinte différente de celle ancrée"), cnode)
            msg = signing.contribution_message(round_no=r, clinic_id=clinic, contribution_hash=c["contributionHash"],
                                               n_samples=c["nSamples"], privacy=c["privacy"],
                                               base_model_hash=c["baseModelHash"], federation=c["federationId"])
            key = keys.get(clinic)
            ok_sig = key is not None and signing.verify(key["publicKey"], msg, c["signature"])
            report.add("signature", ok_sig, f"signature de {clinic} valide (non-répudiation)",
                       "vérifiée avec la clé publique enregistrée" if ok_sig else "signature invalide ou clé absente", cnode)
            contrib_nodes.append({
                "clinicId": clinic, "hash": c["contributionHash"], "nSamples": c["nSamples"], "privacy": c["privacy"],
                "txId": c["txId"], "timestamp": c["timestamp"], "fileOk": ok_file, "signatureOk": ok_sig,
                "status": "rejected" if clinic in rejected else "accepted", "reason": rejected.get(clinic),
            })
        # contributions citées par le round mais non ancrées (configuration B) : on les affiche sans preuve
        anchored_ids = {c["clinicId"] for c in contribs}
        for clinic in rnd["accepted"]:
            if clinic not in anchored_ids:
                contrib_nodes.append({"clinicId": clinic, "hash": None, "nSamples": None, "txId": None, "timestamp": None,
                                      "fileOk": None, "signatureOk": None, "status": "accepted", "reason": None,
                                      "anchored": False})
        for clinic, reason in rejected.items():
            if clinic not in anchored_ids:
                contrib_nodes.append({"clinicId": clinic, "hash": None, "nSamples": None, "txId": None, "timestamp": None,
                                      "fileOk": None, "signatureOk": None, "status": "rejected", "reason": reason,
                                      "anchored": False})

        if r == 0:   # le scaler et les agrégats qui l'ont produit
            scaler = _load(ws.scaler_path)
            ok_scaler = scaler is not None and fingerprint(scaler) == rnd["scalerHash"]
            report.add("scaler_file", ok_scaler, "scaler fédéré intact", "empreinte identique à celle ancrée au round 0"
                       if ok_scaler else "scaler absent ou modifié", node)
            if ok_scaler and rnd["contributions"]:
                cited = {c["clinicId"]: c["contributionHash"] for c in rnd["contributions"]}
                produced = {c["clinic_id"]: c["stats_hash"] for c in scaler["contributions"]}
                report.add("scaler_inputs", cited == produced, "le scaler provient bien des agrégats ancrés",
                           "mêmes cliniques, mêmes empreintes" if cited == produced else "le scaler cite d'autres agrégats", node)

        rounds_tree.append({
            "round": r, "modelHash": rnd["modelHash"], "parentModelHash": rnd["parentModelHash"], "scalerHash": rnd["scalerHash"],
            "strategy": rnd["strategy"], "metrics": rnd["metrics"], "txId": rnd["txId"], "timestamp": rnd["timestamp"],
            "recordOk": ok_record, "modelFileOk": ok_model, "contributions": contrib_nodes,
            "accepted": rnd["accepted"], "rejected": rnd["rejected"],
        })
    report.tree["rounds"] = rounds_tree
    report.elapsed_ms += (time.perf_counter() - started) * 1000
    return report


# ---------------------------------------------------------------------------------------------- décision
def audit_decision(ws: Workspace, ledger: Ledger, decision_id: str, backend=None) -> AuditReport:
    started = time.perf_counter()
    report = AuditReport(subject=decision_id)
    check_chain(report, backend, ws)

    d_dir = find_decision_dir(ws, decision_id)
    decision = _load(d_dir / "decision.json") if d_dir else None
    explanation = _load(d_dir / "explanation.json") if d_dir else None
    if decision is None or explanation is None:
        report.add("decision_files", False, "fichiers de la décision présents (stockage hors chaîne)",
                   "decision.json / explanation.json introuvables", "decision")
        report.elapsed_ms = (time.perf_counter() - started) * 1000
        return report
    report.add("decision_files", True, "fichiers de la décision présents (stockage hors chaîne)", "", "decision")

    # 1. la décision est-elle ancrée, et l'explication est-elle celle qui a été ancrée ?
    recomputed = fingerprint(explanation)
    try:
        v = ledger.verify_decision(decision_id, recomputed)
    except LedgerUnavailable as e:
        report.add("decision_anchored", False, "décision ancrée dans le registre", f"registre injoignable : {e}", "decision")
        report.elapsed_ms = (time.perf_counter() - started) * 1000
        return report
    report.add("decision_anchored", v["found"], "décision ancrée dans le registre",
               f"tx {v['decision']['txId'][:16]}..." if v["found"] else "aucune décision de ce nom dans le registre", "decision")
    if not v["found"]:
        report.elapsed_ms = (time.perf_counter() - started) * 1000
        return report
    anchored = v["decision"]
    report.add("explanation_intact", v["explanationMatches"], "explication non modifiée depuis sa remise",
               "empreinte recalculée = empreinte ancrée" if v["explanationMatches"] else
               f"FALSIFIÉE : recalculée {recomputed[:16]}... <> ancrée {anchored['explanationHash'][:16]}...", "decision")

    # 2. le fichier de décision correspond-il à ce qui est ancré ? (champs immuables)
    pairs = [("model_hash", "modelHash"), ("explanation_hash", "explanationHash"), ("clinic_id", "clinicId"),
             ("case_pseudonym", "casePseudonym"), ("predicted_class", "predictedClass")]
    diffs = [a for a, b in pairs if decision.get(a) != anchored.get(b)]
    if abs(float(decision.get("probability", -1)) - float(anchored["probability"])) > 1e-9:
        diffs.append("probability")
    report.add("decision_file", not diffs, "fichier de décision conforme à l'ancrage",
               "tous les champs identiques" if not diffs else f"champs modifiés : {', '.join(diffs)}", "decision")
    report.add("explanation_model", explanation.get("model_hash") == anchored["modelHash"],
               "l'explication concerne le modèle de la décision", "", "decision")

    # 3. le modèle de la décision : certifié ? provenance ?
    report.tree["decision"] = {"id": decision_id, "clinicId": anchored["clinicId"], "casePseudonym": anchored["casePseudonym"],
                               "predictedClass": anchored["predictedClass"], "probability": anchored["probability"],
                               "status": anchored["status"], "statusHistory": anchored["statusHistory"],
                               "txId": anchored["txId"], "timestamp": anchored["timestamp"],
                               "explanationHash": anchored["explanationHash"], "modelHash": anchored["modelHash"]}
    audit_model(ws, ledger, anchored["modelHash"], report)
    report.elapsed_ms = (time.perf_counter() - started) * 1000
    return report
