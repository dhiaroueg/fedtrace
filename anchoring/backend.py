"""Interface commune des moteurs de registre (modularité : le reste du code ne sait pas lequel il utilise).

Deux moteurs : `LocalLedger` (chaîne de blocs hash-chaînée en fichier, sans infrastructure) et
`FabricGatewayBackend` (réseau Hyperledger Fabric réel, via la passerelle Node.js). Le contrat est le
même : mêmes fonctions, mêmes règles, mêmes erreurs.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Protocol


@dataclass(frozen=True)
class Receipt:
    """Accusé d'une transaction validée."""
    value: str                       # réponse du contrat (JSON texte)
    tx_id: str                       # identifiant de la transaction
    block_number: Optional[int]      # bloc qui la contient (None : rien à écrire, déjà ancré)
    elapsed_ms: float = 0.0          # durée de l'appel, du point de vue du client
    wire_bytes: int = 0              # volume envoyé au registre (arguments), pour les mesures


class LedgerBackend(Protocol):
    name: str

    def submit(self, msp: str, fn: str, args: list) -> Receipt:
        """Transaction : modifie le registre. Peut lever ContractError ou LedgerUnavailable."""

    def evaluate(self, msp: str, fn: str, args: list) -> str:
        """Lecture : ne modifie rien. Peut lever ContractError ou LedgerUnavailable."""
