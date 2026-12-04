"""Pseudonymisation des patients : HMAC-SHA256 avec une clé secrète propre à chaque clinique.

Un même patient reçoit toujours le même pseudonyme DANS SA clinique (on peut donc suivre
ses décisions), mais ce pseudonyme est impossible à inverser sans la clé, et deux cliniques
donnent des pseudonymes différents au même identifiant. Seul le pseudonyme est ancré :
une blockchain étant immuable, y écrire une donnée identifiante rendrait le droit à
l'effacement impossible.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets

from common.workspace import Workspace


def clinic_secret(ws: Workspace, clinic_id: str) -> bytes:
    """Clé secrète de la clinique : créée une fois, jamais partagée, jamais ancrée."""
    path = ws.secret_key_path(clinic_id)
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(secrets.token_hex(32), encoding="utf-8")
    return bytes.fromhex(path.read_text(encoding="utf-8").strip())


def case_pseudonym(secret: bytes, patient_id: str) -> str:
    digest = hmac.new(secret, patient_id.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"CASE-{digest[:16]}"


def pseudonymize(ws: Workspace, clinic_id: str, patient_id: str) -> str:
    return case_pseudonym(clinic_secret(ws, clinic_id), patient_id)
