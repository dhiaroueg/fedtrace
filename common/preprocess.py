"""Nettoyer et préparer les données pour l'apprentissage automatique.

- remplacer les valeurs manquantes par la moyenne FÉDÉRÉE ;
- standardiser les variables (z-score) avec le scaler GLOBAL ;
- produire les données dans le format attendu par le modèle (matrice X, vecteur y).

Le scaler n'est pas calculé ici : il est produit par le serveur (server/federated_scaler.py) à partir des
agrégats que chaque clinique envoie, sans qu'aucun patient ne quitte sa clinique.
"""
import argparse
import json
from pathlib import Path

import numpy as np

from common.console import setup_console
from common.dataset import FEATURE_ORDER, NUMERIC_FEATURES, load_records
from common.fingerprint import fingerprint
from common.workspace import ROOT, Workspace

SCALER_SCHEMA = "fedtrace.scaler.v1"


def load_scaler(path):
    """Charge le scaler et retourne (scaler, empreinte)."""
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"Scaler introuvable : {path} (lancer server.federated_scaler)")
    with open(path, encoding="utf-8") as f:
        scaler = json.load(f)
    if scaler.get("schema") != SCALER_SCHEMA:
        raise ValueError(f"Schema de scaler inattendu : {scaler.get('schema')}")
    if scaler.get("feature_order") != FEATURE_ORDER:
        raise ValueError("L'ordre des variables du scaler ne correspond pas au code")
    return scaler, fingerprint(scaler)


def transform(records: list, scaler: dict):
    """Transforme les patients en matrice X (n x 6) et vecteur y (n)."""
    X = np.empty((len(records), len(FEATURE_ORDER)), dtype=np.float64)
    y = np.empty(len(records), dtype=np.int64)
    for i, r in enumerate(records):
        for j, feature in enumerate(FEATURE_ORDER):
            value = r[feature]
            if feature in NUMERIC_FEATURES:
                if value is None:
                    value = scaler["mean"][feature]  # imputation par la moyenne federee
                value = (value - scaler["mean"][feature]) / scaler["std"][feature]
            X[i, j] = value
        y[i] = r["label"]
    return X, y


def load_dataset(csv_path, scaler_path):
    """Raccourci : lire + valider + nettoyer. Retourne X, y et l'empreinte du scaler."""
    scaler, scaler_hash = load_scaler(scaler_path)
    X, y = transform(load_records(csv_path), scaler)
    return X, y, scaler_hash


def main() -> None:
    setup_console()
    ws = Workspace.default()
    parser = argparse.ArgumentParser(description="Verifie le nettoyage d'un fichier avec le scaler federe")
    parser.add_argument("--input", required=True, help="ex. data/clinic_1/train.csv")
    parser.add_argument("--scaler", default=str(ws.scaler_path))
    args = parser.parse_args()

    X, y, scaler_hash = load_dataset(ROOT / args.input, args.scaler)

    print(f"Fichier : {args.input}")
    print(f"Scaler utilise : {scaler_hash}")
    print(f"Matrice X : {X.shape[0]} patients x {X.shape[1]} variables, valeurs manquantes restantes : {int(np.isnan(X).sum())}")
    print(f"Labels : sains={int((y == 0).sum())}  seropositifs={int((y == 1).sum())}  seronegatifs={int((y == 2).sum())}")
    print(f"\n{'Variable':<10}{'moyenne':>10}{'ecart-type':>12}{'min':>9}{'max':>9}")
    for j, feature in enumerate(FEATURE_ORDER):
        col = X[:, j]
        print(f"{feature:<10}{col.mean():>10.3f}{col.std():>12.3f}{col.min():>9.2f}{col.max():>9.2f}")


if __name__ == "__main__":
    main()
