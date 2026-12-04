"""Côté SERVEUR — agrégation d'un round.

Le serveur reçoit les contributions des cliniques (outbox/<clinique>/round_<n>/update.json), les VÉRIFIE,
les AGRÈGE en un nouveau modèle global, le MESURE sur val, puis écrit :
    outbox/server/models/round_<n>.json   -> le nouveau modèle global (envoyé aux cliniques)
    outbox/server/rounds/round_<n>.json   -> l'enregistrement du round (ce qui est ancré dans le registre)

STRATÉGIE PAR DÉFAUT : robust (utilisée pour tout le projet).
fedavg reste disponible uniquement comme point de comparaison (run_attack.py).

  fedavg : moyenne des 21 poids, pondérée par le nombre de patients.
           Simple, mais une seule clinique malveillante suffit à tout fausser :
           la moyenne se laisse tirer par une valeur extrême.

  robust : on CONTRÔLE avant d'agréger.
           1. chaque clinique propose 21 valeurs ; on calcule son « update »
              = ses 21 poids - les 21 poids du modèle global ;
           2. on calcule la MÉDIANE de chacune des 21 valeurs (valeur 1 des 3 cliniques,
              valeur 2 des 3 cliniques, ...) -> un « update typique » de 21 valeurs ;
           3. pour CHAQUE CLINIQUE, on mesure la distance entre son update (21 valeurs)
              et l'update typique -> une seule distance par clinique ;
           4. une clinique est ÉCARTÉE si sa distance > 3 x (distance médiane des cliniques) ;
           5. moyenne pondérée (fedavg) sur les cliniques RETENUES uniquement.
           -> le rejet est EXPLICITE (qui, pourquoi, quelle distance) : il est ANCRÉ (preuve d'exclusion).
           Limite : ne fonctionne que si la majorité des cliniques est honnête.

Contrôle d'intégrité supplémentaire (configuration C) : si le registre répond, l'empreinte du fichier reçu
doit être celle que la clinique a ANCRÉE. Un fichier substitué entre l'ancrage et l'envoi est écarté.

Ordre des opérations : calcul -> ANCRAGE du round -> publication du modèle. Les cliniques ne reçoivent donc
un modèle que s'il est ancré (ou, si le registre est arrêté, mis en file pour être ancré plus tard).

Usage :
    python -m server.aggregate --round 1                      (robust, par défaut)
    python -m server.aggregate --round 1 --strategy fedavg    (comparaison uniquement)
"""
import argparse
import json

import numpy as np

from anchoring.errors import LedgerUnavailable
from anchoring.facade import Anchoring
from anchoring.factory_args import add_anchoring_args, anchoring_from_args
from common.console import setup_console
from common.fingerprint import fingerprint
from common.model import (
    N_CLASSES,
    load_model,
    log_loss,
    model_fingerprint,
    params_to_vector,
    predict,
    save_model,
    vector_to_params,
)
from common.preprocess import load_dataset
from common.workspace import AGGREGATOR, DEFAULT_CLINICS, Workspace, display_path

UPDATE_SCHEMA = "fedtrace.update.v1"
ROUND_SCHEMA = "fedtrace.round.v1"

ROBUST_THRESHOLD = 3.0   # écartée si distance > 3 x distance médiane
MIN_DISTANCE = 1e-6      # plancher : évite de tout rejeter si les cliniques sont quasi identiques


# ------------------------------------------------------------------ réception / vérification

def load_update(ws: Workspace, clinic_id: str, round_no: int, base_hash: str, scaler_hash: str) -> dict:
    """Charge la contribution d'une clinique et refuse tout ce qui est incohérent."""
    path = ws.update_path(clinic_id, round_no)
    if not path.exists():
        raise FileNotFoundError(f"Contribution absente : {display_path(path)}")
    with open(path, encoding="utf-8") as f:
        update = json.load(f)

    checks = [
        (update.get("schema") == UPDATE_SCHEMA, "schema inattendu"),
        (update.get("round") == round_no, f"round declare {update.get('round')} au lieu de {round_no}"),
        (update.get("clinic_id") == clinic_id, f"se declare {update.get('clinic_id')}"),
        (update.get("base_model_hash") == base_hash, "n'est pas partie du modele global courant"),
        (update.get("scaler_hash") == scaler_hash, "utilise un autre scaler"),
        (isinstance(update.get("n_samples"), int) and update["n_samples"] > 0, "n_samples invalide"),
    ]
    for ok, reason in checks:
        if not ok:
            raise ValueError(f"Contribution de {clinic_id} refusee : {reason}")

    vector = params_to_vector({"W": np.array(update["W"], dtype=np.float64),
                               "b": np.array(update["b"], dtype=np.float64)})
    if not np.all(np.isfinite(vector)):
        raise ValueError(f"Contribution de {clinic_id} refusee : valeurs infinies ou NaN")

    return {
        "clinic_id": clinic_id,
        "update_hash": fingerprint(update),
        "n_samples": update["n_samples"],
        "vector": vector,
    }


def check_against_anchor(anchoring: Anchoring | None, round_no: int, contribution: dict) -> dict | None:
    """Compare le fichier reçu à ce que la clinique a ancré. Retourne l'ancrage SI les empreintes diffèrent
    (fichier substitué), sinon None. Registre injoignable ou contribution pas (encore) ancrée : None."""
    if anchoring is None or not anchoring.anchors_contributions or anchoring.ledger is None:
        return None
    try:
        anchored = anchoring.ledger.get_contribution(round_no, contribution["clinic_id"])
    except LedgerUnavailable:
        return None
    if anchored is not None and anchored["contributionHash"] != contribution["update_hash"]:
        return anchored
    return None


# ------------------------------------------------------------------ stratégies

def fedavg(contributions: list) -> np.ndarray:
    """Moyenne pondérée par le nombre de patients."""
    weights = np.array([c["n_samples"] for c in contributions], dtype=np.float64)
    vectors = np.stack([c["vector"] for c in contributions])
    return (weights[:, None] * vectors).sum(axis=0) / weights.sum()


def robust_filter(contributions: list, global_vector: np.ndarray):
    """Retourne (retenues, écartées, référence) selon la distance à l'update médiane."""
    deltas = np.stack([c["vector"] - global_vector for c in contributions])
    median_delta = np.median(deltas, axis=0)
    distances = np.linalg.norm(deltas - median_delta, axis=1)
    reference = max(float(np.median(distances)), MIN_DISTANCE)

    kept, rejected = [], []
    for c, d in zip(contributions, distances):
        c["distance"] = float(d)
        if d > ROBUST_THRESHOLD * reference:
            rejected.append(c)
        else:
            kept.append(c)
    return kept, rejected, reference


# ------------------------------------------------------------------ métriques

def evaluate(params: dict, X: np.ndarray, y: np.ndarray) -> dict:
    """Métriques sur val : précision, log-loss, F1 macro (moyenne des 3 classes)."""
    pred = predict(params, X)
    f1s = []
    for k in range(N_CLASSES):
        tp = int(((pred == k) & (y == k)).sum())
        fp = int(((pred == k) & (y != k)).sum())
        fn = int(((pred != k) & (y == k)).sum())
        f1s.append(0.0 if tp == 0 else 2 * tp / (2 * tp + fp + fn))
    return {
        "accuracy": round(float((pred == y).mean()), 6),
        "log_loss": round(log_loss(params, X, y), 6),
        "f1_macro": round(float(np.mean(f1s)), 6),
        "eval_set": "val",
        "eval_size": int(len(y)),
    }


# ------------------------------------------------------------------ un round

def run(ws: Workspace, round_no: int, strategy: str = "robust", clinics: list | None = None,
        anchoring: Anchoring | None = None) -> dict:
    clinics = clinics or DEFAULT_CLINICS
    r = round_no
    if r < 1:
        raise SystemExit("Le round doit etre >= 1")

    # modèle global du round précédent
    parent_params, scaler_hash, parent_hash = load_model(ws.model_path(r - 1))
    parent_vector = params_to_vector(parent_params)

    # réception + vérification
    contributions = [load_update(ws, c, r, parent_hash, scaler_hash) for c in clinics]

    # contrôle d'intégrité contre l'ancrage : un fichier substitué est écarté d'office
    substituted = []
    for c in contributions:
        anchored = check_against_anchor(anchoring, r, c)
        if anchored is not None:
            c["received_hash"] = c["update_hash"]
            c["update_hash"] = anchored["contributionHash"]      # le registre ne connaît que l'empreinte ancrée
            c["n_samples"] = anchored["nSamples"]
            substituted.append(c)
    substituted_ids = {c["clinic_id"] for c in substituted}
    candidates = [c for c in contributions if c["clinic_id"] not in substituted_ids]

    # agrégation
    if strategy == "fedavg":
        kept, rejected, reference = candidates, [], None
    else:
        kept, rejected, reference = robust_filter(candidates, parent_vector) if candidates else ([], [], None)
    if not kept:
        raise SystemExit("Toutes les contributions ont ete ecartees : round annule")
    new_params = vector_to_params(fedavg(kept))

    # mesure sur val
    X_val, y_val, _ = load_dataset(ws.val_csv, ws.scaler_path)
    metrics = evaluate(new_params, X_val, y_val)
    model_hash = model_fingerprint(new_params, scaler_hash)

    # enregistrement du round (ce qui est ancré dans le registre)
    rejections = [
        {"clinic_id": c["clinic_id"],
         "reason": f"distance {c['distance']:.4f} > {ROBUST_THRESHOLD} x mediane {reference:.4f}"}
        for c in rejected
    ] + [
        {"clinic_id": c["clinic_id"],
         "reason": "empreinte du fichier recu differente de celle ancree par la clinique (substitution)"}
        for c in substituted
    ]
    record = {
        "schema": ROUND_SCHEMA,
        "round": r,
        "model_hash": model_hash,
        "parent_round": r - 1,
        "parent_model_hash": parent_hash,
        "scaler_hash": scaler_hash,
        "strategy": strategy,
        "accepted": [c["clinic_id"] for c in kept],
        "rejected": sorted(rejections, key=lambda x: x["clinic_id"]),
        "contributions": [
            {"clinic_id": c["clinic_id"], "update_hash": c["update_hash"], "n_samples": c["n_samples"]}
            for c in contributions
        ],
        "metrics": metrics,
    }

    # ANCRAGE du round, puis publication du modèle (les cliniques ne voient le modèle qu'après)
    job = anchoring.anchor_round(record) if anchoring is not None else None
    if job is not None and job.status == "rejected":
        raise SystemExit(f"Ancrage du round {r} REFUSE par le registre ({job.last_error}) : modele non publie.")
    save_model(new_params, scaler_hash, ws.model_path(r))
    ws.rounds_dir.mkdir(parents=True, exist_ok=True)
    with open(ws.round_path(r), "w", encoding="utf-8") as f:
        json.dump(record, f, indent=2, sort_keys=True)

    return {"record": record, "model_hash": model_hash, "parent_hash": parent_hash, "kept": kept, "rejected": rejected,
            "substituted": substituted, "contributions": contributions, "reference": reference, "metrics": metrics,
            "job": job, "path": ws.round_path(r), "record_hash": fingerprint(record)}


def main() -> None:
    setup_console()
    parser = argparse.ArgumentParser(description="Agregation d'un round par le serveur")
    parser.add_argument("--round", type=int, required=True)
    parser.add_argument("--strategy", choices=["fedavg", "robust"], default="robust")
    parser.add_argument("--clinics", nargs="+", default=DEFAULT_CLINICS)
    add_anchoring_args(parser)
    args = parser.parse_args()
    ws = Workspace.default()
    anchoring = anchoring_from_args(args, ws, AGGREGATOR)
    out = run(ws, args.round, args.strategy, args.clinics, anchoring)

    r, metrics = args.round, out["metrics"]
    print(f"Round {r} - strategie {args.strategy}")
    print(f"  modele parent : {out['parent_hash']}")
    print("  contributions :")
    kept_ids = {c["clinic_id"] for c in out["kept"]}
    for c in out["contributions"]:
        status = "RETENUE" if c["clinic_id"] in kept_ids else "ECARTEE"
        dist = f"  distance={c['distance']:.4f}" if "distance" in c else ""
        print(f"    {c['clinic_id']:<9} {status:<8} n={c['n_samples']:<5}{dist}  {c['update_hash'][:16]}...")
    if out["reference"] is not None:
        print(f"  seuil de rejet : {ROBUST_THRESHOLD} x {out['reference']:.4f} = {ROBUST_THRESHOLD * out['reference']:.4f}")
    for c in out["substituted"]:
        print(f"  ALERTE : fichier de {c['clinic_id']} different de son ancrage (recu {c['received_hash'][:16]}...)")
    print(f"  metriques (val) : precision={metrics['accuracy']:.3f}  "
          f"log-loss={metrics['log_loss']:.4f}  F1 macro={metrics['f1_macro']:.3f}")
    print(f"\nNouveau modele global : {display_path(ws.model_path(r))}")
    print(f"Empreinte du modele   : {out['model_hash']}")
    print(f"Enregistrement du round : {display_path(out['path'])}  (empreinte {out['record_hash'][:16]}...)")
    if out["job"] is not None:
        j = out["job"]
        print(f"Ancrage du round      : {j.status}" + (f"  (bloc {j.block_number}, tx {j.tx_id[:12]}...)" if j.tx_id else "")
              + (f"  [{j.last_error}]" if j.status != "done" and j.last_error else ""))


if __name__ == "__main__":
    main()
