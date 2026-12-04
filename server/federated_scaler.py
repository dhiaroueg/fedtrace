"""Côté SERVEUR — calculer le scaler GLOBAL (round 0).

Rôle :
- recevoir les agrégats des cliniques. Exemple : la clinique 1 envoie, pour chaque variable,
  n_total = 115 (patients), n_obs = 90 (patients dont la valeur est présente), sum = 300, sum_sq = ... ;
- additionner les statistiques ;
- calculer la moyenne globale et l'écart-type global ;
- produire le fichier scaler.json, avec l'empreinte de chaque contribution qui l'a produit.

Aucune ligne de patient n'est reçue : seulement 4 nombres par variable et par clinique.

Usage :
    python -m server.federated_scaler
"""
import argparse
import json
import math

from common.console import setup_console
from common.dataset import FEATURE_ORDER, GENDER_ENCODING, NUMERIC_FEATURES
from common.fingerprint import fingerprint
from common.workspace import DEFAULT_CLINICS, Workspace, display_path

STATS_SCHEMA = "fedtrace.clinic_stats.v1"
SCALER_SCHEMA = "fedtrace.scaler.v1"


def load_clinic_stats(ws: Workspace, clinic_id: str) -> dict:
    """Charge et contrôle les agrégats envoyés par une clinique."""
    path = ws.stats_path(clinic_id)
    if not path.exists():
        raise FileNotFoundError(f"Agregats absents pour {clinic_id} : {path} (lancer clinic_stats.py)")
    with open(path, encoding="utf-8") as f:
        payload = json.load(f)

    if payload.get("schema") != STATS_SCHEMA:
        raise ValueError(f"{clinic_id} : schema inattendu {payload.get('schema')}")
    if payload.get("clinic_id") != clinic_id:
        raise ValueError(f"{clinic_id} : le fichier declare etre {payload.get('clinic_id')}")
    if set(payload["features"]) != set(NUMERIC_FEATURES):
        raise ValueError(f"{clinic_id} : variables inattendues {sorted(payload['features'])}")

    n_totals = {s["n_total"] for s in payload["features"].values()}
    if len(n_totals) != 1:
        raise ValueError(f"{clinic_id} : n_total incoherent entre variables {n_totals}")
    for name, s in payload["features"].items():
        if not 0 <= s["n_obs"] <= s["n_total"]:
            raise ValueError(f"{clinic_id}, {name} : n_obs={s['n_obs']} incoherent")
    return payload


def combine(stats_list: list) -> dict:
    """Additionne les agrégats et calcule moyenne / écart-type globaux."""
    mean, std, observed = {}, {}, {}
    for feature in NUMERIC_FEATURES:
        N = sum(p["features"][feature]["n_total"] for p in stats_list)
        n = sum(p["features"][feature]["n_obs"] for p in stats_list)
        S = math.fsum(p["features"][feature]["sum"] for p in stats_list)
        Q = math.fsum(p["features"][feature]["sum_sq"] for p in stats_list)
        if n == 0:
            raise ValueError(f"{feature} : aucune valeur presente dans aucune clinique")

        m = S / n
        variance = max((Q - n * m * m) / N, 0.0)  # max() protège contre -1e-12 d'arrondi
        s = math.sqrt(variance)
        if s == 0.0:
            raise ValueError(f"{feature} : ecart-type nul, standardisation impossible")

        mean[feature], std[feature] = m, s
        observed[feature] = {"n_total": N, "n_obs": n}
    return {"mean": mean, "std": std, "observed": observed}


def run(ws: Workspace, clinics: list | None = None) -> dict:
    """Combine les agrégats des cliniques en un scaler fédéré et l'écrit dans l'outbox du serveur."""
    clinics = clinics or DEFAULT_CLINICS
    stats_list = [load_clinic_stats(ws, c) for c in clinics]
    result = combine(stats_list)

    scaler = {
        "schema": SCALER_SCHEMA,
        "method": "federated mean imputation + z-score",
        "feature_order": FEATURE_ORDER,
        "scaled_features": NUMERIC_FEATURES,
        "gender_encoding": GENDER_ENCODING,
        "mean": result["mean"],
        "std": result["std"],
        "observed": result["observed"],
        # lien vers les contributions : qui a fourni quoi
        "contributions": [{"clinic_id": p["clinic_id"], "stats_hash": fingerprint(p)} for p in stats_list],
    }
    digest = fingerprint(scaler)

    ws.server_dir.mkdir(parents=True, exist_ok=True)
    with open(ws.scaler_path, "w", encoding="utf-8") as f:
        json.dump(scaler, f, indent=2, sort_keys=True)
    return {"scaler": scaler, "hash": digest, "path": ws.scaler_path, "result": result, "stats": stats_list}


def main() -> None:
    setup_console()
    parser = argparse.ArgumentParser(description="Combine les agregats des cliniques en un scaler federe")
    parser.add_argument("--clinics", nargs="+", default=DEFAULT_CLINICS)
    args = parser.parse_args()

    ws = Workspace.default()
    out = run(ws, args.clinics)
    scaler, result = out["scaler"], out["result"]

    print("Contributions recues :")
    for c in scaler["contributions"]:
        print(f"  {c['clinic_id']:<10} {c['stats_hash']}")
    print(f"\n{'Variable':<10}{'presents':>14}{'moyenne':>12}{'ecart-type':>13}")
    for feature in NUMERIC_FEATURES:
        o = result["observed"][feature]
        print(f"{feature:<10}{o['n_obs']:>7}/{o['n_total']:<6}{result['mean'][feature]:>12.4f}{result['std'][feature]:>13.4f}")
    print(f"{'Gender':<10}{'regle fixe : Male=1, Female=0':>39}")
    print(f"\nFichier ecrit : {display_path(out['path'])}")
    print(f"Empreinte SHA-256 du scaler : {out['hash']}")


if __name__ == "__main__":
    main()
