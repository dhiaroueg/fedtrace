"""Empreintes SHA-256 déterministes (la brique dont dépend toute la vérification).

Règle d'or : deux exécutions identiques doivent donner EXACTEMENT la même empreinte,
sinon toute la vérification s'effondre. Deux formes sont fournies :

* `fingerprint(obj)` — empreinte d'un objet JSON (modèle, mise à jour, scaler, explication,
  enregistrement de round…). Forme canonique : clés triées, aucun espace, UTF-8,
  NaN/infini REFUSÉS, zéro négatif ramené à zéro. C'est la forme utilisée par tout le projet.
* `tensor_fingerprint(tenseurs)` — empreinte binaire d'un ou plusieurs tableaux de nombres
  (float32 petit-boutiste, noms triés, en-tête JSON canonique). Elle est utilisée pour
  les gros vecteurs (mesures de volume en fonction de la taille du modèle) : elle ne dépend
  ni de la mise en forme JSON ni de la longueur du texte des nombres.

La vérification ne repose JAMAIS sur un ré-entraînement : on recalcule l'empreinte du
fichier stocké et on la compare à celle qui est ancrée.
"""
from __future__ import annotations

import hashlib
import json
import math
from typing import Any, Mapping

TENSOR_PREFIX = b"FedTrace-v1\n"


def _normalise(obj: Any) -> Any:
    """Ramène -0.0 à 0.0 (deux écritures du même nombre) et refuse NaN / infini."""
    if isinstance(obj, float):
        if not math.isfinite(obj):
            raise ValueError("valeur NaN ou infinie : empreinte impossible")
        return 0.0 if obj == 0.0 else obj
    if isinstance(obj, dict):
        return {k: _normalise(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_normalise(v) for v in obj]
    return obj


def canonical_json(obj: Any) -> bytes:
    """Octets JSON canoniques : toujours identiques pour un même contenu."""
    return json.dumps(
        _normalise(obj),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def sha256_hex(data: bytes) -> str:
    """Empreinte SHA-256 en hexadécimal (64 caractères)."""
    return hashlib.sha256(data).hexdigest()


def fingerprint(obj: Any) -> str:
    """Empreinte d'un objet Python = SHA-256 de sa forme canonique."""
    return sha256_hex(canonical_json(obj))


def bytes_fingerprint(data: bytes) -> str:
    return sha256_hex(data)


def tensor_fingerprint(tensors: Mapping[str, Any]) -> str:
    """SHA-256(préfixe, en-tête canonique, octets float32 des tenseurs triés par nom)."""
    import numpy as np  # import local : le reste du module n'en a pas besoin

    names = sorted(tensors)
    arrays = []
    for name in names:
        a = np.asarray(tensors[name], dtype="<f4")
        if not np.all(np.isfinite(a)):
            raise ValueError(f"valeur NaN ou infinie dans le tenseur {name!r}")
        arrays.append(np.ascontiguousarray(a + np.float32(0.0)))  # +0.0 : -0.0 devient +0.0
    header = canonical_json([{"name": n, "dtype": "float32", "shape": list(a.shape)} for n, a in zip(names, arrays)])
    h = hashlib.sha256()
    h.update(TENSOR_PREFIX)
    h.update(len(header).to_bytes(8, "big"))
    h.update(header)
    for a in arrays:
        h.update(a.tobytes(order="C"))
    return h.hexdigest()
