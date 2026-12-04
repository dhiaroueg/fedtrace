"""Porte de certification : « la blockchain comme PORTE, non comme journal » (sujet, §6).

Avant tout diagnostic, on interroge le registre avec l'empreinte du modèle chargé :

    certifié   -> diagnostic AUTORISÉ
    inconnu    -> REFUSÉ (aucun round ne correspond : modèle entraîné hors fédération, ou substitué)
    révoqué    -> REFUSÉ (le modèle a été retiré par l'agrégateur)
    injoignable-> REFUSÉ (le registre ne répond pas, ou sa chaîne est corrompue)

La porte « échoue fermée » : en cas de doute, rien ne sort. C'est un choix de sécurité assumé : un
diagnostic produit par un modèle dont on ne peut PROUVER la provenance est pire qu'un diagnostic retardé.
(Le coût est la disponibilité : mesuré dans measures/, « taux de faux refus ».)

Deux portes, selon la configuration :
    LedgerGate    (configuration C) : interroge le registre.
    LocalFileGate (configurations A et B) : cherche dans les fichiers de rounds de l'outbox, comme le faisait
                  la première version du projet. Facile à contourner : quelqu'un qui modifie aussi le fichier
                  de round passe inaperçu. C'est précisément ce que le registre empêche.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Optional

from anchoring.errors import ContractError, LedgerUnavailable
from anchoring.ledger import Ledger
from common.workspace import Workspace


@dataclass(frozen=True)
class GateResult:
    allowed: bool
    status: str                      # certified | unknown | revoked | unreachable | local-unverified
    round: Optional[int]
    reason: str
    mode: str                        # ledger | local-files
    record_hash: Optional[str] = None

    def as_dict(self) -> dict:
        return {"allowed": self.allowed, "status": self.status, "round": self.round, "reason": self.reason,
                "mode": self.mode, "recordHash": self.record_hash}


class LedgerGate:
    mode = "ledger"

    def __init__(self, ledger: Ledger):
        self.ledger = ledger

    def check(self, model_hash: str) -> GateResult:
        try:
            v = self.ledger.verify_model(model_hash)
        except LedgerUnavailable as e:
            return GateResult(False, "unreachable", None,
                              f"registre injoignable ({e}) : aucune preuve de certification, diagnostic refusé", self.mode)
        except ContractError as e:
            return GateResult(False, "unknown", None, f"empreinte refusée par le registre : {e.message}", self.mode)
        if v["status"] == "certified":
            return GateResult(True, "certified", v["round"],
                              f"modèle certifié par la fédération au round {v['round']} (stratégie {v.get('strategy')})",
                              self.mode, v.get("recordHash"))
        if v["status"] == "revoked":
            return GateResult(False, "revoked", v["round"],
                              f"modèle du round {v['round']} RÉVOQUÉ : {v.get('revokedReason')}", self.mode, v.get("recordHash"))
        return GateResult(False, "unknown", None,
                          "aucun round certifié ne correspond à cette empreinte : modèle non certifié", self.mode)


class LocalFileGate:
    """Porte de la première version : recherche dans outbox/server/rounds/*.json (aucune preuve forte)."""
    mode = "local-files"

    def __init__(self, ws: Workspace):
        self.ws = ws

    def check(self, model_hash: str) -> GateResult:
        for path in sorted(self.ws.rounds_dir.glob("round_*.json")):
            record = json.loads(path.read_text(encoding="utf-8"))
            if record.get("model_hash") == model_hash:
                return GateResult(True, "local-unverified", record["round"],
                                  f"modèle trouvé dans les fichiers locaux, round {record['round']} (non vérifiable : pas de registre)",
                                  self.mode)
        return GateResult(False, "unknown", None, "aucun round local ne correspond à cette empreinte", self.mode)
