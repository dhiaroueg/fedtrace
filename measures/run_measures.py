"""Mesures FedTrace (sujet §10) : combien coûte l'ancrage, et que prouve-t-il vraiment ?

    python -m measures.run_measures                 mesures complètes (≈ 2 à 4 minutes)
    python -m measures.run_measures --quick         version rapide (≈ 20 secondes) : mêmes mesures, moins d'essais
    python -m measures.run_measures --fabric        ajoute les mesures sur le réseau Fabric (passerelle démarrée)
    python -m measures.run_measures --only falsification,gate

Produit, dans `results/` : measures.json (lu par la console, onglet « Mesures »), measures.csv et measures.md.

Chaque mesure travaille dans un espace de travail JETABLE (dossier temporaire) : rien n'est écrit dans le dépôt,
sauf les trois fichiers de résultats. Toutes les mesures utilisent le VRAI pipeline (cliniques, serveur, agent
d'ancrage, contrat, audit) : aucune valeur n'est simulée ni saisie à la main.

    1. overhead        durée d'un round selon la configuration A / B / C (médiane, plusieurs répétitions)
    2. bytesVsModel    octets envoyés au registre par round selon la taille du modèle (21 paramètres -> 10 millions)
    3. provenance      temps pour reconstruire l'arbre de provenance d'un modèle selon sa profondeur
    4. falsification   falsifications appliquées une à une : sont-elles TOUTES détectées ? (et zéro fausse alerte)
    5. gate            la porte de certification : faux refus, faux accords, comportement pendant une panne
    6. ledgerGrowth    croissance du registre, round après round
    7. utility         précision du modèle fédéré, local seul, centralisé ; sous attaque, avec et sans filtrage robuste
    8. signatures      coût d'une signature et d'une vérification Ed25519
    9. fabric          (option) coût de l'ancrage sur le réseau Fabric réel : bloquant ou différé
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import platform
import shutil
import statistics
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402

from anchoring.errors import ContractError, LedgerUnavailable  # noqa: E402
from anchoring.facade import make_backend  # noqa: E402
from anchoring.ledger import Ledger  # noqa: E402
from anchoring.local_ledger import GENESIS_HASH, block_hash, derive_tx_id  # noqa: E402
from anchoring.payloads import round_payload  # noqa: E402
from clinic import diagnose  # noqa: E402
from clinic.local_train import LOCAL_EPOCHS, train_local  # noqa: E402
from common import signing  # noqa: E402
from common.console import setup_console  # noqa: E402
from common.fingerprint import tensor_fingerprint  # noqa: E402
from common.model import init_params, load_model, model_fingerprint, save_model  # noqa: E402
from common.preprocess import load_dataset  # noqa: E402
from common.workspace import DEFAULT_CLINICS, Workspace  # noqa: E402
from server.aggregate import evaluate  # noqa: E402
from services.federation import Federation  # noqa: E402
from services.ledger_env import FabricEnv, LocalEnv  # noqa: E402
from services.provenance import audit_decision, audit_model  # noqa: E402
from services.scenarios import auditor, isolated_workspace  # noqa: E402

RESULTS_DIR = ROOT / "results"
SECTIONS = ["overhead", "bytesVsModel", "provenance", "falsification", "gate", "ledgerGrowth", "utility", "signatures", "fabric"]

# Registre utilisé par toutes les mesures : LocalEnv (par défaut) ou FabricEnv (option --ledger fabric)
ENV = LocalEnv()

CONFIG_LABELS = {
    "A": "A : fédération seule (aucun registre)",
    "B": "B : modèles et rounds ancrés (porte = fichiers locaux)",
    "C": "C : contributions signées + rounds + décisions (porte = registre)",
}


# ---------------------------------------------------------------------------------------------- outils
def med(values) -> float:
    values = list(values)
    return float(statistics.median(values)) if values else 0.0


def percentile(values, q: float) -> float:
    values = sorted(values)
    if not values:
        return 0.0
    k = (len(values) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(values) - 1)
    return float(values[lo] + (values[hi] - values[lo]) * (k - lo))


def say(text: str = "") -> None:
    print(text, flush=True)


class TimedBackend:
    """Enveloppe un registre et chronomètre chaque transaction (écriture) : distribution des latences."""

    def __init__(self, inner):
        self.inner = inner
        self.latencies: list = []

    def submit(self, msp, fn, args):
        t0 = time.perf_counter()
        try:
            return self.inner.submit(msp, fn, args)
        finally:
            self.latencies.append((time.perf_counter() - t0) * 1000.0)

    def __getattr__(self, name):
        return getattr(self.inner, name)


def make_run(base, label: str, config: str = "C", strategy: str = "robust", env=None, timed: bool = False, sync: bool = True,
             clinics: Optional[list] = None):
    """Espace de travail isolé + fédération (registre local par défaut)."""
    env = env or ENV
    base = Path(base)
    base.mkdir(parents=True, exist_ok=True)
    ws = isolated_workspace(base, env.federation_id(label), env.data_dir(base))
    backend = None if config == "A" else (env.backend(ws) or make_backend("local", ws))   # LocalEnv : le registre est un fichier de ws
    if timed and backend is not None:
        backend = TimedBackend(backend)
    return ws, Federation(ws, config=config, strategy=strategy, clinics=clinics, backend=backend, sync=sync)


# ---------------------------------------------------------------------------------------------- 1. surcoût
def measure_overhead(base: Path, rounds: int, repeats: int) -> dict:
    rows, per_config, latencies = [], {}, []
    for cfg in "ABC":
        round_ms, anchor_ms, txs, wire = [], [], [], []
        for rep in range(repeats):
            ws, fed = make_run(base / f"ovh_{cfg}_{rep}", f"ovh-{cfg.lower()}-{rep}", cfg, timed=(cfg == "C"))
            fed.run(rounds)
            fed.flush_all()
            for t in fed.timings[1:]:           # sans le round 0 (création des clés, scaler)
                round_ms.append(t.total_ms)
                anchor_ms.append(t.anchoring_ms)
                txs.append(t.txs)
                wire.append(t.wire_bytes)
            if cfg == "C":
                latencies.extend(fed.backend.latencies)
        per_config[cfg] = {"roundMs": med(round_ms), "anchoringMs": med(anchor_ms), "txsPerRound": statistics.mean(txs),
                           "wireBytesPerRound": statistics.mean(wire)}
    base_ms = per_config["A"]["roundMs"]
    for cfg in "ABC":
        c = per_config[cfg]
        rows.append({"config": cfg, "label": CONFIG_LABELS[cfg], "roundMs": round(c["roundMs"], 2),
                     "anchoringMs": round(c["anchoringMs"], 2), "txsPerRound": round(c["txsPerRound"], 2),
                     "wireBytesPerRound": round(c["wireBytesPerRound"], 1),
                     "overheadPct": None if cfg == "A" else round((c["roundMs"] / base_ms - 1) * 100, 1)})
    tx = {"n": len(latencies), "medianMs": round(med(latencies), 2), "p95Ms": round(percentile(latencies, 0.95), 2),
          "maxMs": round(max(latencies), 2) if latencies else 0.0}
    c_row = rows[2]
    if ENV.kind == "fabric":
        note = (f"Réseau Fabric réel (4 organisations, Raft, endossement 3 sur 4) : {tx['medianMs']} ms par transaction (médiane), "
                f"{c_row['txsPerRound']:.0f} transactions et {c_row['wireBytesPerRound']:.0f} octets par round, mode bloquant.")
    else:
        note = (f"Registre local à un seul nœud (fichier chaîné, fsync à chaque bloc) : {tx['medianMs']} ms par transaction (médiane), "
                f"{c_row['txsPerRound']:.0f} transactions et {c_row['wireBytesPerRound']:.0f} octets par round. "
                "Sur Fabric, chaque transaction attend la validation par la majorité des organisations (≈ 2 s) : voir la section Fabric ; "
                "la file d'attente permet de ne pas faire attendre l'apprentissage.")
    return {"rows": rows, "note": note, "txLatency": tx, "wirePerRound": c_row["wireBytesPerRound"]}


# ---------------------------------------------------------------------------------------------- 2. octets / taille du modèle
def measure_bytes_vs_model(base: Path, wire_per_round: float) -> dict:
    ws, fed = make_run(base / "bytes", "bytes", "C")
    fed.run(2)
    fed.flush_all()
    sample = dict(fed.records[2])
    sizes = [21, 1_000, 100_000, 1_000_000, 10_000_000]
    rows, payload_sizes = [], set()
    for n in sizes:
        tensor = np.random.default_rng(n).standard_normal(n).astype(np.float32)
        t0 = time.perf_counter()
        digest = tensor_fingerprint({"weights": tensor})
        fingerprint_ms = (time.perf_counter() - t0) * 1000
        record = dict(sample)
        record["model_hash"] = digest
        payload = round_payload(record, with_contributions=True)
        payload_bytes = len(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8"))
        payload_sizes.add(payload_bytes)
        rows.append({"nParams": n, "modelBytes": 4 * n, "anchoredBytesPerRound": round(wire_per_round, 1),
                     "roundPayloadBytes": payload_bytes, "fingerprintMs": round(fingerprint_ms, 2)})
        del tensor
    return {"rows": rows, "constant": len(payload_sizes) == 1}


# ---------------------------------------------------------------------------------------------- 3. provenance / profondeur
def measure_provenance(base: Path, depth: int, repeats: int) -> list:
    ws, fed = make_run(base / "prov", "prov", "C")
    fed.run(depth)
    fed.flush_all()
    points = sorted({d for d in (1, 2, 3, 4, 6, 8, 10, 12, 16, 20, 24, 30) if d <= depth} | {depth})
    rows = []
    for d in points:
        model_hash = fed.records[d]["model_hash"]
        cold, warm, report = [], [], None
        for _ in range(max(1, repeats)):
            # nouveau « processus » : le registre est relu et toute la chaîne revérifiée
            led = Ledger(ENV.backend(ws) or make_backend("local", ws), ws.federation, "AuditorMSP")
            t0 = time.perf_counter()
            report = audit_model(ws, led, model_hash)
            cold.append((time.perf_counter() - t0) * 1000)
            t1 = time.perf_counter()
            audit_model(ws, led, model_hash)
            warm.append((time.perf_counter() - t1) * 1000)
        rows.append({"depth": d + 1, "ms": round(med(cold), 2), "msWarm": round(med(warm), 2), "checks": len(report.checks),
                     "verdict": report.verdict})
    return rows


# ---------------------------------------------------------------------------------------------- 4. falsifications
def _numeric_paths(obj, path=()):
    if isinstance(obj, dict):
        for key in sorted(obj):
            yield from _numeric_paths(obj[key], path + (key,))
    elif isinstance(obj, list):
        for i, value in enumerate(obj):
            yield from _numeric_paths(value, path + (i,))
    elif isinstance(obj, (int, float)) and not isinstance(obj, bool):
        yield path


def _bump(obj, t: int) -> None:
    """Modifie UNE valeur numérique (la t-ième, modulo) : +1 pour un entier, +1e-9 pour un décimal."""
    paths = list(_numeric_paths(obj))
    path = paths[t % len(paths)]
    parent = obj
    for key in path[:-1]:
        parent = parent[key]
    value = parent[path[-1]]
    parent[path[-1]] = value + 1 if isinstance(value, int) else value + 1e-9


def _edit_json(path: Path, edit: Callable) -> Callable:
    raw = path.read_bytes()
    data = json.loads(raw)
    edit(data)
    path.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
    return lambda: path.write_bytes(raw)


def _set(key, value_fn):
    def edit(d):
        d[key] = value_fn(d[key])
    return edit


EXPLANATION_EDITS = [
    lambda d: d["contributions"].pop(0),                                                        # un facteur retiré
    lambda d: d["contributions"][0].__setitem__("contribution", round(d["contributions"][0]["contribution"] + 0.05, 6)),
    lambda d: d["contributions"].reverse(),                                                     # facteurs réordonnés
    lambda d: d.__setitem__("predicted_label", "sain" if d["predicted_label"] != "sain" else "seropositif"),
    lambda d: d.__setitem__("intercept", round(d["intercept"] + 0.01, 6)),
]
DECISION_EDITS = [
    _set("probability", lambda v: round(min(0.999999, float(v) + 0.05), 6)),
    _set("predicted_class", lambda v: (int(v) + 1) % 3),
    _set("clinic_id", lambda v: "clinic_1" if v != "clinic_1" else "clinic_2"),
    _set("model_hash", lambda v: ("0" if v[0] != "0" else "1") + v[1:]),
    _set("case_pseudonym", lambda v: v[:-1] + ("0" if v[-1] != "0" else "1")),
]


def _rewrite_chain(rows: list, idx: int, change: Callable, rehash_tx: bool) -> list:
    """Réécrit le bloc `idx` puis RECALCULE les empreintes de tous les blocs suivants.
    rehash_tx=False : l'attaquant ne recalcule pas les identifiants de transaction (chaîne d'empreintes cohérente seulement).
    rehash_tx=True  : il recalcule tout, y compris les identifiants cités dans les valeurs écrites (réécriture complète)."""
    blocks = [json.loads(r) for r in rows]
    change(blocks[idx])
    previous = blocks[idx - 1]["hash"] if idx > 0 else GENESIS_HASH
    for j in range(idx, len(blocks)):
        b = blocks[j]
        b["previousHash"] = previous
        if rehash_tx:
            old = b["txId"]
            new = derive_tx_id(b["number"], previous, b["caller"], b["function"], b["args"])
            b["writes"] = [[k, v.replace(old, new)] for k, v in b["writes"]]
            b["txId"] = new
        b["hash"] = block_hash(b)
        previous = b["hash"]
    return [json.dumps(b, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8") for b in blocks]


def _tamper_block(rows: list, idx: int, change: Callable) -> list:
    """Modifie le contenu du bloc `idx` SANS toucher à son empreinte (falsification maladroite)."""
    out = list(rows)
    block = json.loads(out[idx])
    change(block)
    out[idx] = json.dumps(block, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return out


def _inflate_contribution(block: dict) -> None:
    """Gonfle l'effectif déclaré d'une contribution, DANS les arguments ET dans la valeur écrite (attaquant cohérent)."""
    block["args"][3] = str(int(block["args"][3]) + 1)
    writes = []
    for key, value in block["writes"]:
        v = json.loads(value)
        if "nSamples" in v:
            v["nSamples"] = int(v["nSamples"]) + 1
        writes.append([key, json.dumps(v, sort_keys=True, separators=(",", ":"), ensure_ascii=False)])
    block["writes"] = writes


@dataclass
class Case:
    id: str
    label: str
    layer: str          # hors chaîne | registre | écriture
    audit: str          # decision | model
    expect: set         # un de ces contrôles doit échouer
    apply: Callable     # apply(t) -> fonction de restauration


def measure_falsification(base: Path, rounds: int, trials: int) -> dict:
    ws, fed = make_run(base / "falsif", "falsif", "C")
    fed.run(rounds)
    fed.flush_all()
    n_test = len(load_dataset(ws.test_csv, ws.scaler_path)[1])
    decisions = []
    for i in range(6):
        clinic = DEFAULT_CLINICS[i % 3]
        out = diagnose.run(ws, clinic, 1 + (i * 97) % n_test, anchoring=fed.anchoring(clinic))
        assert not out["refused"], out["gate"].reason
        decisions.append({"id": out["decision"]["decision_id"], "dir": Path(out["dir"]), "clinic": clinic})
    fed.flush_all()
    final_hash = fed.final_record()["model_hash"]
    led = auditor(fed)
    backend = fed.backend

    def run_audit(kind: str, t: int):
        if kind == "model":
            return audit_model(ws, led, final_hash)
        return audit_decision(ws, led, decisions[t % len(decisions)]["id"], backend)

    on_local = ENV.kind == "local"             # sur Fabric, le registre n'est pas un fichier : on ne peut pas le réécrire
    ledger_path = ws.ledger_path if on_local else None
    all_rows = ledger_path.read_bytes().splitlines() if on_local else []
    contrib_blocks = [i for i, row in enumerate(all_rows) if json.loads(row)["function"] == "AnchorContribution"]

    def ledger_case(change_rows: Callable) -> Callable:
        def apply(t):
            original = ledger_path.read_bytes()
            ledger_path.write_bytes(b"\n".join(change_rows(t)) + b"\n")
            backend._reset()

            def restore():
                ledger_path.write_bytes(original)
                backend._reset()
            return restore
        return apply

    def pick(t):
        return contrib_blocks[(t * 5 + 3) % len(contrib_blocks)]

    cases = [
        Case("explanation", "Explication modifiée après sa remise (fichier hors chaîne)", "hors chaîne", "decision", {"explanation_intact"},
             lambda t: _edit_json(decisions[t % len(decisions)]["dir"] / "explanation.json", EXPLANATION_EDITS[t % len(EXPLANATION_EDITS)])),
        Case("decision", "Fichier de décision modifié (probabilité, classe, clinique, modèle, pseudonyme)", "hors chaîne", "decision", {"decision_file"},
             lambda t: _edit_json(decisions[t % len(decisions)]["dir"] / "decision.json", DECISION_EDITS[t % len(DECISION_EDITS)])),
        Case("model_file", "Poids d'un modèle modifiés d'un seul chiffre (+1e-9)", "hors chaîne", "model", {"model_file"},
             lambda t: _edit_json(ws.model_path(t % (rounds + 1)), lambda d: _bump(d, t))),
        Case("round_record", "Compte rendu d'un round modifié (métriques, retenues, écartées)", "hors chaîne", "model", {"round_record"},
             lambda t: _edit_json(ws.round_path(t % (rounds + 1)), lambda d: _bump(d, t))),
        Case("contribution_file", "Mise à jour d'une clinique modifiée après son ancrage", "hors chaîne", "model", {"contribution_file"},
             lambda t: _edit_json(ws.update_path(DEFAULT_CLINICS[t % 3], 1 + (t // 3) % rounds), lambda d: _bump(d, t))),
        Case("stats_file", "Agrégats statistiques du round 0 modifiés", "hors chaîne", "model", {"contribution_file"},
             lambda t: _edit_json(ws.stats_path(DEFAULT_CLINICS[t % 3]), lambda d: _bump(d, t))),
        Case("scaler_file", "Normalisation fédérée (scaler) modifiée", "hors chaîne", "model", {"scaler_file"},
             lambda t: _edit_json(ws.scaler_path, lambda d: _bump(d, t))),
        Case("ledger_content", "Bloc du registre modifié (empreinte non recalculée)", "registre", "decision", {"chain"},
             ledger_case(lambda t: _tamper_block(all_rows, pick(t), _inflate_contribution))),
        Case("ledger_rehash", "Bloc réécrit, empreintes de la chaîne recalculées (identifiants conservés)", "registre", "decision", {"chain"},
             ledger_case(lambda t: _rewrite_chain(all_rows, pick(t), _inflate_contribution, False))),
        Case("ledger_full_rewrite", "Réécriture COMPLÈTE : contenu, empreintes et identifiants recalculés", "registre", "decision", {"receipts", "signature"},
             ledger_case(lambda t: _rewrite_chain(all_rows, pick(t), _inflate_contribution, True))),
        Case("ledger_truncate", "Derniers blocs supprimés (chaîne tronquée sans casser le chaînage)", "registre", "decision", {"receipts"},
             ledger_case(lambda t: all_rows[: len(all_rows) - (1 + t % 3)])),
        Case("ledger_delete_block", "Bloc supprimé au milieu de la chaîne", "registre", "decision", {"chain"},
             ledger_case(lambda t: [r for i, r in enumerate(all_rows) if i != pick(t)])),
    ]

    if not on_local:
        cases = [c for c in cases if c.layer != "registre"]
    results, controls, false_alarms = [], 0, 0
    # contrôles préalables : sans falsification, tout doit être « vérifié »
    for t in range(len(decisions)):
        controls += 1
        false_alarms += run_audit("decision", t).verdict != "VERIFIED"
    controls += 1
    false_alarms += run_audit("model", 0).verdict != "VERIFIED"

    for case in cases:
        detected, missed = 0, []
        for t in range(trials):
            restore = case.apply(t)
            try:
                report = run_audit(case.audit, t)
                failed = {c.id for c in report.checks if not c.ok}
                if failed & case.expect:
                    detected += 1
                else:
                    missed.append({"trial": t, "failedChecks": sorted(failed)})
            finally:
                restore()
        # contrôle après restauration : le système doit redevenir « vérifié »
        controls += 2
        false_alarms += run_audit("decision", 0).verdict != "VERIFIED"
        false_alarms += run_audit("model", 0).verdict != "VERIFIED"
        results.append({"id": case.id, "label": case.label, "layer": case.layer, "trials": trials, "detected": detected,
                        "expected": sorted(case.expect), "missed": missed})
        say(f"   {case.label[:78]:<78} {detected}/{trials}")

    results.extend(_write_rules(base, trials))
    total = sum(r["trials"] for r in results)
    found = sum(r["detected"] for r in results)
    by_layer = {}
    for r in results:
        layer = by_layer.setdefault(r["layer"], {"trials": 0, "detected": 0})
        layer["trials"] += r["trials"]
        layer["detected"] += r["detected"]
    return {"cases": results, "trials": total, "detected": found, "rate": found / total if total else 0.0,
            "byLayer": by_layer, "controls": controls, "falseAlarms": false_alarms}


def _write_rules(base: Path, trials: int) -> list:
    """Falsifications tentées À L'ÉCRITURE : le contrat doit les refuser (rien n'est ancré)."""
    ws, fed = make_run(base / "writes", "writes", "C")
    fed.run(2)
    fed.flush_all()
    backend, fid = fed.backend, ws.federation
    signers = {c: signing.ClinicSigner(c, ws.signing_key_path(c)) for c in DEFAULT_CLINICS}
    msp = {c: f"Clinic{c[-1]}MSP" for c in DEFAULT_CLINICS}
    base_model = fed.records[2]["model_hash"]
    height_of = getattr(backend, "height", None)           # absent sur Fabric (la hauteur y est celle de la chaîne partagée)
    height_before = height_of() if height_of else None

    def sign(clinic: str, by: str, round_no: int, digest: str, n: int = 100) -> str:
        message = signing.contribution_message(round_no=round_no, clinic_id=clinic, contribution_hash=digest, n_samples=n,
                                               privacy="none", base_model_hash=base_model, federation=fid)
        return signers[by].sign(message)

    def contribution(as_clinic: str, round_no: int, digest: str, signature: str, identity: Optional[str] = None):
        return Ledger(backend, fid, identity or msp[as_clinic]).anchor_contribution(round_no, digest, 100, "none", base_model, signature)

    def refused(call: Callable, codes: set) -> bool:
        try:
            call()
        except ContractError as e:
            return e.code in codes
        except LedgerUnavailable:
            return False
        return False

    pairs = [(a, b) for a in DEFAULT_CLINICS for b in DEFAULT_CLINICS if a != b]
    cases = []

    def add(case_id, label, attempts):
        attempts = attempts[:trials] if trials < len(attempts) else attempts
        ok = sum(1 for a in attempts if a())
        cases.append({"id": case_id, "label": label, "layer": "écriture", "trials": len(attempts), "detected": ok,
                      "expected": [], "missed": []})
        say(f"   {label[:78]:<78} {ok}/{len(attempts)}")

    add("write_wrong_key", "Contribution signée avec la clé d'une AUTRE clinique",
        [lambda a=a, b=b: refused(lambda: contribution(a, 3, "e" * 64, sign(a, b, 3, "e" * 64)), {"E_SIGNATURE_INVALID"}) for a, b in pairs])
    add("write_unsigned", "Contribution sans signature",
        [lambda c=c: refused(lambda: contribution(c, 3, "d" * 64, ""), {"E_SIGNATURE_REQUIRED", "E_SIGNATURE_INVALID", "E_BAD_ARGUMENT"})
         for c in DEFAULT_CLINICS])
    add("write_forged_hash", "Empreinte changée après la signature",
        [lambda c=c: refused(lambda: contribution(c, 3, "c" * 64, sign(c, c, 3, "b" * 64)), {"E_SIGNATURE_INVALID"}) for c in DEFAULT_CLINICS])
    add("write_closed_round", "Contribution à un round déjà agrégé (trop tard)",
        [lambda c=c, r=r: refused(lambda: contribution(c, r, "a" * 64, sign(c, c, r, "a" * 64)), {"E_ROUND_CLOSED", "E_ALREADY_ANCHORED"})
         for c in DEFAULT_CLINICS for r in (1, 2)])

    # écrasement : on ancre une contribution VALIDE pour le round ouvert (3), puis on tente d'en ancrer une autre
    first = {c: contribution(c, 3, f"{i}" * 64, sign(c, c, 3, f"{i}" * 64)) for i, c in enumerate(DEFAULT_CLINICS, start=1)}
    add("write_overwrite", "Écrasement d'une contribution déjà ancrée par une autre valeur",
        [lambda c=c, i=i: refused(lambda: contribution(c, 3, f"{i + 3}" * 64, sign(c, c, 3, f"{i + 3}" * 64)), {"E_ALREADY_ANCHORED"})
         for i, c in enumerate(DEFAULT_CLINICS, start=1)])
    replay = [contribution(c, 3, f"{i}" * 64, sign(c, c, 3, f"{i}" * 64)) for i, c in enumerate(DEFAULT_CLINICS, start=1)]
    idempotent = all(r.idempotent and r.block_number is None for r in replay)

    payload = {"round": 3, "recordHash": "f" * 64, "modelHash": "9" * 64, "parentRound": 2, "parentModelHash": base_model,
               "scalerHash": fed.records[2]["scaler_hash"], "strategy": "robust", "accepted": list(DEFAULT_CLINICS), "rejected": [],
               "contributions": [], "metrics": {"accuracy": 0.9, "logLoss": 0.2, "f1Macro": 0.8, "evalSize": 570, "evalSet": "val"}}
    add("write_clinic_anchors_round", "Une clinique tente d'ancrer un round (réservé à l'agrégateur)",
        [lambda c=c: refused(lambda: Ledger(backend, fid, msp[c]).anchor_round(payload), {"E_UNAUTHORIZED"}) for c in DEFAULT_CLINICS])
    add("write_clinic_revokes", "Une clinique tente de révoquer un modèle (réservé à l'agrégateur)",
        [lambda c=c: refused(lambda: Ledger(backend, fid, msp[c]).revoke_model(base_model, "essai"), {"E_UNAUTHORIZED"}) for c in DEFAULT_CLINICS])
    add("write_auditor_writes", "L'auditeur (lecture seule) tente d'écrire",
        [lambda: refused(lambda: Ledger(backend, fid, "AuditorMSP").revoke_model(base_model, "essai"), {"E_UNAUTHORIZED"}),
         lambda: refused(lambda: contribution("clinic_1", 3, "8" * 64, sign("clinic_1", "clinic_1", 3, "8" * 64), identity="AuditorMSP"),
                         {"E_UNAUTHORIZED"})])
    add("write_unknown_identity", "Identité inconnue du consortium",
        [lambda: refused(lambda: contribution("clinic_1", 3, "7" * 64, sign("clinic_1", "clinic_1", 3, "7" * 64), identity="Clinic9MSP"),
                         {"E_UNAUTHORIZED", "E_KEY_MISSING"})])
    if height_of:
        cases.append({"id": "write_unchanged", "label": "Aucune tentative refusée n'a laissé de trace (hauteur du registre inchangée)",
                      "layer": "écriture", "trials": 1, "detected": int(height_of() == height_before + len(first)),
                      "expected": [], "missed": [], "idempotentReplay": idempotent})
    cases.append({"id": "write_idempotent", "label": "Rejeu à l'identique d'une écriture valide : accepté sans nouveau bloc",
                  "layer": "écriture", "trials": len(replay), "detected": sum(1 for r in replay if r.idempotent and r.block_number is None),
                  "expected": [], "missed": []})
    return cases


# ---------------------------------------------------------------------------------------------- 5. porte de certification
def measure_gate(base: Path, rounds: int, repeats: int) -> dict:
    ws, fed = make_run(base / "gate", "gate", "C")
    fed.run(rounds)
    fed.flush_all()
    # une AUTRE fédération (deux cliniques seulement : autres agrégats, autre scaler, donc autres modèles).
    # Attention : avec les MÊMES données et la MÊME procédure, deux fédérations produisent exactement les mêmes modèles
    # (déterminisme) : ces modèles-là seraient légitimement certifiés ici aussi.
    other_ws, other = make_run(base / "gate_other", "gate-other", "C", clinics=["clinic_1", "clinic_2"])
    other.run(2)
    other.flush_all()
    scaler_hash = load_model(ws.model_path(0))[1]
    certified = [fed.records[r]["model_hash"] for r in range(rounds + 1)]
    gates = {c: fed.anchoring(c).gate() for c in DEFAULT_CLINICS}

    certified_trials = false_refusals = 0
    for _ in range(repeats):
        for c in DEFAULT_CLINICS:
            for h in certified:
                certified_trials += 1
                false_refusals += not gates[c].check(h).allowed

    rogue = []
    for seed in range(20 * repeats):
        rng = np.random.default_rng(seed)
        rogue.append(model_fingerprint({"W": rng.normal(0, 1, (3, 6)), "b": rng.normal(0, 1, 3)}, scaler_hash))
    perturbed = []
    for r in range(rounds + 1):
        params = load_model(ws.model_path(r))[0]
        params["W"][0, 0] += 1e-9
        perturbed.append(model_fingerprint(params, scaler_hash))
    foreign = [other.records[r]["model_hash"] for r in range(3)]
    uncertified = rogue + perturbed + foreign
    uncertified_trials = false_accepts = 0
    for h in uncertified:
        for c in DEFAULT_CLINICS:
            uncertified_trials += 1
            false_accepts += gates[c].check(h).allowed

    # révocation : le dernier modèle est retiré par l'agrégateur -> refusé par toutes les cliniques
    last = certified[-1]
    fed.anchoring("aggregator").revoke_model(last, "mesure : revocation d'essai")   # texte libre du contrat : ASCII seulement
    fed.flush_all()
    revoked_trials = revoked_refused = 0
    for c in DEFAULT_CLINICS:
        g = gates[c].check(last)
        revoked_trials += 1
        revoked_refused += (not g.allowed) and g.status == "revoked"
    still_ok = all(gates[c].check(h).allowed for c in DEFAULT_CLINICS for h in certified[:-1])

    # panne : le registre ne répond plus -> « porte fermée »
    outage_trials = outage_refusals = 0
    ENV.set_down(fed, True)
    try:
        for c in DEFAULT_CLINICS:
            for h in certified[:-1]:
                g = gates[c].check(h)
                outage_trials += 1
                outage_refusals += (not g.allowed) and g.status == "unreachable"
    finally:
        ENV.set_down(fed, False)
    recovered = all(gates[c].check(h).allowed for c in DEFAULT_CLINICS for h in certified[:-1])

    # de bout en bout : le diagnostic complet (explication, ancrage) avec un modèle certifié, puis un modèle hors fédération
    end_ok = end_rogue_refused = 0
    rogue_path = base / "gate_rogue.json"
    save_model({"W": np.random.default_rng(99).normal(0, 1, (3, 6)), "b": np.random.default_rng(98).normal(0, 1, 3)}, scaler_hash, rogue_path)
    # le dernier modèle est révoqué : le diagnostic « normal » utilise le dernier modèle NON révoqué
    good_path = ws.model_path(rounds - 1)
    for i, c in enumerate(DEFAULT_CLINICS * 2):
        a = diagnose.run(ws, c, 5 + i, good_path, anchoring=fed.anchoring(c))
        end_ok += not a["refused"]
        b = diagnose.run(ws, c, 5 + i, rogue_path, anchoring=fed.anchoring(c))
        end_rogue_refused += bool(b["refused"])
    return {"certifiedTrials": certified_trials, "falseRefusals": int(false_refusals),
            "uncertifiedTrials": uncertified_trials, "falseAccepts": int(false_accepts),
            "uncertifiedKinds": {"modèles aléatoires": len(rogue), "certifié + 1e-9 sur un poids": len(perturbed),
                                 "certifiés par une AUTRE fédération": len(foreign)},
            "revokedTrials": revoked_trials, "revokedRefused": int(revoked_refused), "otherModelsStillCertified": bool(still_ok),
            "outageTrials": outage_trials, "outageRefusals": int(outage_refusals), "recoveredAfterOutage": bool(recovered),
            "endToEnd": {"certifiedAllowed": int(end_ok), "certifiedTrials": len(DEFAULT_CLINICS) * 2,
                         "rogueRefused": int(end_rogue_refused), "rogueTrials": len(DEFAULT_CLINICS) * 2}}


# ---------------------------------------------------------------------------------------------- 6. croissance du registre
def measure_ledger_growth(base: Path, rounds: int) -> dict:
    ws, fed = make_run(base / "growth", "growth", "C")
    rows = []
    fed.start()
    fed.flush_all()
    rows.append({"round": 0, "blocks": fed.backend.height(), "bytes": fed.backend.size_bytes()})
    for r in range(1, rounds + 1):
        fed.run_round(r)
        fed.flush_all()
        rows.append({"round": r, "blocks": fed.backend.height(), "bytes": fed.backend.size_bytes()})
    per_round = (rows[-1]["bytes"] - rows[1]["bytes"]) / max(1, rounds - 1)
    blocks_per_round = (rows[-1]["blocks"] - rows[1]["blocks"]) / max(1, rounds - 1)
    return {"rows": rows, "bytesPerRound": per_round, "blocksPerRound": blocks_per_round}


# ---------------------------------------------------------------------------------------------- 7. utilité du modèle
def _skew_training_data(ws, label_skew: float = 0.8, seed: int = 7) -> dict:
    """Mêmes patients, répartition DÉSÉQUILIBRÉE (non-IID) : chaque clinique reçoit `label_skew` d'une classe et le reste
    se partage entre les autres. C'est le cas réaliste de cliniques aux spécialités différentes."""
    rows, header = [], None
    for c in DEFAULT_CLINICS:
        with open(ws.train_csv(c), newline="", encoding="utf-8") as f:
            reader = csv.reader(f)
            header = next(reader)
            rows.extend(reader)
    label_col = header.index("label")
    rest = (1.0 - label_skew) / 2
    share = [[label_skew if j == k else rest for k in range(3)] for j in range(3)]      # share[clinique][classe]
    parts = {c: [] for c in DEFAULT_CLINICS}
    rng = np.random.default_rng(seed)
    for k in range(3):
        items = [r for r in rows if r[label_col] == str(k)]
        items = [items[i] for i in rng.permutation(len(items))]
        cuts = [0, *np.cumsum([int(round(len(items) * share[j][k])) for j in range(3)])]
        cuts[-1] = len(items)
        for j, c in enumerate(DEFAULT_CLINICS):
            parts[c].extend(items[cuts[j]:cuts[j + 1]])
    counts = {}
    for c in DEFAULT_CLINICS:
        with open(ws.train_csv(c), "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(header)
            w.writerows(parts[c])
        counts[c] = [sum(1 for r in parts[c] if r[label_col] == str(k)) for k in range(3)]
    return counts


def measure_utility(base: Path, rounds: int) -> dict:
    rows = []

    def row(group: str, label: str, params: dict, kind: str, X, y, note: str = "") -> None:
        m = evaluate(params, X, y)
        rows.append({"group": group, "label": label, "kind": kind, "accuracy": m["accuracy"], "f1Macro": m["f1_macro"],
                     "logLoss": m["log_loss"], "note": note})

    budget = rounds * LOCAL_EPOCHS

    def compare(group: str, ws, fed):
        X_test, y_test, _ = load_dataset(ws.test_csv, ws.scaler_path)
        clinic_data = {c: load_dataset(ws.train_csv(c), ws.scaler_path)[:2] for c in DEFAULT_CLINICS}
        row(group, f"Fédéré (robust, {rounds} rounds)", load_model(ws.model_path(rounds))[0], "federated", X_test, y_test,
            "aucune donnée ne quitte les cliniques")
        for c in DEFAULT_CLINICS:
            X, y = clinic_data[c]
            row(group, f"Local seul : {c} ({len(y)} patients)", train_local(init_params(), X, y, epochs=budget), "local", X_test, y_test,
                f"{budget} époques sur ses seules données")
        X_all = np.concatenate([clinic_data[c][0] for c in DEFAULT_CLINICS])
        y_all = np.concatenate([clinic_data[c][1] for c in DEFAULT_CLINICS])
        row(group, "Centralisé, même budget (non confidentiel)", train_local(init_params(), X_all, y_all, epochs=budget), "centralized",
            X_test, y_test, f"{budget} époques sur toutes les données réunies")
        row(group, "Centralisé, convergé (non confidentiel)", train_local(init_params(), X_all, y_all, epochs=2000), "centralized",
            X_test, y_test, "2000 époques : référence haute")
        return X_test, y_test

    # 1. répartition équilibrée (celle des données fournies)
    ws, fed = make_run(base / "util_fed", "util-fed", "A")
    fed.run(rounds)
    X_test, y_test = compare("iid", ws, fed)

    # 2. attaque : une clinique inverse ses poids (×10) à partir du round 3
    attack, attack_from = {"clinic_3": 10.0}, min(3, rounds)
    rejected_rounds = {}
    trajectory = {"attackFrom": attack_from, "metric": "précision sur le jeu de validation de l'agrégateur"}
    for strategy in ("fedavg", "robust"):
        a_ws, a_fed = make_run(base / f"util_attack_{strategy}", f"util-att-{strategy}", "C", strategy=strategy)
        a_fed.run(rounds, attackers=attack, attack_from=attack_from)
        a_fed.flush_all()
        rej = {r: [x["clinic_id"] for x in rec["rejected"]] for r, rec in a_fed.records.items() if rec["rejected"]}
        rejected_rounds[strategy] = {str(k): v for k, v in rej.items()}
        trajectory[strategy] = [round(float(a_fed.records[r]["metrics"]["accuracy"]), 4) for r in range(rounds + 1)]
        row("attack", f"Sous attaque (clinic_3 inverse ses poids ×10 dès le round {attack_from}) : {strategy}",
            load_model(a_ws.model_path(rounds))[0], "attack-" + strategy, X_test, y_test,
            "clinique écartée, rejet ancré" if rej else "aucune protection : la moyenne suit la valeur extrême")

    # 3. répartition NON équilibrée : chaque clinique voit surtout une classe
    n_ws, n_fed = make_run(base / "util_noniid", "util-noniid", "A")
    counts = _skew_training_data(n_ws)
    n_fed.run(rounds)
    compare("noniid", n_ws, n_fed)
    f_ws, f_fed = make_run(base / "util_noniid_fedavg", "util-noniid-fa", "A", strategy="fedavg")
    for c in DEFAULT_CLINICS:
        shutil.copyfile(n_ws.train_csv(c), f_ws.train_csv(c))
    f_fed.run(rounds)
    Xf, yf, _ = load_dataset(f_ws.test_csv, f_ws.scaler_path)
    row("noniid", f"Fédéré (fedavg, {rounds} rounds)", load_model(f_ws.model_path(rounds))[0], "federated", Xf, yf,
        "sans filtrage robuste")
    non_iid_rejected = {str(r): [x["clinic_id"] for x in rec["rejected"]] for r, rec in n_fed.records.items() if rec["rejected"]}
    return {"rows": rows, "testSize": int(len(y_test)), "rounds": rounds, "rejected": rejected_rounds,
            "attackTrajectory": trajectory, "nonIidClassCounts": counts, "nonIidRobustRejected": non_iid_rejected}


# ---------------------------------------------------------------------------------------------- 8. signatures
def measure_signatures(base: Path, n: int = 300) -> dict:
    signer = signing.ClinicSigner("clinic_1", base / "sig" / "key.pem")
    message = b"x" * 400
    sign_us, verify_us = [], []
    signature = signer.sign(message)
    for _ in range(n):
        t0 = time.perf_counter()
        signer.sign(message)
        sign_us.append((time.perf_counter() - t0) * 1e6)
        t1 = time.perf_counter()
        ok = signing.verify(signer.public_key_hex, message, signature)
        verify_us.append((time.perf_counter() - t1) * 1e6)
        assert ok
    return {"n": n, "signMicroseconds": round(med(sign_us), 1), "verifyMicroseconds": round(med(verify_us), 1)}


# ---------------------------------------------------------------------------------------------- 9. Fabric (option)
def measure_fabric(base: Path, rounds: int) -> dict:
    gateway = os.environ.get("FEDTRACE_GATEWAY", "http://127.0.0.1:8088")
    env = FabricEnv(gateway, Workspace.default().data_dir, ROOT / "fabric" / "native" / "fabric_native.sh", os.environ.get("FABRIC_HOME"))
    if not env._backend.health():
        return {"available": False, "reason": f"passerelle injoignable ({gateway})"}
    out = {"available": True, "gateway": gateway, "rounds": rounds}
    ws, fed = make_run(base / "fab_blocking", "mb", "C", env=env, timed=True)
    t0 = time.perf_counter()
    fed.run(rounds)
    fed.flush_all()
    blocking_s = time.perf_counter() - t0
    lat = fed.backend.latencies
    steps = fed.timings[1:]
    out["blocking"] = {"totalSeconds": round(blocking_s, 1), "roundSeconds": round(med(t.total_ms for t in steps) / 1000, 2),
                       "txPerRound": round(statistics.mean(t.txs for t in steps), 1), "txMedianMs": round(med(lat), 0),
                       "txP95Ms": round(percentile(lat, 0.95), 0), "transactions": len(lat)}
    ws2, fed2 = make_run(base / "fab_deferred", "md", "C", env=env, timed=True, sync=False)
    t1 = time.perf_counter()
    fed2.run(rounds)
    learn_s = time.perf_counter() - t1
    pending = fed2.pending_count()
    t2 = time.perf_counter()
    report = fed2.flush_all(max_passes=4 * rounds + 6)
    flush_s = time.perf_counter() - t2
    steps2 = fed2.timings[1:]
    out["deferred"] = {"learningSeconds": round(learn_s, 1), "roundSeconds": round(med(t.total_ms for t in steps2) / 1000, 2),
                       "queuedAtEnd": pending, "flushSeconds": round(flush_s, 1), "flushedPending": report["pending"],
                       "flushedRejected": report["rejected"]}
    led = auditor(fed2)
    summary = led.summary()
    out["deferred"]["ledgerSummary"] = {"rounds": summary["rounds"], "contributions": summary["contributions"]}
    out["note"] = ("Mode bloquant : chaque transaction attend sa validation par la majorité (≈ 2 s : BatchTimeout de l'orderer). "
                   "Mode différé : l'apprentissage ne dépend plus du registre ; les ancrages sont rejoués ensuite depuis la file, sans perte.")
    return out


# ---------------------------------------------------------------------------------------------- rapport
def to_rows(m: dict) -> list:
    rows = []

    def add(section, label, metric, value, unit=""):
        rows.append((section, label, metric, value, unit))

    for r in m.get("overhead", []):
        add("surcoût par round", r["label"], "durée médiane", r["roundMs"], "ms")
        add("surcoût par round", r["label"], "dont registre", r["anchoringMs"], "ms")
        add("surcoût par round", r["label"], "transactions", r["txsPerRound"], "tx/round")
        add("surcoût par round", r["label"], "octets envoyés", r["wireBytesPerRound"], "octets/round")
        if r["overheadPct"] is not None:
            add("surcoût par round", r["label"], "surcoût vs A", r["overheadPct"], "%")
    for r in m.get("bytesVsModelSize", []):
        add("octets selon la taille du modèle", f"{r['nParams']} paramètres", "poids du modèle", r["modelBytes"], "octets")
        add("octets selon la taille du modèle", f"{r['nParams']} paramètres", "octets ancrés par round", r["anchoredBytesPerRound"], "octets")
        add("octets selon la taille du modèle", f"{r['nParams']} paramètres", "calcul de l'empreinte", r["fingerprintMs"], "ms")
    for r in m.get("provenanceVsDepth", []):
        add("provenance selon la profondeur", f"{r['depth']} rounds", "audit à froid", r["ms"], "ms")
        add("provenance selon la profondeur", f"{r['depth']} rounds", "contrôles", r["checks"], "")
    f = m.get("falsification")
    if f:
        for c in f["cases"]:
            add("falsifications", c["label"], "détectées / essais", f"{c['detected']}/{c['trials']}", "")
        add("falsifications", "TOTAL", "taux de détection", round(f["rate"] * 100, 2), "%")
        add("falsifications", "TOTAL", "fausses alertes", f"{f['falseAlarms']}/{f['controls']}", "")
    g = m.get("gate")
    if g:
        add("porte", "modèles certifiés", "faux refus", f"{g['falseRefusals']}/{g['certifiedTrials']}", "")
        add("porte", "modèles non certifiés", "faux accords", f"{g['falseAccepts']}/{g['uncertifiedTrials']}", "")
        add("porte", "modèle révoqué", "refus", f"{g['revokedRefused']}/{g['revokedTrials']}", "")
        add("porte", "registre arrêté", "refus (porte fermée)", f"{g['outageRefusals']}/{g['outageTrials']}", "")
    for r in m.get("ledgerGrowth", []):
        add("croissance du registre", f"round {r['round']}", "blocs", r["blocks"], "")
        add("croissance du registre", f"round {r['round']}", "taille", r["bytes"], "octets")
    for r in (m.get("utility") or {}).get("rows", []):
        add("utilité", r["label"], "précision (test)", r["accuracy"], "")
        add("utilité", r["label"], "F1 macro", r["f1Macro"], "")
        add("utilité", r["label"], "log-loss", r["logLoss"], "")
    s = m.get("signatures")
    if s:
        add("signatures Ed25519", "signer", "durée médiane", s["signMicroseconds"], "µs")
        add("signatures Ed25519", "vérifier", "durée médiane", s["verifyMicroseconds"], "µs")
    fab = m.get("fabric")
    if fab and fab.get("available"):
        for mode, d in (("bloquant", fab["blocking"]), ("différé", fab["deferred"])):
            for k, v in d.items():
                if isinstance(v, (int, float)):
                    add("Fabric", mode, k, v, "")
    return rows


def fmt_bytes(n: float) -> str:
    n = float(n)
    for unit in ("octets", "Ko", "Mo", "Go"):
        if n < 1024 or unit == "Go":
            return f"{n:.0f} {unit}" if unit == "octets" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} Go"


def to_markdown(m: dict) -> str:
    L = [f"# Mesures FedTrace (sujet §10)", "",
         f"Générées le {m['generatedAt']} sur {m['machine']} ; registre {m['ledger']} ; {m['params']['rounds']} rounds, "
         f"{m['params']['repeats']} répétitions, {m['params']['trials']} essais par falsification.", "",
         "> Données : jeu de données SYNTHÉTIQUE réaliste (aucun patient réel). Voir `data/DATA.md`.", ""]
    if m.get("overhead"):
        L += ["## 1. Surcoût de l'ancrage par round", "", "| configuration | durée médiane | dont registre | tx / round | octets / round | surcoût vs A |",
              "|---|---:|---:|---:|---:|---:|"]
        for r in m["overhead"]:
            pct = "—" if r["overheadPct"] is None else f"{r['overheadPct']:+.1f} %"
            L.append(f"| {r['label']} | {r['roundMs']:.1f} ms | {r['anchoringMs']:.1f} ms | {r['txsPerRound']:.1f} | {r['wireBytesPerRound']:.0f} | {pct} |")
        L += ["", m["overheadNote"], ""]
    if m.get("bytesVsModelSize"):
        L += ["## 2. Octets envoyés au registre selon la taille du modèle", "", "| paramètres | poids (float32) | octets ancrés / round | calcul de l'empreinte |",
              "|---:|---:|---:|---:|"]
        for r in m["bytesVsModelSize"]:
            L.append(f"| {r['nParams']:,} | {fmt_bytes(r['modelBytes'])} | {r['anchoredBytesPerRound']:.0f} octets | {r['fingerprintMs']:.1f} ms |".replace(",", " "))
        L += ["", "Le volume ancré ne dépend pas de la taille du modèle : on ancre des empreintes de 32 octets, jamais les poids. "
              "Seul le calcul de l'empreinte, local à la clinique, croît avec le modèle.", ""]
    if m.get("provenanceVsDepth"):
        L += ["## 3. Reconstruction de la provenance selon la profondeur", "", "| rounds remontés | audit à froid | audit à chaud | contrôles | verdict |",
              "|---:|---:|---:|---:|---|"]
        for r in m["provenanceVsDepth"]:
            L.append(f"| {r['depth']} | {r['ms']:.1f} ms | {r['msWarm']:.1f} ms | {r['checks']} | {r['verdict']} |")
        L += ["", "« À froid » : nouveau processus d'audit, qui relit et revérifie toute la chaîne. Aucun réentraînement : on relit et on recalcule des empreintes.", ""]
    f = m.get("falsification")
    if f:
        L += ["## 4. Détection des falsifications", "", "| couche | falsification | détectées / essais |", "|---|---|---:|"]
        for c in f["cases"]:
            L.append(f"| {c['layer']} | {c['label']} | {c['detected']}/{c['trials']} |")
        L += ["", f"**Taux de détection : {f['rate'] * 100:.1f} % ({f['detected']}/{f['trials']})** ; fausses alertes : {f['falseAlarms']} sur "
              f"{f['controls']} audits de contrôle (système intact ou restauré).", ""]
    g = m.get("gate")
    if g:
        L += ["## 5. Porte de certification", "", "| mesure | résultat |", "|---|---:|",
              f"| modèles certifiés refusés à tort (faux refus) | {g['falseRefusals']} / {g['certifiedTrials']} |",
              f"| modèles non certifiés autorisés (faux accords) | {g['falseAccepts']} / {g['uncertifiedTrials']} |",
              f"| modèle révoqué refusé | {g['revokedRefused']} / {g['revokedTrials']} |",
              f"| refus pendant une panne du registre (porte fermée, par conception) | {g['outageRefusals']} / {g['outageTrials']} |",
              f"| reprise normale après la panne | {'oui' if g['recoveredAfterOutage'] else 'NON'} |",
              f"| diagnostic complet : certifié autorisé / hors fédération refusé | {g['endToEnd']['certifiedAllowed']}/{g['endToEnd']['certifiedTrials']} "
              f"et {g['endToEnd']['rogueRefused']}/{g['endToEnd']['rogueTrials']} |", "",
              "Un refus pendant une panne est le coût assumé du mode « fermé » : disponibilité contre preuve de provenance.", ""]
    if m.get("ledgerGrowth"):
        L += ["## 6. Croissance du registre", "", "| round | blocs | taille |", "|---:|---:|---:|"]
        for r in m["ledgerGrowth"]:
            L.append(f"| {r['round']} | {r['blocks']} | {fmt_bytes(r['bytes'])} |")
        L += ["", f"Croissance linéaire : ≈ {fmt_bytes(m['ledgerGrowthPerRound'])} par round ({m['ledgerBlocksPerRound']:.0f} blocs : 3 contributions signées + 1 round).", ""]
    u = m.get("utility")
    if u:
        titles = {"iid": "Répartition équilibrée des patients (données fournies)", "attack": "Une clinique malveillante",
                  "noniid": "Répartition déséquilibrée : chaque clinique voit surtout une classe (80 % / 10 % / 10 %)"}
        L += [f"## 7. Utilité du modèle (jeu de test, {u['testSize']} patients)", ""]
        for group in ("iid", "attack", "noniid"):
            items = [r for r in u["rows"] if r.get("group") == group]
            if not items:
                continue
            L += [f"**{titles[group]}**", "", "| modèle | précision | F1 macro | log-loss |", "|---|---:|---:|---:|"]
            for r in items:
                L.append(f"| {r['label']} | {r['accuracy']:.3f} | {r['f1Macro']:.3f} | {r['logLoss']:.3f} |")
            L.append("")
            traj = u.get("attackTrajectory")
            if group == "attack" and traj and traj.get("fedavg") and traj.get("robust"):
                L += [f"Round par round ({traj['metric']}), l'attaque commençant au round {traj['attackFrom']} :", "",
                      "| round | " + " | ".join(str(i) for i in range(len(traj["fedavg"]))) + " |",
                      "|---|" + "---:|" * len(traj["fedavg"]),
                      "| `fedavg` | " + " | ".join(f"{v:.3f}" for v in traj["fedavg"]) + " |",
                      "| `robust` | " + " | ".join(f"{v:.3f}" for v in traj["robust"]) + " |", ""]
        iid_local = [r["accuracy"] for r in u["rows"] if r.get("group") == "iid" and r["kind"] == "local"]
        iid_fed = next((r["accuracy"] for r in u["rows"] if r.get("group") == "iid" and r["kind"] == "federated"), None)
        ni_local = [r["f1Macro"] for r in u["rows"] if r.get("group") == "noniid" and r["kind"] == "local"]
        ni_fed = next((r["f1Macro"] for r in u["rows"] if r.get("group") == "noniid" and r["kind"] == "federated"), None)
        if iid_local and iid_fed is not None and ni_local and ni_fed is not None:
            L += [f"Lecture : avec des patients répartis de façon équilibrée, un modèle local suffit presque (précision {min(iid_local):.3f} à "
                  f"{max(iid_local):.3f} contre {iid_fed:.3f} pour le fédéré) : la fédération apporte surtout la confidentialité, à précision "
                  f"équivalente au centralisé. Quand chaque clinique voit surtout une classe, le F1 macro des modèles locaux tombe à "
                  f"{min(ni_local):.2f}–{max(ni_local):.2f} contre {ni_fed:.2f} pour le fédéré. Sous attaque, `fedavg` s'effondre ; `robust` écarte "
                  f"la clinique malveillante et le rejet est ancré.", ""]
        if u.get("nonIidRobustRejected"):
            L += [f"Limite observée : sur la répartition déséquilibrée, le filtrage robuste a écarté des cliniques honnêtes aux rounds "
                  f"{', '.join(sorted(u['nonIidRobustRejected'], key=int))} : son seuil suppose des cliniques comparables.", ""]
    s = m.get("signatures")
    if s:
        L += ["## 8. Signatures Ed25519", "", f"Signer : {s['signMicroseconds']:.0f} µs ; vérifier : {s['verifyMicroseconds']:.0f} µs (médiane de {s['n']}).", ""]
    fab = m.get("fabric")
    if fab:
        L += ["## 9. Réseau Fabric réel", ""]
        if not fab.get("available"):
            L += [f"Non mesuré : {fab.get('reason')}.", ""]
        else:
            b, d = fab["blocking"], fab["deferred"]
            L += ["| mode | durée d'un round | autre |", "|---|---:|---|",
                  f"| bloquant (chaque transaction attend sa validation) | {b['roundSeconds']} s | {b['txMedianMs']:.0f} ms par transaction (médiane), "
                  f"p95 {b['txP95Ms']:.0f} ms, {b['transactions']} transactions |",
                  f"| différé (file d'attente) | {d['roundSeconds']} s | {d['queuedAtEnd']} ancrages en file à la fin de l'apprentissage, "
                  f"rejoués en {d['flushSeconds']} s, {d['flushedPending']} restant |", "", fab["note"], ""]
    return "\n".join(L)


# ---------------------------------------------------------------------------------------------- orchestration
def run(args) -> dict:
    only = set(args.only.split(",")) if args.only else set(SECTIONS) - {"fabric"}
    if args.fabric or ENV.kind == "fabric":
        only.add("fabric")
    if ENV.kind == "fabric":
        only.discard("ledgerGrowth")             # taille d'un fichier de registre : sans objet sur Fabric
    unknown = only - set(SECTIONS)
    if unknown:
        raise SystemExit(f"Section(s) inconnue(s) : {', '.join(sorted(unknown))} (choix : {', '.join(SECTIONS)})")
    quick = args.quick
    rounds = args.rounds or (3 if quick else 6)
    repeats = args.repeats or (2 if quick else 5)
    trials = args.trials or (4 if quick else 20)
    depth = args.depth or (4 if quick else 12)
    base = Path(tempfile.mkdtemp(prefix="fedtrace_measures_"))
    started = time.perf_counter()
    m: dict = {"generatedAt": datetime.now().strftime("%Y-%m-%d %H:%M"),
               "machine": f"{platform.system()} {platform.machine()}, Python {platform.python_version()}, {os.cpu_count()} CPU, numpy {np.__version__}",
               "ledger": ("Fabric 2.5 (4 organisations, Raft) : toutes les mesures" if ENV.kind == "fabric" else
                          ("local (un seul nœud, fsync à chaque bloc)" if "fabric" not in only else "local ; Fabric 2.5 (4 organisations, Raft)")),
               "params": {"rounds": rounds, "repeats": repeats, "trials": trials, "depth": depth, "quick": bool(quick)}}
    try:
        if "overhead" in only:
            say("\n[1] Surcoût de l'ancrage par round (A / B / C)")
            o = measure_overhead(base, rounds, repeats)
            m["overhead"], m["overheadNote"], m["txLatency"], wire = o["rows"], o["note"], o["txLatency"], o["wirePerRound"]
            for r in o["rows"]:
                say(f"   {r['label'][:62]:<62} {r['roundMs']:8.1f} ms/round  {r['txsPerRound']:4.1f} tx  "
                    f"{'' if r['overheadPct'] is None else format(r['overheadPct'], '+.1f') + ' %'}")
        else:
            wire = 0.0
        if "bytesVsModel" in only:
            say("\n[2] Octets ancrés selon la taille du modèle")
            b = measure_bytes_vs_model(base, wire)
            m["bytesVsModelSize"], m["anchoredBytesConstant"] = b["rows"], b["constant"]
            for r in b["rows"]:
                say(f"   {r['nParams']:>12,} paramètres  poids {fmt_bytes(r['modelBytes']):>10}  ancré {r['anchoredBytesPerRound']:.0f} octets  "
                    f"empreinte {r['fingerprintMs']:.1f} ms".replace(",", " "))
        if "provenance" in only:
            say("\n[3] Reconstruction de la provenance selon la profondeur")
            m["provenanceVsDepth"] = measure_provenance(base, depth, repeats)
            for r in m["provenanceVsDepth"]:
                say(f"   {r['depth']:>3} rounds : {r['ms']:7.1f} ms à froid, {r['msWarm']:6.1f} ms à chaud, {r['checks']} contrôles ({r['verdict']})")
        if "falsification" in only:
            say("\n[4] Falsifications (chacune appliquée puis auditée)")
            m["falsification"] = measure_falsification(base, rounds if rounds >= 3 else 3, trials)
            f = m["falsification"]
            say(f"   => taux de détection {f['rate'] * 100:.1f} % ({f['detected']}/{f['trials']}), fausses alertes {f['falseAlarms']}/{f['controls']}")
        if "gate" in only:
            say("\n[5] Porte de certification")
            m["gate"] = measure_gate(base, rounds, repeats)
            g = m["gate"]
            say(f"   faux refus {g['falseRefusals']}/{g['certifiedTrials']} ; faux accords {g['falseAccepts']}/{g['uncertifiedTrials']} ; "
                f"révoqué refusé {g['revokedRefused']}/{g['revokedTrials']} ; panne : refus {g['outageRefusals']}/{g['outageTrials']}")
        if "ledgerGrowth" in only:
            say("\n[6] Croissance du registre")
            gr = measure_ledger_growth(base, max(rounds, 4))
            m["ledgerGrowth"], m["ledgerGrowthPerRound"], m["ledgerBlocksPerRound"] = gr["rows"], gr["bytesPerRound"], gr["blocksPerRound"]
            say(f"   {gr['bytesPerRound']:.0f} octets et {gr['blocksPerRound']:.0f} blocs par round (linéaire)")
        if "utility" in only:
            say("\n[7] Utilité du modèle (jeu de test)")
            m["utility"] = measure_utility(base, max(rounds, 5))
            for r in m["utility"]["rows"]:
                say(f"   {r['label'][:78]:<78} précision {r['accuracy']:.3f}")
        if "signatures" in only:
            say("\n[8] Signatures Ed25519")
            m["signatures"] = measure_signatures(base)
            say(f"   signer {m['signatures']['signMicroseconds']:.0f} µs, vérifier {m['signatures']['verifyMicroseconds']:.0f} µs")
        if "fabric" in only:
            say("\n[9] Réseau Fabric réel")
            m["fabric"] = measure_fabric(base, 3 if quick else 4)
            if m["fabric"].get("available"):
                say(f"   bloquant : {m['fabric']['blocking']['roundSeconds']} s/round ; différé : {m['fabric']['deferred']['roundSeconds']} s/round "
                    f"puis rejeu en {m['fabric']['deferred']['flushSeconds']} s")
            else:
                say(f"   non mesuré : {m['fabric']['reason']}")
    finally:
        shutil.rmtree(base, ignore_errors=True)
    m["seconds"] = round(time.perf_counter() - started, 1)
    return m


META_KEYS = ("generatedAt", "machine", "ledger", "params", "seconds")


def merge_partial(previous: dict, partial: dict) -> dict:
    """Une mesure partielle (--only) remplace les sections qu'elle a mesurées et garde toutes les autres.

    Les méta-données (date, machine, paramètres) restent celles de la mesure complète : elles décrivent les autres sections.
    """
    merged = dict(previous)
    for key, value in partial.items():
        if key not in META_KEYS:
            merged[key] = value
    for key in META_KEYS:
        merged.setdefault(key, partial.get(key))
    return merged


def write_reports(out: Path, measures: dict, with_json: bool = True) -> None:
    out.mkdir(parents=True, exist_ok=True)
    if with_json:
        (out / "measures.json").write_text(json.dumps(measures, indent=2, ensure_ascii=False), encoding="utf-8")
    with open(out / "measures.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["section", "élément", "mesure", "valeur", "unité"])
        w.writerows(to_rows(measures))
    (out / "measures.md").write_text(to_markdown(measures), encoding="utf-8")


def main() -> int:
    setup_console()
    parser = argparse.ArgumentParser(description="Mesures FedTrace (sujet §10)")
    parser.add_argument("--quick", action="store_true", help="version rapide (moins de répétitions et d'essais)")
    parser.add_argument("--ledger", choices=["local", "fabric"], default="local",
                        help="registre utilisé par TOUTES les mesures (défaut local ; fabric : réseau réel, passerelle démarrée, résultats dans results/fabric/)")
    parser.add_argument("--fabric", action="store_true", help="ajoute les mesures sur le réseau Fabric (passerelle démarrée)")
    parser.add_argument("--only", help=f"sections à mesurer, séparées par des virgules ({', '.join(SECTIONS)})")
    parser.add_argument("--rounds", type=int, help="rounds de fédération (défaut 6, 3 en rapide)")
    parser.add_argument("--repeats", type=int, help="répétitions (défaut 5, 2 en rapide)")
    parser.add_argument("--trials", type=int, help="essais par falsification (défaut 20, 4 en rapide)")
    parser.add_argument("--depth", type=int, help="profondeur maximale de provenance (défaut 12, 4 en rapide)")
    parser.add_argument("--out", default=str(RESULTS_DIR), help="dossier de sortie (défaut : results/)")
    parser.add_argument("--no-write", action="store_true", help="n'écrit aucun fichier (essai)")
    parser.add_argument("--render", action="store_true", help="régénère measures.csv et measures.md depuis measures.json (sans rien mesurer)")
    args = parser.parse_args()
    global ENV
    out = Path(args.out)
    if args.ledger == "fabric":
        gateway = os.environ.get("FEDTRACE_GATEWAY", "http://127.0.0.1:8088")
        ENV = FabricEnv(gateway, Workspace.default().data_dir, ROOT / "fabric" / "native" / "fabric_native.sh", os.environ.get("FABRIC_HOME"))
        if not ENV._backend.health():
            say(f"Passerelle Fabric injoignable ({gateway}) : démarrez le réseau (fabric/native/fabric_native.sh) puis relancez.")
            return 2
        if args.out == str(RESULTS_DIR):
            out = RESULTS_DIR / "fabric"
    if args.render:
        measures = json.loads((out / "measures.json").read_text(encoding="utf-8"))
        write_reports(out, measures, with_json=False)
        say(f"Rapports régénérés dans {out}")
        return 0
    measures = run(args)
    if not args.no_write:
        previous_file = out / "measures.json"
        if args.only and previous_file.exists():                 # mesure partielle : on ne perd pas les autres sections
            measures = merge_partial(json.loads(previous_file.read_text(encoding="utf-8")), measures)
        write_reports(out, measures)
        say(f"\nRésultats : {out / 'measures.json'} (+ .csv, .md) en {measures['seconds']} s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
