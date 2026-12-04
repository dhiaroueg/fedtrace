"""Côté SERVEUR — création du round 0.

Le round 0 est le point de départ de toute la provenance. Il fige :
  - le scaler fédéré (et les agrégats des cliniques qui l'ont produit) ;
  - le modèle initial (tous les poids à zéro) ;
  - ses métriques sur val (le niveau du hasard).

Il écrit :
    outbox/server/models/round_0.json   -> le modèle initial (envoyé aux cliniques)
    outbox/server/rounds/round_0.json   -> l'enregistrement du round 0 (ancré dans le registre)

Usage :
    python -m server.init_round0
"""
import argparse
import json

from anchoring.facade import Anchoring
from anchoring.factory_args import add_anchoring_args, anchoring_from_args
from anchoring.payloads import stats_n_samples
from common.console import setup_console
from common.fingerprint import fingerprint
from common.model import init_params, model_fingerprint, save_model
from common.preprocess import load_dataset, load_scaler
from common.workspace import AGGREGATOR, Workspace, display_path
from server.aggregate import ROUND_SCHEMA, evaluate


def run(ws: Workspace, anchoring: Anchoring | None = None) -> dict:
    scaler, scaler_hash = load_scaler(ws.scaler_path)

    params = init_params()
    model_hash = model_fingerprint(params, scaler_hash)

    X_val, y_val, _ = load_dataset(ws.val_csv, ws.scaler_path)
    metrics = evaluate(params, X_val, y_val)

    # effectif déclaré par chaque clinique (d'après ses agrégats, présents dans l'outbox)
    n_by_clinic = {}
    for c in scaler["contributions"]:
        with open(ws.stats_path(c["clinic_id"]), encoding="utf-8") as f:
            stats = json.load(f)
        if fingerprint(stats) != c["stats_hash"]:
            raise SystemExit(f"REFUS : les agregats de {c['clinic_id']} ne correspondent pas a ceux qui ont produit le scaler")
        n_by_clinic[c["clinic_id"]] = stats_n_samples(stats)

    record = {
        "schema": ROUND_SCHEMA,
        "round": 0,
        "model_hash": model_hash,
        "parent_round": None,          # le round 0 n'a pas de parent
        "parent_model_hash": None,
        "scaler_hash": scaler_hash,
        "strategy": "init_zero",       # pas d'agrégation : poids à zéro
        "accepted": [c["clinic_id"] for c in scaler["contributions"]],
        "rejected": [],
        # au round 0, les "contributions" sont les agrégats qui ont produit le scaler
        "contributions": [
            {"clinic_id": c["clinic_id"], "stats_hash": c["stats_hash"], "n_samples": n_by_clinic[c["clinic_id"]]}
            for c in scaler["contributions"]
        ],
        "metrics": metrics,
    }

    # ancrage AVANT la publication du modèle (le modèle n'est envoyé aux cliniques qu'ensuite)
    job = anchoring.anchor_round(record) if anchoring is not None else None
    if job is not None and job.status == "rejected":
        raise SystemExit(f"Ancrage du round 0 REFUSE par le registre ({job.last_error}) : modele non publie.")

    save_model(params, scaler_hash, ws.model_path(0))
    ws.rounds_dir.mkdir(parents=True, exist_ok=True)
    with open(ws.round_path(0), "w", encoding="utf-8") as f:
        json.dump(record, f, indent=2, sort_keys=True)
    return {"record": record, "model_hash": model_hash, "job": job, "path": ws.round_path(0),
            "record_hash": fingerprint(record)}


def main() -> None:
    setup_console()
    parser = argparse.ArgumentParser(description="Creation du round 0 (scaler + modele initial)")
    add_anchoring_args(parser)
    args = parser.parse_args()
    ws = Workspace.default()
    out = run(ws, anchoring_from_args(args, ws, AGGREGATOR))
    record, metrics = out["record"], out["record"]["metrics"]

    print("Round 0 cree")
    print(f"  scaler             : {record['scaler_hash']}")
    print(f"  agregats retenus   : {', '.join(record['accepted'])}")
    print(f"  modele initial     : {out['model_hash']}")
    print(f"  metriques (val)    : precision={metrics['accuracy']:.3f}  log-loss={metrics['log_loss']:.4f}")
    print(f"  enregistrement     : {display_path(out['path'])}  (empreinte {out['record_hash'][:16]}...)")
    if out["job"] is not None:
        j = out["job"]
        print(f"  ancrage du round   : {j.status}" + (f"  (bloc {j.block_number}, tx {j.tx_id[:12]}...)" if j.tx_id else ""))


if __name__ == "__main__":
    main()
