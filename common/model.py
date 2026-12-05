"""
FedTrace - le modele : regression logistique multinomiale (3 classes).

Parametres :
    W : matrice 3 x 6  (une ligne de poids par classe, une colonne par variable)
    b : vecteur de 3 biais
    -> 3*6 + 3 = 21 nombres au total

Prediction pour un patient x (6 valeurs nettoyees) :
    scores  z = W . x + b                 (3 scores, un par classe)
    probas  p = softmax(z)                (3 probabilites qui somment a 1)
    classe  = celle qui a la plus grande probabilite

Classes : 0 = sain, 1 = polyarthrite seropositive, 2 = seronegative.

Le modele est lie au scaler qui a prepare ses donnees : l'empreinte du scaler
fait partie de l'empreinte du modele. Un meme jeu de poids avec un autre
pretraitement est donc un AUTRE modele.

Demonstration :
    python -m common.model
"""
import json
from pathlib import Path

import numpy as np

from common.dataset import FEATURE_ORDER
from common.fingerprint import fingerprint

MODEL_SCHEMA = "fedtrace.model.v1"
ARCHITECTURE = "multinomial_logistic_regression"
CLASSES = [0, 1, 2]
CLASS_NAMES = {0: "sain", 1: "seropositif", 2: "seronegatif"}
N_FEATURES = len(FEATURE_ORDER)   # 6
N_CLASSES = len(CLASSES)          # 3
N_PARAMS = N_CLASSES * N_FEATURES + N_CLASSES  # 21


# ------------------------------------------------------------------ creation

def init_params() -> dict:
    """Modele initial (round 0) : tous les poids a zero.
    Deterministe : meme modele et meme empreinte (zeros exacts). Attention : apres entrainement, l'empreinte n'est identique
    qu'a plateforme egale (le dernier bit des flottants peut changer d'une machine a l'autre).
    (La regression logistique est convexe : partir de zero ne pose aucun probleme.)"""
    return {
        "W": np.zeros((N_CLASSES, N_FEATURES), dtype=np.float64),
        "b": np.zeros(N_CLASSES, dtype=np.float64),
    }


def params_to_vector(params: dict) -> np.ndarray:
    """Aplatit (W, b) en un seul vecteur de 21 nombres (utile pour l'agregation)."""
    return np.concatenate([params["W"].ravel(), params["b"]])


def vector_to_params(vector) -> dict:
    """Inverse de params_to_vector."""
    vector = np.asarray(vector, dtype=np.float64)
    if vector.shape != (N_PARAMS,):
        raise ValueError(f"Vecteur de {vector.shape} au lieu de ({N_PARAMS},)")
    return {
        "W": vector[: N_CLASSES * N_FEATURES].reshape(N_CLASSES, N_FEATURES).copy(),
        "b": vector[N_CLASSES * N_FEATURES:].copy(),
    }


# ------------------------------------------------------------------ prediction

def softmax(Z: np.ndarray) -> np.ndarray:
    """Transforme des scores en probabilites. On soustrait le max de chaque ligne
    pour eviter les debordements numeriques (exp de grands nombres)."""
    Z = Z - Z.max(axis=1, keepdims=True)
    E = np.exp(Z)
    return E / E.sum(axis=1, keepdims=True)


def predict_proba(params: dict, X: np.ndarray) -> np.ndarray:
    """Probabilites (n patients x 3 classes)."""
    return softmax(X @ params["W"].T + params["b"])


def predict(params: dict, X: np.ndarray) -> np.ndarray:
    """Classe predite pour chaque patient."""
    return predict_proba(params, X).argmax(axis=1)


def log_loss(params: dict, X: np.ndarray, y: np.ndarray) -> float:
    """Entropie croisee moyenne : plus c'est bas, mieux c'est. ln(3) = 1.0986 = hasard."""
    P = predict_proba(params, X)
    return float(-np.mean(np.log(np.clip(P[np.arange(len(y)), y], 1e-15, 1.0))))


# ------------------------------------------------------------------ empreinte / fichier

def model_payload(params: dict, scaler_hash: str) -> dict:
    """Ce qui definit le modele, sous forme JSON. C'est ce contenu qui est hashe."""
    return {
        "schema": MODEL_SCHEMA,
        "architecture": ARCHITECTURE,
        "feature_order": FEATURE_ORDER,
        "classes": CLASSES,
        "scaler_hash": scaler_hash,
        "W": [[float(v) for v in row] for row in params["W"]],
        "b": [float(v) for v in params["b"]],
    }


def model_fingerprint(params: dict, scaler_hash: str) -> str:
    """Empreinte SHA-256 du modele (poids + architecture + scaler)."""
    return fingerprint(model_payload(params, scaler_hash))


def save_model(params: dict, scaler_hash: str, path) -> str:
    """Ecrit le modele en JSON et retourne son empreinte."""
    payload = model_payload(params, scaler_hash)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, sort_keys=True)
    return fingerprint(payload)


def load_model(path):
    """Relit un modele. Retourne (params, scaler_hash, empreinte recalculee)."""
    with open(path, encoding="utf-8") as f:
        payload = json.load(f)
    if payload.get("schema") != MODEL_SCHEMA or payload.get("architecture") != ARCHITECTURE:
        raise ValueError("Fichier qui n'est pas un modele FedTrace")
    if payload.get("feature_order") != FEATURE_ORDER:
        raise ValueError("Ordre des variables different de celui du code")
    params = {"W": np.array(payload["W"], dtype=np.float64), "b": np.array(payload["b"], dtype=np.float64)}
    if params["W"].shape != (N_CLASSES, N_FEATURES) or params["b"].shape != (N_CLASSES,):
        raise ValueError("Dimensions du modele incorrectes")
    return params, payload["scaler_hash"], fingerprint(payload)


# ------------------------------------------------------------------ demonstration

if __name__ == "__main__":
    from common.preprocess import load_dataset

    root = Path(__file__).resolve().parent.parent
    X, y, scaler_hash = load_dataset(root / "data" / "server" / "val.csv")

    params = init_params()
    print(f"Modele : {ARCHITECTURE}, {N_PARAMS} parametres")
    print(f"Scaler associe : {scaler_hash}")
    print(f"Empreinte du modele initial (round 0) : {model_fingerprint(params, scaler_hash)}")

    P = predict_proba(params, X)
    print(f"\nSur val ({len(y)} patients), modele NON entraine :")
    print(f"  probabilites du 1er patient : {np.round(P[0], 4)}")
    print(f"  log-loss : {log_loss(params, X, y):.4f}   (ln 3 = 1.0986 -> le hasard)")
    print(f"  precision : {(predict(params, X) == y).mean():.3f}")

    # determinisme : reconstruire, sauvegarder, relire -> meme empreinte
    vec = params_to_vector(params)
    same = vector_to_params(vec)
    tmp = root / "outbox" / "server" / "_demo_model.json"
    saved_hash = save_model(same, scaler_hash, tmp)
    _, _, reloaded_hash = load_model(tmp)
    tmp.unlink()
    print(f"\nEmpreinte apres sauvegarde/relecture identique : {saved_hash == reloaded_hash}")