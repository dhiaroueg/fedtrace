"""Signature des contributions par les cliniques elles-mêmes (Ed25519).

Chaque clinique possède une paire de clés :
  * la clé PRIVÉE reste dans la clinique (`data/<clinique>/signing_key.pem`, jamais versionnée) ;
  * la clé PUBLIQUE est enregistrée une fois dans le registre (`RegisterClinicKey`).

Une contribution est signée avant d'être ancrée. Le registre vérifie la signature avec la
clé publique enregistrée ; un auditeur peut la revérifier lui-même, hors du registre.
Résultat : la clinique ne peut pas nier la contribution (non-répudiation cryptographique),
et personne — pas même l'opérateur du registre — ne peut en forger une à son nom.

Sous Hyperledger Fabric, la transaction est DÉJÀ signée par le certificat X.509 de
l'organisation (MSP). Cette signature applicative s'y ajoute : elle est portée par la donnée
elle-même et reste vérifiable si la contribution est recopiée ailleurs.

Format : clé publique = DER SubjectPublicKeyInfo en hexadécimal (88 caractères),
signature = 64 octets en hexadécimal (128 caractères).
"""
from __future__ import annotations

import os
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from common.fingerprint import canonical_json

PUBLIC_KEY_HEX_LEN = 88
SPKI_PREFIX_HEX = "302a300506032b6570032100"


def contribution_message(*, round_no: int, clinic_id: str, contribution_hash: str, n_samples: int,
                         privacy: str, base_model_hash: str, federation: str) -> bytes:
    """Ce qui est signé : l'empreinte ET ses conditions (round, effectif, confidentialité, modèle de départ)."""
    return canonical_json({
        "type": "contribution",
        "federationId": federation,
        "round": int(round_no),
        "clinicId": clinic_id,
        "contributionHash": contribution_hash,
        "nSamples": int(n_samples),
        "privacy": privacy,
        "baseModelHash": base_model_hash or "",
    })


def public_key_hex(public_key: Ed25519PublicKey) -> str:
    der = public_key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return der.hex()


def verify(public_key_hexa: str, message: bytes, signature_hex: str) -> bool:
    """Vrai si `signature_hex` est une signature valide de `message` par la clé publique donnée."""
    try:
        key = serialization.load_der_public_key(bytes.fromhex(public_key_hexa))
        if not isinstance(key, Ed25519PublicKey):
            return False
        key.verify(bytes.fromhex(signature_hex), message)
        return True
    except (InvalidSignature, ValueError):
        return False


class ClinicSigner:
    """Paire de clés d'une clinique. Créée au premier usage si elle n'existe pas."""

    def __init__(self, clinic_id: str, key_path: Path):
        self.clinic_id = clinic_id
        self.key_path = Path(key_path)
        if self.key_path.exists():
            self._key = serialization.load_pem_private_key(self.key_path.read_bytes(), password=None)
        else:
            self._key = Ed25519PrivateKey.generate()
            self.key_path.parent.mkdir(parents=True, exist_ok=True)
            pem = self._key.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
            fd = os.open(self.key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(pem)

    @property
    def public_key_hex(self) -> str:
        return public_key_hex(self._key.public_key())

    def sign(self, message: bytes) -> str:
        return self._key.sign(message).hex()
