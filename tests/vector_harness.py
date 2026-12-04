"""Banc d'essai du contrat : rejoue une suite d'appels sur le contrat Python et enregistre les réponses.

Les MÊMES scénarios (tests/vectors/contract_vectors.json) sont rejoués par le chaincode JavaScript
(fabric/chaincode/test/conformance.test.js) avec un banc équivalent. Conventions communes :

* chaque appel est une transaction numérotée n = 1, 2, 3… (y compris les appels refusés) ;
* identifiant de transaction : « tx0001 », « tx0002 »… ; horodatage : 2026-01-01T00:00:00Z + n secondes ;
* une transaction acceptée applique ses écritures (validées) ; une transaction refusée n'en applique aucune ;
* un appel ne voit jamais ses propres écritures (comme sous Fabric).
"""
from __future__ import annotations

import bisect
import json
from datetime import datetime, timedelta, timezone

from anchoring.contract import FedTraceContract
from anchoring.errors import ContractError

CONTRACT = FedTraceContract()
START = datetime(2026, 1, 1, tzinfo=timezone.utc)


def iso(n: int) -> str:
    t = START + timedelta(seconds=n)
    return t.strftime("%Y-%m-%dT%H:%M:%S.000Z")


class World:
    def __init__(self):
        self.state: dict = {}
        self.keys: list = []
        self.history: dict = {}

    def commit(self, writes: dict, tx_id: str, timestamp: str) -> None:
        for k, v in writes.items():
            if k not in self.state:
                bisect.insort(self.keys, k)
            self.state[k] = v
            self.history.setdefault(k, []).append({"txId": tx_id, "timestamp": timestamp, "isDelete": False, "value": v})


class VectorStub:
    def __init__(self, world: World, msp: str, n: int):
        self._w, self._msp, self._n = world, msp, n
        self.writes: dict = {}

    def get_state(self, key):
        return self._w.state.get(key)

    def put_state(self, key, value):
        self.writes[key] = value

    def get_state_by_range(self, start, end):
        lo, hi = bisect.bisect_left(self._w.keys, start), bisect.bisect_left(self._w.keys, end)
        return [(k, self._w.state[k]) for k in self._w.keys[lo:hi]]

    def get_history(self, key):
        return list(self._w.history.get(key, []))

    def tx_id(self):
        return f"tx{self._n:04d}"

    def tx_time(self):
        return iso(self._n)

    def caller_msp(self):
        return self._msp


def run_steps(steps: list) -> tuple:
    """Rejoue les étapes. Retourne (résultats, état final)."""
    world = World()
    results = []
    for n, step in enumerate(steps, start=1):
        stub = VectorStub(world, step["caller"], n)
        try:
            value = CONTRACT.invoke(stub, step["fn"], step["args"])
            world.commit(stub.writes, stub.tx_id(), stub.tx_time())
            results.append({"ok": True, "result": json.loads(value)})
        except ContractError as e:
            results.append({"ok": False, "code": e.code})
    return results, {k: json.loads(v) for k, v in world.state.items()}
