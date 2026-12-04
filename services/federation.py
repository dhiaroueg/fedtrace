"""Orchestration d'une fédération (en un seul processus) : sert aux tests, à la console et aux mesures.

`run_federation.py` fait la même chose en lançant chaque étape comme un processus séparé (comme si chaque clinique
et le serveur tournaient sur des machines différentes). Ici, les mêmes fonctions `run()` sont appelées directement :
c'est plus rapide et permet de mesurer finement. Les résultats sont IDENTIQUES (mêmes empreintes).

    fed = Federation(ws, config="C")
    fed.start()                       # round 0 : agrégats -> scaler -> modèle initial
    fed.run_round(1)                  # entraînement des cliniques, agrégation, ancrage
    fed.run_round(2, attackers={"clinic_3": 10.0})    # clinic_3 empoisonne sa contribution (sign flip x10)
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Optional

from anchoring.backend import LedgerBackend
from anchoring.facade import Anchoring, make_backend
from clinic import clinic_stats, local_train, malicious_train
from common.workspace import AGGREGATOR, DEFAULT_CLINICS, Workspace
from server import aggregate, federated_scaler, init_round0


@dataclass
class RoundTiming:
    round: int
    total_ms: float = 0.0
    clinics_ms: float = 0.0
    server_ms: float = 0.0
    anchoring_ms: float = 0.0        # temps passé à dialoguer avec le registre pendant ce round
    wire_bytes: int = 0              # octets envoyés au registre pendant ce round
    txs: int = 0                     # transactions écrites pendant ce round
    extra: dict = field(default_factory=dict)


class Federation:
    def __init__(self, ws: Workspace, config: str = "C", strategy: str = "robust", clinics: Optional[list] = None,
                 backend: Optional[LedgerBackend] = None, ledger: str = "local", sync: bool = True):
        self.ws = ws
        self.config = config
        self.strategy = strategy
        self.clinics = list(clinics or DEFAULT_CLINICS)
        self.sync = sync
        self.backend = backend if backend is not None else (make_backend(ledger, ws) if config != "A" else None)
        self._anchoring: dict = {}
        self.timings: list = []
        self.records: dict = {}

    # ------------------------------------------------------------------ acteurs
    def anchoring(self, actor: str) -> Anchoring:
        if actor not in self._anchoring:
            self._anchoring[actor] = Anchoring(self.ws, actor, self.config, self.backend, sync=self.sync)
        return self._anchoring[actor]

    def _counters(self) -> dict:
        total = {"drain_ms": 0.0, "wire_bytes": 0, "txs": 0}
        for a in self._anchoring.values():
            for k, v in a.counters.items():
                total[k] += v
        return total

    def flush_all(self, max_passes: int = 10) -> dict:
        """Rejoue les ancrages en file de TOUS les acteurs, jusqu'à ce que plus rien ne bouge.

        Plusieurs passes sont parfois nécessaires : la contribution du round r+1 attend que le round r soit ancré
        (erreur « réessayable »), qui lui-même attend les contributions du round r, etc."""
        done = rejected = 0
        for _ in range(max_passes):
            progress = 0
            for actor in [*self.clinics, AGGREGATOR]:
                report = self.anchoring(actor).flush()
                progress += report.done + report.rejected
                done += report.done
                rejected += report.rejected
            if progress == 0:
                break
        return {"done": done, "rejected": rejected, "pending": self.pending_count()}

    def pending_count(self) -> int:
        return sum(self.anchoring(a).status()["pending"] for a in [*self.clinics, AGGREGATOR])

    # ------------------------------------------------------------------ round 0
    def start(self) -> RoundTiming:
        t0 = time.perf_counter()
        before = self._counters()
        for c in self.clinics:
            clinic_stats.run(self.ws, c, self.anchoring(c))
        t1 = time.perf_counter()
        federated_scaler.run(self.ws, self.clinics)
        out = init_round0.run(self.ws, self.anchoring(AGGREGATOR))
        t2 = time.perf_counter()
        self.records[0] = out["record"]
        return self._timing(0, t0, t1, t2, before)

    # ------------------------------------------------------------------ un round
    def run_round(self, r: int, attackers: Optional[dict] = None) -> RoundTiming:
        attackers = attackers or {}
        t0 = time.perf_counter()
        before = self._counters()
        for c in self.clinics:
            if c in attackers:
                malicious_train.run(self.ws, c, r, attackers[c], self.anchoring(c))
            else:
                local_train.run(self.ws, c, r, self.anchoring(c))
        t1 = time.perf_counter()
        out = aggregate.run(self.ws, r, self.strategy, self.clinics, self.anchoring(AGGREGATOR))
        t2 = time.perf_counter()
        self.records[r] = out["record"]
        return self._timing(r, t0, t1, t2, before)

    def _timing(self, r: int, t0: float, t1: float, t2: float, before: dict) -> RoundTiming:
        after = self._counters()
        timing = RoundTiming(
            round=r, total_ms=(t2 - t0) * 1000, clinics_ms=(t1 - t0) * 1000, server_ms=(t2 - t1) * 1000,
            anchoring_ms=after["drain_ms"] - before["drain_ms"], wire_bytes=after["wire_bytes"] - before["wire_bytes"],
            txs=after["txs"] - before["txs"])
        self.timings.append(timing)
        return timing

    def run(self, rounds: int, attackers: Optional[dict] = None, attack_from: int = 1) -> list:
        """Round 0 puis les rounds 1..rounds. `attackers` : {clinique: facteur}, actifs à partir de `attack_from`."""
        self.start()
        for r in range(1, rounds + 1):
            self.run_round(r, attackers if r >= attack_from else None)
        return self.timings

    # ------------------------------------------------------------------ résultats
    def final_record(self) -> dict:
        return self.records[max(self.records)]
