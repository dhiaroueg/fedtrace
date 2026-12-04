"""Les cinq scénarios de démonstration du sujet (§9), exécutables et vérifiables.

    1. nominal                     fédération -> diagnostic certifié -> empreintes ancrées -> audit « vérifié »
    2. explication falsifiée       le texte stocké hors chaîne est modifié : la vérification le signale
    3. modèle non certifié         modèle remplacé par un modèle entraîné hors fédération : la porte refuse
    4. clinique malveillante       mise à jour empoisonnée ancrée avant l'agrégation : robust l'écarte (rejet ancré),
                                   fedavg l'intègre (visible aussi dans le registre) ; + fichier substitué en transit
    5. indisponibilité et audit    registre arrêté pendant des rounds : mise en file, rejeu sans perte ; porte « fermée »
                                   pendant la panne ; audit complet jusqu'au modèle initial

Chaque scénario retourne un `ScenarioResult` (étapes, verdict, données) : les tests (tests/test_scenarios.py), la
console et `run_scenarios.py` s'en servent. Chaque scénario travaille dans un espace de travail ISOLÉ (copie des
données, outbox et registre à lui) : rien n'est partagé, rien ne pollue le dépôt.
"""
from __future__ import annotations

import json
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

import numpy as np

from anchoring.ledger import Ledger
from clinic import diagnose
from common.fingerprint import fingerprint
from common.model import save_model
from common.preprocess import load_scaler
from common.workspace import ROOT, Workspace
from services.federation import Federation
from services.ledger_env import LocalEnv
from services.provenance import audit_decision, audit_model


@dataclass
class ScenarioResult:
    id: str
    title: str
    steps: list = field(default_factory=list)
    data: dict = field(default_factory=dict)

    def step(self, label: str, ok: bool, detail: str = "") -> bool:
        self.steps.append({"label": label, "ok": bool(ok), "detail": detail})
        return bool(ok)

    @property
    def passed(self) -> bool:
        return all(s["ok"] for s in self.steps)

    def as_dict(self) -> dict:
        return {"id": self.id, "title": self.title, "passed": self.passed, "steps": self.steps, "data": self.data}


def isolated_workspace(base: Optional[Path] = None, federation: str = "fedtrace-ra", data_dir: Optional[Path] = None) -> Workspace:
    """Copie des CSV dans un dossier à part : clés, outbox et registre sont créés là, jamais dans le dépôt.
    `data_dir` : données (et clés) partagées entre plusieurs espaces de travail (réseau Fabric : une clinique garde sa clé)."""
    base = Path(base) if base else Path(tempfile.mkdtemp(prefix="fedtrace_"))
    data = Path(data_dir) if data_dir else base / "data"
    if not (data / "server" / "test.csv").exists():
        for src in (ROOT / "data").rglob("*.csv"):
            dst = data / src.relative_to(ROOT / "data")
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
    return Workspace(data_dir=data, outbox=base / "outbox", federation=federation)


def new_run(env, base: Optional[Path], label: str, config: str = "C", strategy: str = "robust") -> tuple:
    """Espace de travail + fédération pour un scénario, sur le registre de `env`."""
    env = env or LocalEnv()
    base = Path(base) if base else Path(tempfile.mkdtemp(prefix="fedtrace_"))
    ws = isolated_workspace(base, env.federation_id(label), env.data_dir(base))
    return ws, Federation(ws, config=config, strategy=strategy, backend=env.backend(ws))


def auditor(fed: Federation) -> Ledger:
    return Ledger(fed.backend, fed.ws.federation, "AuditorMSP")


def _nominal_federation(env, base, label: str, rounds: int, strategy: str = "robust") -> tuple:
    ws, fed = new_run(env, base, label, "C", strategy)
    fed.run(rounds)
    fed.flush_all()
    return ws, fed


# ======================================================================================== 1. nominal
def scenario_nominal(base: Optional[Path] = None, rounds: int = 5, env=None) -> ScenarioResult:
    res = ScenarioResult("nominal", "Scénario nominal : fédération, diagnostic certifié, empreintes ancrées")
    env = env or LocalEnv()
    ws, fed = _nominal_federation(env, base, "nominal", rounds)
    led = auditor(fed)
    summary = led.summary()
    res.step(f"fédération de {len(fed.clinics)} cliniques sur {rounds} rounds", summary["rounds"] == rounds + 1,
             f"{summary['rounds']} rounds, {summary['contributions']} contributions, {summary['models']} modèles ancrés")
    res.step("aucun ancrage en attente", fed.pending_count() == 0, "files d'attente vides")
    final = fed.final_record()
    prov = led.get_model_provenance(final["model_hash"])
    res.step("modèle final certifié et provenance complète", led.verify_model(final["model_hash"])["certified"] and prov["complete"],
             f"modèle {final['model_hash'][:16]}... (round {final['round']}), {len(prov['chain'])} rounds remontés")
    out = diagnose.run(ws, "clinic_1", 5, anchoring=fed.anchoring("clinic_1"))
    res.step("porte de certification : diagnostic autorisé", not out["refused"], out["gate"].reason)
    d = out["decision"]
    anchored = led.get_decision(d["decision_id"])
    res.step("décision ancrée avec l'empreinte du modèle et celle de l'explication",
             anchored is not None and anchored["modelHash"] == d["model_hash"] and anchored["explanationHash"] == d["explanation_hash"],
             f"décision {d['decision_id']}, tx {anchored['txId'][:16]}..." if anchored else "absente")
    report = audit_decision(ws, led, d["decision_id"], fed.backend)
    res.step("audit : décision vérifiée de bout en bout", report.verdict == "VERIFIED",
             f"{len(report.checks)} contrôles, {report.elapsed_ms:.1f} ms")
    res.data.update({"workspace": ws, "federation": fed, "decision": d, "decision_dir": out["dir"], "report": report.as_dict()})
    return res


# ======================================================================================== 2. explication falsifiée
def scenario_falsified_explanation(base: Optional[Path] = None, rounds: int = 4, env=None) -> ScenarioResult:
    res = ScenarioResult("falsified_explanation", "Explication falsifiée après sa remise")
    env = env or LocalEnv()
    ws, fed = _nominal_federation(env, base, "falsified", rounds)
    led = auditor(fed)
    out = diagnose.run(ws, "clinic_1", 7, anchoring=fed.anchoring("clinic_1"))
    did = out["decision"]["decision_id"]
    path = out["dir"] / "explanation.json"
    before = audit_decision(ws, led, did, fed.backend)
    res.step("avant falsification : décision vérifiée", before.verdict == "VERIFIED")

    # on retire le facteur le plus gênant (celui qui pèse le plus dans le diagnostic)
    explanation = json.loads(path.read_text(encoding="utf-8"))
    removed = explanation["contributions"].pop(0)
    path.write_text(json.dumps(explanation, indent=2, sort_keys=True), encoding="utf-8")
    after = audit_decision(ws, led, did, fed.backend)
    res.step(f"explication retouchée (facteur « {removed['feature']} » retiré) : falsification détectée",
             after.verdict == "ANOMALY" and any(c.id == "explanation_intact" and not c.ok for c in after.checks),
             next((c.detail for c in after.checks if c.id == "explanation_intact"), ""))

    # variante : le falsificateur corrige AUSSI le fichier de décision pour y mettre la nouvelle empreinte
    dpath = out["dir"] / "decision.json"
    decision = json.loads(dpath.read_text(encoding="utf-8"))
    decision["explanation_hash"] = fingerprint(explanation)
    dpath.write_text(json.dumps(decision, indent=2, sort_keys=True), encoding="utf-8")
    both = audit_decision(ws, led, did, fed.backend)
    res.step("le falsificateur corrige aussi decision.json : toujours détecté (la référence est le registre)",
             both.verdict == "ANOMALY" and any(c.id == "explanation_intact" and not c.ok for c in both.checks),
             "empreinte ancrée inchangée dans le registre")
    res.data.update({"before": before.as_dict(), "after": after.as_dict(), "both": both.as_dict(), "decision_id": did})
    return res


# ======================================================================================== 3. modèle non certifié
def scenario_uncertified_model(base: Optional[Path] = None, rounds: int = 4, env=None) -> ScenarioResult:
    res = ScenarioResult("uncertified_model", "Modèle remplacé par un modèle entraîné hors fédération")
    env = env or LocalEnv()
    ws, fed = _nominal_federation(env, base, "uncertified", rounds)
    led = auditor(fed)
    clinic = fed.anchoring("clinic_1")
    ok_out = diagnose.run(ws, "clinic_1", 3, anchoring=clinic)
    res.step("modèle de la fédération : diagnostic autorisé", not ok_out["refused"])

    # le modèle déployé est remplacé : mêmes dimensions, même scaler, mais entraîné hors fédération
    _, scaler_hash = load_scaler(ws.scaler_path)
    rng = np.random.default_rng(7)
    rogue = {"W": rng.normal(0, 1, (3, 6)), "b": rng.normal(0, 1, 3)}
    deployed = ws.model_path(rounds)
    genuine = deployed.read_text(encoding="utf-8")
    save_model(rogue, scaler_hash, deployed)
    out = diagnose.run(ws, "clinic_1", 3, anchoring=clinic)
    res.step("modèle substitué : la porte ne trouve aucun round correspondant et REFUSE", out["refused"] and out["gate"].status == "unknown",
             out["gate"].reason)
    res.step("aucune décision n'a été produite ni ancrée", "decision" not in out and led.summary()["decisions"] == 1,
             f"{led.summary()['decisions']} décision au registre (celle d'avant la substitution)")

    # sans registre (configuration A/B), la porte locale se laisse tromper si on modifie aussi le fichier de round
    from services.gate import LocalFileGate
    rpath = ws.round_path(rounds)
    record = json.loads(rpath.read_text(encoding="utf-8"))
    record["model_hash"] = fingerprint(json.loads(deployed.read_text(encoding="utf-8")))
    rpath.write_text(json.dumps(record, indent=2, sort_keys=True), encoding="utf-8")
    local = LocalFileGate(ws).check(record["model_hash"])
    res.step("contraste : la porte par fichiers locaux (A/B) est trompée si l'on retouche aussi le compte rendu",
             local.allowed, "c'est précisément ce que le registre empêche")
    again = diagnose.run(ws, "clinic_1", 3, anchoring=clinic)
    res.step("la porte du registre (C) refuse toujours", again["refused"])

    # modèle réel mais RÉVOQUÉ par l'agrégateur (extension : révocation tracée)
    deployed.write_text(genuine, encoding="utf-8")
    rpath.write_text(json.dumps(fed.records[rounds], indent=2, sort_keys=True), encoding="utf-8")
    genuine_hash = fed.records[rounds]["model_hash"]
    job = fed.anchoring("aggregator").revoke_model(genuine_hash, "defaut detecte apres audit (demonstration)")
    revoked = diagnose.run(ws, "clinic_1", 3, anchoring=clinic)
    res.step("modèle révoqué (révocation tracée) : la porte refuse", job.status == "done" and revoked["refused"] and revoked["gate"].status == "revoked",
             revoked["gate"].reason)
    res.data.update({"workspace": ws, "federation": fed})
    return res


# ======================================================================================== 4. clinique malveillante
def scenario_malicious_clinic(base: Optional[Path] = None, rounds: int = 6, attacker: str = "clinic_3", start: int = 3,
                              factor: float = 10.0, env=None) -> ScenarioResult:
    res = ScenarioResult("malicious_clinic", f"Clinique malveillante ({attacker} empoisonne à partir du round {start})")
    env = env or LocalEnv()
    base = Path(base) if base else Path(tempfile.mkdtemp(prefix="fedtrace_attack_"))
    results = {}
    for strategy in ("robust", "fedavg"):
        ws, fed = new_run(env, base / strategy, f"atk{strategy}", "C", strategy)
        fed.run(rounds, attackers={attacker: factor}, attack_from=start)
        fed.flush_all()
        results[strategy] = (ws, fed)
    ws_r, fed_r = results["robust"]
    ws_f, fed_f = results["fedavg"]
    led_r, led_f = auditor(fed_r), auditor(fed_f)

    # --- robust : la contribution empoisonnée est écartée ET ce rejet est ancré
    rr = led_r.get_round(start)
    rejected = [x["clinicId"] for x in rr["rejected"]]
    res.step(f"robust : {attacker} est écartée dès le round {start}", rejected == [attacker], rr["rejected"][0]["reason"] if rr["rejected"] else "")
    anchored_all = all(led_r.get_round(r)["rejected"] and led_r.get_round(r)["rejected"][0]["clinicId"] == attacker
                       for r in range(start, rounds + 1))
    res.step(f"robust : le rejet est ancré à CHAQUE round attaqué ({start}..{rounds})", anchored_all, "preuve d'exclusion dans le registre")
    contrib = led_r.get_contribution(start, attacker)
    res.step("la contribution empoisonnée avait été ancrée AVANT l'agrégation (non-répudiation)",
             contrib is not None and contrib["round"] == start, f"tx {contrib['txId'][:16]}..., signature de {attacker}" if contrib else "")
    prov = audit_model(ws_r, led_r, fed_r.final_record()["model_hash"])
    node = next(n for rnd in prov.tree["rounds"] if rnd["round"] == start for n in rnd["contributions"] if n["clinicId"] == attacker)
    res.step("audit : l'attaque a eu lieu, et on sait d'où elle venait (empreinte, signature valide, rejet)",
             node["signatureOk"] and node["fileOk"] and node["status"] == "rejected", f"{attacker} : {node['reason']}")
    acc_r = fed_r.final_record()["metrics"]["accuracy"]

    # --- fedavg : la même attaque est intégrée au modèle (visible aussi dans le registre)
    rf = led_f.get_round(start)
    res.step("fedavg : la contribution empoisonnée est INTÉGRÉE au modèle", attacker in rf["accepted"] and not rf["rejected"],
             f"retenues : {', '.join(rf['accepted'])}")
    acc_f = fed_f.final_record()["metrics"]["accuracy"]
    res.step("fedavg : le modèle se dégrade, et cette dégradation est opposable (métriques ancrées)", acc_f < acc_r - 0.02,
             f"précision finale robust {acc_r:.3f} contre fedavg {acc_f:.3f}")
    prov_f = audit_model(ws_f, led_f, fed_f.final_record()["model_hash"])
    nf = next(n for rnd in prov_f.tree["rounds"] if rnd["round"] == start for n in rnd["contributions"] if n["clinicId"] == attacker)
    res.step("fedavg : l'audit montre la contribution empoisonnée acceptée, signée et ancrée",
             nf["status"] == "accepted" and nf["signatureOk"], f"{attacker} acceptée au round {start} (empreinte {nf['hash'][:16]}...)")

    # --- fichier substitué en transit : la clinique a ancré une chose, le serveur en reçoit une autre
    ws_s, fed_s = new_run(env, base / "substitution", "subst", "C", "robust")
    fed_s.start()
    fed_s.run_round(1)
    from clinic import local_train
    for c in fed_s.clinics:
        local_train.run(ws_s, c, 2, fed_s.anchoring(c))
    victim = "clinic_2"
    upath = ws_s.update_path(victim, 2)
    update = json.loads(upath.read_text(encoding="utf-8"))
    update["W"][0][0] += 0.25                                  # le fichier est retouché après l'ancrage
    upath.write_text(json.dumps(update, indent=2, sort_keys=True), encoding="utf-8")
    from server import aggregate
    out = aggregate.run(ws_s, 2, "robust", fed_s.clinics, fed_s.anchoring("aggregator"))
    rec = out["record"]
    res.step("fichier modifié entre l'ancrage et l'envoi : écarté (« substitution »), et le round reste certifiable",
             [x["clinic_id"] for x in rec["rejected"]] == [victim] and out["job"].status == "done",
             rec["rejected"][0]["reason"] if rec["rejected"] else "")
    res.data.update({"robust": {"workspace": ws_r, "federation": fed_r, "final_accuracy": acc_r},
                     "fedavg": {"workspace": ws_f, "federation": fed_f, "final_accuracy": acc_f},
                     "curve": {s: [fed.records[r]["metrics"]["accuracy"] for r in range(rounds + 1)]
                               for s, (_, fed) in results.items()}})
    return res


# ======================================================================================== 5. indisponibilité et audit
def scenario_outage(base: Optional[Path] = None, rounds: int = 6, down_from: int = 3, down_to: int = 4, env=None) -> ScenarioResult:
    res = ScenarioResult("outage", f"Registre arrêté pendant les rounds {down_from} à {down_to} : mise en file et rejeu")
    env = env or LocalEnv()
    ws, fed = new_run(env, base, "outage", "C", "robust")
    fed.start()
    for r in range(1, down_from):
        fed.run_round(r)
    env.set_down(fed, True)
    for r in range(down_from, down_to + 1):
        fed.run_round(r)
    pending = fed.pending_count()
    res.step(f"registre arrêté : la fédération continue (rounds {down_from} à {down_to})", all(r in fed.records for r in range(down_from, down_to + 1)),
             "l'entraînement n'attend pas le registre")
    res.step("les ancrages sont mis en file d'attente durable", pending > 0, f"{pending} ancrage(s) en attente")
    clinic = fed.anchoring("clinic_1")
    out = diagnose.run(ws, "clinic_1", 2, anchoring=clinic)
    res.step("porte de certification « fermée » pendant la panne : diagnostic refusé", out["refused"] and out["gate"].status == "unreachable",
             out["gate"].reason)
    env.set_down(fed, False)
    flushed = fed.flush_all()
    res.step("redémarrage du registre : rejeu de la file, sans perte", flushed["pending"] == 0 and flushed["rejected"] == 0,
             f"{flushed['done']} ancrage(s) rejoué(s), {flushed['pending']} en attente, {flushed['rejected']} refusé(s)")
    for r in range(down_to + 1, rounds + 1):
        fed.run_round(r)
    fed.flush_all()
    led = auditor(fed)
    summary = led.summary()
    res.step("le registre contient TOUS les rounds et TOUTES les contributions", summary["rounds"] == rounds + 1 and summary["contributions"] == 3 * (rounds + 1),
             f"{summary['rounds']} rounds, {summary['contributions']} contributions")
    chain_ok, chain_detail = env.chain_check(fed)
    res.step("la chaîne du registre est intègre", chain_ok, chain_detail)
    again = diagnose.run(ws, "clinic_1", 2, anchoring=clinic)
    res.step("porte rouverte : diagnostic autorisé", not again["refused"], again["gate"].reason)
    report = audit_decision(ws, led, again["decision"]["decision_id"], fed.backend)
    tree_rounds = [n["round"] for n in report.tree["rounds"]]
    res.step("audit : depuis ce diagnostic, remontée de l'arbre complet jusqu'au modèle initial",
             report.verdict == "VERIFIED" and tree_rounds == list(range(rounds, -1, -1)),
             f"rounds {tree_rounds[0]} -> {tree_rounds[-1]}, {len(report.checks)} contrôles, verdict {report.verdict}")
    res.data.update({"workspace": ws, "federation": fed, "report": report.as_dict()})
    return res


ALL_SCENARIOS: dict = {
    "nominal": scenario_nominal,
    "falsified_explanation": scenario_falsified_explanation,
    "uncertified_model": scenario_uncertified_model,
    "malicious_clinic": scenario_malicious_clinic,
    "outage": scenario_outage,
}
