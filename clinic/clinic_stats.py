"""Côté CLINIQUE — round 0 : calculer les agrégats locaux pour le scaler fédéré.

Rôle :
- vérifier que le fichier CSV est valide (colonnes, valeurs, bornes) ;
- encoder Gender (Male = 1, Female = 0) ;
- calculer, pour chaque variable numérique, 4 agrégats :
      n_total (nombre de patients), n_obs (patients dont la valeur est présente),
      sum (somme des valeurs présentes), sum_sq (somme des carrés) ;
- ENVOYER ces agrégats au serveur — jamais les lignes des patients ;
- ANCRER l'empreinte de ces agrégats (configuration C), signée par la clinique.

Usage :
    python -m clinic.clinic_stats --clinic clinic_1
"""
import argparse
import json
import math

from anchoring.facade import Anchoring
from anchoring.factory_args import add_anchoring_args, anchoring_from_args
from anchoring.payloads import privacy_label, stats_n_samples
from common.console import setup_console
from common.dataset import NUMERIC_FEATURES, load_records
from common.fingerprint import fingerprint
from common.signing import ClinicSigner
from common.workspace import Workspace, display_path

SCHEMA = "fedtrace.clinic_stats.v1"


def compute_stats(records: list) -> dict:
    """4 agrégats par variable numérique."""
    stats = {}
    for feature in NUMERIC_FEATURES:
        values = [r[feature] for r in records if r[feature] is not None]
        stats[feature] = {
            "n_total": len(records),
            "n_obs": len(values),
            # math.fsum : somme exacte, indépendante de l'ordre des lignes
            # -> même résultat sur toutes les machines (déterminisme)
            "sum": math.fsum(values),
            "sum_sq": math.fsum(v * v for v in values),
        }
    return stats


def run(ws: Workspace, clinic_id: str, anchoring: Anchoring | None = None) -> dict:
    """Calcule, écrit (= envoie au serveur) et ancre les agrégats d'une clinique."""
    records = load_records(ws.train_csv(clinic_id))

    # Ce qui quitte la clinique. PAS d'horodatage : deux exécutions sur les mêmes données
    # doivent donner exactement la même empreinte.
    payload = {"schema": SCHEMA, "clinic_id": clinic_id, "features": compute_stats(records)}
    digest = fingerprint(payload)
    n_samples = stats_n_samples(payload)

    # 1. ancrage AVANT l'envoi (si le registre répond ; sinon mis en file et rejoué plus tard)
    jobs = []
    if anchoring is not None and anchoring.anchors_contributions:
        signer = ClinicSigner(clinic_id, ws.signing_key_path(clinic_id))
        jobs.append(anchoring.register_key(signer))
        jobs.append(anchoring.anchor_contribution(signer, 0, digest, n_samples, privacy_label(None), ""))
        for j in jobs:
            if j is not None and j.status == "rejected":
                raise SystemExit(f"Ancrage REFUSE par le registre ({j.last_error}) : les agregats ne sont pas envoyes.")

    # 2. envoi au serveur (écriture dans l'outbox)
    out_path = ws.stats_path(clinic_id)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, sort_keys=True)

    return {"clinic_id": clinic_id, "path": out_path, "hash": digest, "n_samples": n_samples,
            "payload": payload, "jobs": [j for j in jobs if j is not None]}


def main() -> None:
    setup_console()
    parser = argparse.ArgumentParser(description="Agregats locaux d'une clinique pour le scaler federe")
    parser.add_argument("--clinic", required=True, help="identifiant de la clinique, ex. clinic_1")
    add_anchoring_args(parser)
    args = parser.parse_args()

    ws = Workspace.default()
    anchoring = anchoring_from_args(args, ws, args.clinic)
    result = run(ws, args.clinic, anchoring)

    payload = result["payload"]
    print(f"Clinique : {args.clinic}  ({result['n_samples']} patients, fichier valide)")
    print(f"{'Variable':<10}{'n_total':>9}{'n_obs':>8}{'manquants':>11}{'sum':>16}{'sum_sq':>18}")
    for name, s in payload["features"].items():
        print(f"{name:<10}{s['n_total']:>9}{s['n_obs']:>8}{s['n_total'] - s['n_obs']:>11}"
              f"{s['sum']:>16.3f}{s['sum_sq']:>18.3f}")
    print(f"\nFichier ecrit : {display_path(result['path'])}")
    print(f"Empreinte SHA-256 : {result['hash']}")
    for j in result["jobs"]:
        print(f"Ancrage {j.kind:<13}: {j.status}" + (f"  (bloc {j.block_number}, tx {j.tx_id[:12]}...)" if j.tx_id else ""))


if __name__ == "__main__":
    main()
