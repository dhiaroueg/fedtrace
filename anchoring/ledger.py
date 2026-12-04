"""Client typé du registre : une méthode Python par fonction du contrat.

Il traduit les appels en arguments TEXTE (comme Fabric), appelle le moteur (local ou Fabric),
et rend des dictionnaires Python. Il ne contient AUCUNE règle métier : les règles sont dans le
contrat, qui s'applique de la même façon quel que soit le moteur.

Une instance représente UN acteur (son identité MSP) dans UNE fédération :
    Ledger(backend, "fedtrace-ra", "Clinic1MSP")      la clinique 1
    Ledger(backend, "fedtrace-ra", "AggregatorMSP")   l'agrégateur
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Optional

from anchoring.backend import LedgerBackend
from anchoring.errors import ContractError, E_NOT_FOUND

AGGREGATOR_MSP = "AggregatorMSP"


def msp_of(actor: str) -> str:
    """'aggregator' -> 'AggregatorMSP' ; 'clinic_2' -> 'Clinic2MSP'. Les MSP sont déjà au bon format."""
    if actor == "aggregator":
        return AGGREGATOR_MSP
    if actor.startswith("clinic_") and actor[7:].isdigit():
        return f"Clinic{int(actor[7:])}MSP"
    return actor


def actor_of(msp: str) -> str:
    if msp == AGGREGATOR_MSP:
        return "aggregator"
    if msp.startswith("Clinic") and msp.endswith("MSP") and msp[6:-3].isdigit():
        return f"clinic_{int(msp[6:-3])}"
    return msp


@dataclass(frozen=True)
class Tx:
    """Résultat d'une transaction acceptée."""
    value: dict
    tx_id: str
    block_number: Optional[int]
    idempotent: bool          # déjà ancré à l'identique : rien de nouveau n'a été écrit
    elapsed_ms: float
    wire_bytes: int


class Ledger:
    def __init__(self, backend: LedgerBackend, federation: str, msp: str):
        self.backend = backend
        self.federation = federation
        self.msp = msp

    @property
    def actor(self) -> str:
        return actor_of(self.msp)

    def as_actor(self, actor: str) -> "Ledger":
        """Même registre, autre identité (utile pour les scénarios et les tests)."""
        return Ledger(self.backend, self.federation, msp_of(actor))

    # ------------------------------------------------------------------ mécanique
    def _submit(self, fn: str, *args) -> Tx:
        receipt = self.backend.submit(self.msp, fn, [str(a) for a in args])
        value = json.loads(receipt.value) if receipt.value else {}
        return Tx(value, receipt.tx_id, receipt.block_number,
                  bool(isinstance(value, dict) and value.get("idempotent")),
                  receipt.elapsed_ms, receipt.wire_bytes)

    def _query(self, fn: str, *args):
        return json.loads(self.backend.evaluate(self.msp, fn, [str(a) for a in args]))

    def _find(self, fn: str, *args):
        try:
            return self._query(fn, *args)
        except ContractError as e:
            if e.code == E_NOT_FOUND:
                return None
            raise

    def call(self, fn: str, args: list) -> Tx:
        """Transaction générique (utilisée par l'agent d'ancrage pour rejouer une demande mise en file)."""
        return self._submit(fn, *args)

    # ------------------------------------------------------------------ écritures
    def register_clinic_key(self, public_key_hex: str) -> Tx:
        return self._submit("RegisterClinicKey", public_key_hex)

    def anchor_contribution(self, round_no: int, contribution_hash: str, n_samples: int, privacy: str,
                            base_model_hash: str, signature: str) -> Tx:
        return self._submit("AnchorContribution", self.federation, round_no, contribution_hash, n_samples,
                            privacy, base_model_hash or "", signature)

    def anchor_round(self, payload: dict) -> Tx:
        return self._submit("AnchorRound", self.federation, json.dumps(payload, sort_keys=True, separators=(",", ":")))

    def anchor_decision(self, decision_id: str, case_pseudonym: str, model_hash: str, explanation_hash: str,
                        predicted_class: int, probability: float, status: str = "pending") -> Tx:
        return self._submit("AnchorDecision", self.federation, decision_id, case_pseudonym, model_hash,
                            explanation_hash, predicted_class, f"{float(probability):.6f}", status)

    def update_decision_status(self, decision_id: str, status: str, note: str = "") -> Tx:
        return self._submit("UpdateDecisionStatus", decision_id, status, note)

    def revoke_model(self, model_hash: str, reason: str) -> Tx:
        return self._submit("RevokeModel", self.federation, model_hash, reason)

    # ------------------------------------------------------------------ lectures
    def who_am_i(self) -> dict:
        return self._query("WhoAmI")

    def get_clinic_key(self, clinic_id: str) -> Optional[dict]:
        return self._find("GetClinicKey", clinic_id)

    def get_contribution(self, round_no: int, clinic_id: str) -> Optional[dict]:
        return self._find("GetContribution", self.federation, round_no, clinic_id)

    def get_round(self, round_no: int) -> Optional[dict]:
        return self._find("GetRound", self.federation, round_no)

    def list_rounds(self) -> list:
        return self._query("ListRounds", self.federation)

    def verify_model(self, model_hash: str) -> dict:
        return self._query("VerifyModel", self.federation, model_hash)

    def get_decision(self, decision_id: str) -> Optional[dict]:
        return self._find("GetDecision", decision_id)

    def verify_decision(self, decision_id: str, explanation_hash: str) -> dict:
        return self._query("VerifyDecision", decision_id, explanation_hash)

    def list_decisions(self) -> list:
        return self._query("ListDecisions", self.federation)

    def get_model_provenance(self, model_hash: str) -> dict:
        return self._query("GetModelProvenance", self.federation, model_hash)

    def get_history(self, key: str) -> list:
        return self._query("GetHistory", key)

    def summary(self) -> dict:
        return self._query("GetSummary", self.federation)
