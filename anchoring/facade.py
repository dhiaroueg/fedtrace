"""Façade d'ancrage : ce que chaque acteur (clinique, agrégateur) utilise, selon la configuration.

Trois configurations comparées par le sujet (§10) :

    A  fédération seule              rien n'est ancré
    B  ancrage des MODÈLES           chaque round est ancré (modèle, stratégie, retenues/écartées, métriques,
                                     parent) : le registre est un JOURNAL. Rien n'empêche d'utiliser un modèle
                                     non certifié : la porte de certification est celle des fichiers locaux.
    C  ancrage des CONTRIBUTIONS     en plus : chaque contribution est signée par sa clinique et ancrée AVANT
       + porte de certification      l'agrégation ; le registre vérifie que le round cite exactement les contributions
                                     ancrées ; les décisions sont ancrées ; la porte interroge le registre :
                                     le registre est une PORTE.

La façade ne contient aucune règle de validation (elles sont dans le contrat) : elle choisit CE QUI est
confié à l'agent d'ancrage, selon la configuration et le rôle.
"""
from __future__ import annotations

import os
from typing import Optional

from anchoring.agent import AnchoringAgent, DrainReport, Job
from anchoring.backend import LedgerBackend
from anchoring.errors import LedgerUnavailable
from anchoring.ledger import Ledger, msp_of
from anchoring.payloads import round_payload
from common import signing
from common.workspace import Workspace
from services.gate import LedgerGate, LocalFileGate

CONFIGS = ("A", "B", "C")
CONFIG_LABELS = {
    "A": "A - federation seule",
    "B": "B - ancrage des modeles (journal)",
    "C": "C - ancrage des contributions + porte de certification",
}
DEFAULT_CONFIG = "C"
DEFAULT_LEDGER = "local"


def make_backend(kind: str, ws: Workspace) -> LedgerBackend:
    if kind == "local":
        from anchoring.local_ledger import LocalLedger
        return LocalLedger(ws.ledger_path)
    if kind == "fabric":
        from anchoring.fabric_backend import FabricGatewayBackend
        return FabricGatewayBackend(os.environ.get("FEDTRACE_GATEWAY", "http://127.0.0.1:8088"))
    raise ValueError(f"registre inconnu : {kind} (attendu : local ou fabric)")


class Anchoring:
    """Les ancrages d'UN acteur dans UNE fédération."""

    def __init__(self, ws: Workspace, actor: str, config: str = DEFAULT_CONFIG, backend: Optional[LedgerBackend] = None,
                 ledger_kind: str = DEFAULT_LEDGER, sync: bool = True, max_attempts: int = 50):
        if config not in CONFIGS:
            raise ValueError(f"configuration inconnue : {config} (attendu : A, B ou C)")
        self.ws, self.actor, self.config, self.sync = ws, actor, config, sync
        self.agent: Optional[AnchoringAgent] = None
        self.ledger: Optional[Ledger] = None
        if config != "A":
            self.backend = backend or make_backend(ledger_kind, ws)
            self.ledger = Ledger(self.backend, ws.federation, msp_of(actor))
            self.agent = AnchoringAgent(self.ledger, ws.queue_path(actor), max_attempts)

    @classmethod
    def from_options(cls, ws: Workspace, actor: str, config: Optional[str] = None, ledger: Optional[str] = None,
                     backend: Optional[LedgerBackend] = None, sync: bool = True) -> "Anchoring":
        return cls(ws, actor, config or os.environ.get("FEDTRACE_CONFIG", DEFAULT_CONFIG), backend,
                   ledger or os.environ.get("FEDTRACE_LEDGER", DEFAULT_LEDGER), sync)

    # ------------------------------------------------------------------ mécanique
    @property
    def anchors_rounds(self) -> bool:
        return self.config in ("B", "C")

    @property
    def anchors_contributions(self) -> bool:
        return self.config == "C"

    def _send(self, kind: str, fn: str, args: list, key: str) -> Job:
        assert self.agent is not None
        return self.agent.submit(kind, fn, args, key) if self.sync else self.agent.enqueue(kind, fn, args, key)

    def flush(self) -> DrainReport:
        """Transmet tout ce qui est en attente (au redémarrage du registre, ou en fin de round en mode différé)."""
        return self.agent.drain() if self.agent else DrainReport()

    # ------------------------------------------------------------------ côté clinique
    def register_key(self, signer: signing.ClinicSigner) -> Optional[Job]:
        if not self.anchors_contributions:
            return None
        return self._send("key", "RegisterClinicKey", [signer.public_key_hex], f"KEY:{self.actor}")

    def anchor_contribution(self, signer: signing.ClinicSigner, round_no: int, contribution_hash: str, n_samples: int,
                            privacy: str, base_model_hash: str = "") -> Optional[Job]:
        """Ancre l'empreinte d'une contribution (statistiques au round 0, mise à jour du modèle ensuite), signée."""
        if not self.anchors_contributions:
            return None
        fed = self.ws.federation
        message = signing.contribution_message(round_no=round_no, clinic_id=self.actor, contribution_hash=contribution_hash,
                                               n_samples=n_samples, privacy=privacy, base_model_hash=base_model_hash, federation=fed)
        args = [fed, round_no, contribution_hash, n_samples, privacy, base_model_hash, signer.sign(message)]
        return self._send("contribution", "AnchorContribution", args, f"CONTRIB:{fed}:{round_no:06d}:{self.actor}")

    def anchor_decision(self, decision: dict) -> Optional[Job]:
        if not self.anchors_contributions:
            return None
        args = [self.ws.federation, decision["decision_id"], decision["case_pseudonym"], decision["model_hash"],
                decision["explanation_hash"], decision["predicted_class"], f"{float(decision['probability']):.6f}", "pending"]
        return self._send("decision", "AnchorDecision", args, f"DECISION:{decision['decision_id']}")

    def update_decision_status(self, decision_id: str, status: str, note: str = "") -> Optional[Job]:
        if not self.anchors_contributions:
            return None
        return self._send("status", "UpdateDecisionStatus", [decision_id, status, note], f"STATUS:{decision_id}:{status}")

    # ------------------------------------------------------------------ côté agrégateur
    def anchor_round(self, record: dict) -> Optional[Job]:
        if not self.anchors_rounds:
            return None
        payload = round_payload(record, with_contributions=self.anchors_contributions)
        import json
        args = [self.ws.federation, json.dumps(payload, sort_keys=True, separators=(",", ":"))]
        return self._send("round", "AnchorRound", args, f"ROUND:{self.ws.federation}:{record['round']:06d}")

    def revoke_model(self, model_hash: str, reason: str) -> Optional[Job]:
        if not self.anchors_rounds:
            return None
        return self._send("revoke", "RevokeModel", [self.ws.federation, model_hash, reason], f"REVOKE:{model_hash}")

    # ------------------------------------------------------------------ porte
    def gate(self):
        """C : interroge le registre. A et B : fichiers locaux (aucune preuve forte)."""
        if self.config == "C" and self.ledger is not None:
            return LedgerGate(self.ledger)
        return LocalFileGate(self.ws)

    @property
    def counters(self) -> dict:
        """Temps passé avec le registre, octets envoyés, transactions : pour les mesures du sujet (§10)."""
        return dict(self.agent.counters) if self.agent else {"drain_ms": 0.0, "wire_bytes": 0, "txs": 0}

    def status(self) -> dict:
        stats = self.agent.stats() if self.agent else {"pending": 0, "done": 0, "rejected": 0, "stuck": 0, "total": 0}
        return {"actor": self.actor, "config": self.config, **stats}

    def ledger_reachable(self) -> bool:
        if self.ledger is None:
            return False
        try:
            self.ledger.who_am_i()
            return True
        except LedgerUnavailable:
            return False
