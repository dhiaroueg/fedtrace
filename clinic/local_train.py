"""Côté CLINIQUE — entraînement local pour un round (round >= 1).

Déroulement, pour une clinique :
  1. recevoir le modèle global du round précédent ;
  2. vérifier : même scaler que le sien, et (option) empreinte attendue du modèle de départ ;
  3. entraîner localement, sur SES patients, par descente de gradient ;
  4. empaqueter : identité, modèle de départ, scaler, effectif, nouveaux poids, biais ;
  5. calculer l'EMPREINTE de ce paquet (déterministe : pas d'horodatage) ;
  6. SIGNER et ANCRER cette empreinte (configuration C) AVANT d'envoyer le paquet au serveur ;
  7. envoyer le paquet au serveur (écriture dans l'outbox).

Pourquoi ancrer AVANT l'envoi ? Parce que la clinique s'engage sur le contenu avant que le serveur le voie
(et donc avant qu'un éventuel problème soit visible) : c'est la non-répudiation.

Le round 0 initialise tous les poids à zéro : les trois classes ont la même probabilité (33,3 %). La descente de
gradient fait ensuite évoluer les poids pour que le modèle se rapproche des patients de la clinique.

Usage :
    python -m clinic.local_train --clinic clinic_1 --round 1
"""
import argparse
import json
from pathlib import Path

import numpy as np

from anchoring.facade import Anchoring
from anchoring.factory_args import add_anchoring_args, anchoring_from_args
from anchoring.payloads import privacy_label
from common.console import setup_console
from common.fingerprint import fingerprint
from common.model import N_CLASSES, load_model, log_loss, predict, softmax
from common.preprocess import load_dataset
from common.signing import ClinicSigner
from common.workspace import Workspace, display_path

UPDATE_SCHEMA = "fedtrace.update.v1"

# Réglages choisis ensemble (testés sur les données)
LEARNING_RATE = 0.5
LOCAL_EPOCHS = 5


def train_local(params: dict, X: np.ndarray, y: np.ndarray,
                learning_rate: float = LEARNING_RATE, epochs: int = LOCAL_EPOCHS) -> dict:
    """Descente de gradient full-batch (aucun hasard -> résultat reproductible).

    À chaque passe :
        P = probabilités prédites         (n x 3)
        Y = vraies réponses en one-hot    (n x 3)   ex. label 1 -> [0, 1, 0]
        erreur = (P - Y) / n
        gradient W = erreur^T . X         (3 x 6)
        gradient b = somme des erreurs    (3)
        W <- W - lr * gradient W
        b <- b - lr * gradient b
    """
    W = params["W"].copy()
    b = params["b"].copy()
    Y = np.eye(N_CLASSES)[y]
    n = len(y)
    for _ in range(epochs):
        P = softmax(X @ W.T + b)
        error = (P - Y) / n
        W -= learning_rate * (error.T @ X)
        b -= learning_rate * error.sum(axis=0)
    return {"W": W, "b": b}


def build_update(round_no: int, clinic_id: str, base_hash: str, scaler_hash: str,
                 n_samples: int, params: dict) -> dict:
    """Le paquet envoyé au serveur. Pas d'horodatage (le registre y ajoute le sien)."""
    return {
        "schema": UPDATE_SCHEMA,
        "round": round_no,
        "clinic_id": clinic_id,
        "base_model_hash": base_hash,
        "scaler_hash": scaler_hash,
        "n_samples": n_samples,
        "training": {
            "algorithm": "full_batch_gradient_descent",
            "learning_rate": LEARNING_RATE,
            "local_epochs": LOCAL_EPOCHS,
        },
        "privacy": {"mechanism": "none"},  # déclaré honnêtement : aucun bruit ajouté
        "W": [[float(v) for v in row] for row in params["W"]],
        "b": [float(v) for v in params["b"]],
    }


def publish_update(ws: Workspace, clinic_id: str, update: dict, anchoring: Anchoring | None) -> dict:
    """Ancre l'empreinte du paquet (signée), PUIS l'envoie au serveur.

    - ancrage refusé par le contrat (définitif) -> le paquet n'est PAS envoyé ;
    - registre injoignable                      -> le paquet est envoyé, l'ancrage reste en file et sera rejoué ;
    - ancrage confirmé                          -> le paquet est envoyé.
    """
    digest = fingerprint(update)
    job = None
    if anchoring is not None and anchoring.anchors_contributions:
        signer = ClinicSigner(clinic_id, ws.signing_key_path(clinic_id))
        anchoring.register_key(signer)
        job = anchoring.anchor_contribution(signer, update["round"], digest, update["n_samples"],
                                            privacy_label(update.get("privacy")), update["base_model_hash"])
        if job is not None and job.status == "rejected":
            raise SystemExit(f"Ancrage REFUSE par le registre ({job.last_error}) : la contribution n'est pas envoyee.")
    out_path = ws.update_path(clinic_id, update["round"])
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(update, f, indent=2, sort_keys=True)
    return {"path": out_path, "hash": digest, "job": job}


def run(ws: Workspace, clinic_id: str, round_no: int, anchoring: Anchoring | None = None,
        base_model: Path | None = None, expected_base_hash: str | None = None) -> dict:
    if round_no < 1:
        raise SystemExit("Le round doit etre >= 1 (le round 0 est le modele initial, cree par le serveur)")

    # 1. recevoir le modèle global
    base_path = Path(base_model) if base_model else ws.model_path(round_no - 1)
    params, model_scaler_hash, base_hash = load_model(base_path)

    # 2. vérifier
    X, y, scaler_hash = load_dataset(ws.train_csv(clinic_id), ws.scaler_path)
    if model_scaler_hash != scaler_hash:
        raise SystemExit(f"REFUS : le modele recu utilise le scaler {model_scaler_hash[:12]}..., "
                         f"la clinique utilise {scaler_hash[:12]}...")
    if expected_base_hash and expected_base_hash != base_hash:
        raise SystemExit(f"REFUS : modele de depart {base_hash[:12]}... different de l'attendu "
                         f"{expected_base_hash[:12]}...")

    # 3. entraîner
    loss_before = log_loss(params, X, y)
    new_params = train_local(params, X, y)
    loss_after = log_loss(new_params, X, y)
    acc_after = float((predict(new_params, X) == y).mean())

    # 4-7. empaqueter, empreinte, ancrer, envoyer
    update = build_update(round_no, clinic_id, base_hash, scaler_hash, len(y), new_params)
    published = publish_update(ws, clinic_id, update, anchoring)
    return {"clinic_id": clinic_id, "round": round_no, "base_hash": base_hash, "scaler_hash": scaler_hash,
            "n_samples": len(y), "loss_before": loss_before, "loss_after": loss_after, "accuracy": acc_after,
            "update": update, **published}


def main() -> None:
    setup_console()
    parser = argparse.ArgumentParser(description="Entrainement local d'une clinique pour un round")
    parser.add_argument("--clinic", required=True, help="ex. clinic_1")
    parser.add_argument("--round", type=int, required=True, help="numero du round (>= 1)")
    parser.add_argument("--base-model", help="modele global de depart (defaut : outbox/server/models/round_<n-1>.json)")
    parser.add_argument("--expected-base-hash", help="empreinte attendue du modele de depart")
    add_anchoring_args(parser)
    args = parser.parse_args()

    ws = Workspace.default()
    anchoring = anchoring_from_args(args, ws, args.clinic)
    r = run(ws, args.clinic, args.round, anchoring, args.base_model, args.expected_base_hash)

    print(f"Clinique {args.clinic} - round {args.round}")
    print(f"  modele de depart    : {r['base_hash']}")
    print(f"  scaler verifie      : {r['scaler_hash']}")
    print(f"  patients locaux     : {r['n_samples']}")
    print(f"  entrainement        : lr={LEARNING_RATE}, {LOCAL_EPOCHS} passes, full-batch")
    print(f"  log-loss locale     : {r['loss_before']:.4f} -> {r['loss_after']:.4f}")
    print(f"  precision locale    : {r['accuracy']:.3f}")
    print(f"\nFichier ecrit : {display_path(r['path'])}")
    print(f"Empreinte de la contribution : {r['hash']}")
    if r["job"] is not None:
        j = r["job"]
        print(f"Ancrage             : {j.status}" + (f"  (bloc {j.block_number}, tx {j.tx_id[:12]}...)" if j.tx_id else ""))


if __name__ == "__main__":
    main()
