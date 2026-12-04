"""Registre LOCAL hash-chaîné : le moteur « sans infrastructure » demandé par le sujet (§7).

C'est une vraie chaîne de blocs, simplifiée : un fichier JSON Lines où chaque ligne est un bloc

    {"number", "previousHash", "timestamp", "txId", "caller", "function", "args", "writes", "hash"}

* `hash` = SHA-256 du contenu du bloc (canonique) ; `previousHash` = `hash` du bloc précédent.
  Modifier un seul octet d'un ancien bloc casse toute la suite : `verify_chain()` le détecte.
* Le contrat exécuté est `FedTraceContract` (le miroir exact du chaincode Fabric) : les mêmes
  règles s'appliquent, qui que soit le moteur.
* Une écriture refusée par le contrat ne laisse AUCUNE trace dans la chaîne (comme sous Fabric).
* Écritures sérialisées par un verrou de fichier : plusieurs processus peuvent ancrer en même temps.
* Simulation de panne : la présence du fichier `DOWN` à côté de la chaîne rend le registre injoignable.

Ce que ce moteur ne fait PAS (et que Fabric fait) : il n'a qu'un seul « nœud », donc quelqu'un qui
possède le fichier peut le réécrire entièrement en recalculant tous les hachages. L'identité de
l'appelant y est déclarée, non authentifiée (les signatures Ed25519 des contributions compensent en
partie). La preuve qu'il fournit est donc une preuve d'INTÉGRITÉ et de COHÉRENCE, pas de confiance
répartie : c'est la raison d'être de la plateforme Fabric (identités X.509, endossement par 3
organisations sur 4, ordonnancement Raft).
"""
from __future__ import annotations

import bisect
import json
import os
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

from anchoring.backend import Receipt
from anchoring.contract import FedTraceContract
from anchoring.errors import ContractError, LedgerUnavailable
from anchoring.filelock import FileLock
from common.fingerprint import fingerprint, sha256_hex

GENESIS_HASH = "0" * 64
CONTRACT = FedTraceContract()


class LedgerCorrupted(LedgerUnavailable):
    """La chaîne ne se vérifie plus (bloc modifié, supprimé, mal chaîné) : le registre n'est plus digne de confiance."""


def utc_now_iso() -> str:
    now = datetime.now(timezone.utc)
    return now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z"


def block_hash(block: dict) -> str:
    body = {k: v for k, v in block.items() if k != "hash"}
    return fingerprint(body)


def derive_tx_id(number: int, previous_hash: str, caller: str, function: str, args: list) -> str:
    """Identifiant de transaction = empreinte de (rang, bloc précédent, appelant, fonction, arguments).

    Il est donc VÉRIFIABLE à partir du contenu du bloc, et il dépend de toute la chaîne qui précède : réécrire un bloc
    change son identifiant et ceux de TOUS les blocs suivants. Or chaque acteur a gardé, de son côté, l'identifiant
    que le registre lui a confirmé (voir anchoring/crosscheck.py) : une chaîne entièrement recalculée ne concorde plus."""
    return sha256_hex(f"{number}|{previous_hash}|{caller}|{function}|{json.dumps([str(a) for a in args], ensure_ascii=False)}".encode("utf-8"))


@dataclass
class ChainReport:
    ok: bool
    height: int
    head: str
    errors: list
    first_bad_block: Optional[int] = None


class _LocalStub:
    """Ce que le contrat voit : l'état VALIDÉ (comme sous Fabric, on ne lit pas ses propres écritures
    de la transaction en cours), les écritures sont mises de côté jusqu'à la validation du bloc."""

    def __init__(self, ledger: "LocalLedger", msp: str, tx_id: str, tx_time: str):
        self._ledger = ledger
        self._msp = msp
        self._tx_id = tx_id
        self._tx_time = tx_time
        self.writes: dict = {}

    def get_state(self, key: str):
        return self._ledger._state.get(key)

    def put_state(self, key: str, value: str) -> None:
        self.writes[key] = value

    def get_state_by_range(self, start: str, end: str) -> list:
        keys = self._ledger._sorted_keys
        lo, hi = bisect.bisect_left(keys, start), bisect.bisect_left(keys, end)
        return [(k, self._ledger._state[k]) for k in keys[lo:hi]]

    def get_history(self, key: str) -> list:
        return list(self._ledger._history.get(key, []))

    def tx_id(self) -> str:
        return self._tx_id

    def tx_time(self) -> str:
        return self._tx_time

    def caller_msp(self) -> str:
        return self._msp


class LocalLedger:
    name = "local"

    def __init__(self, path, clock: Callable[[], str] = utc_now_iso, fsync: bool = True):
        self.path = Path(path)
        self.lock_path = self.path.with_name(self.path.name + ".lock")
        self.down_path = self.path.parent / "DOWN"
        self._clock = clock
        self._fsync = fsync
        self._mutex = threading.RLock()
        self._reset()

    # ------------------------------------------------------------------ état interne
    def _reset(self) -> None:
        self._state: dict = {}
        self._sorted_keys: list = []
        self._history: dict = {}
        self._height = 0
        self._last_hash = GENESIS_HASH
        self._offset = 0
        self._partial = False

    def _apply(self, block: dict) -> None:
        for key, value in block["writes"]:
            if key not in self._state:
                bisect.insort(self._sorted_keys, key)
            self._state[key] = value
            self._history.setdefault(key, []).append(
                {"txId": block["txId"], "timestamp": block["timestamp"], "isDelete": False, "value": value})
        self._height = block["number"] + 1
        self._last_hash = block["hash"]

    def _sync(self) -> None:
        """Lit les blocs ajoutés depuis la dernière lecture (par n'importe quel processus) et les vérifie."""
        size = self.path.stat().st_size if self.path.exists() else 0
        if size < self._offset:          # fichier remplacé ou tronqué : on repart de zéro
            self._reset()
        if size == self._offset:
            return
        with open(self.path, "rb") as f:
            f.seek(self._offset)
            data = f.read()
        self._partial = not data.endswith(b"\n")
        # le dernier élément est soit vide (après le « \n » final), soit une ligne incomplète
        # (écriture interrompue) : dans les deux cas on l'ignore
        lines = data.split(b"\n")[:-1]
        consumed = 0
        try:
            for raw in lines:
                consumed += len(raw) + 1
                if not raw.strip():
                    continue
                try:
                    block = json.loads(raw)
                except ValueError:
                    raise LedgerCorrupted(f"bloc illisible à la position {self._offset + consumed}")
                if block.get("number") != self._height or block.get("previousHash") != self._last_hash:
                    raise LedgerCorrupted(f"bloc {block.get('number')} mal chaîné (attendu : bloc {self._height})")
                if block_hash(block) != block.get("hash"):
                    raise LedgerCorrupted(f"bloc {block['number']} modifié : son empreinte ne correspond plus à son contenu")
                if block.get("txId") != derive_tx_id(block["number"], block["previousHash"], block["caller"], block["function"], block["args"]):
                    raise LedgerCorrupted(f"bloc {block['number']} réécrit : son identifiant de transaction ne correspond plus à son contenu")
                self._apply(block)
        except LedgerCorrupted:
            self._reset()          # état à moitié appliqué : on l'oublie, la lecture suivante refera le même diagnostic
            raise
        self._offset += consumed

    # ------------------------------------------------------------------ panne simulée
    def is_down(self) -> bool:
        return self.down_path.exists()

    def set_down(self, down: bool) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if down:
            self.down_path.write_text("registre arrete (simulation)", encoding="utf-8")
        elif self.down_path.exists():
            self.down_path.unlink()

    def _check_up(self) -> None:
        if self.is_down():
            raise LedgerUnavailable("registre arrêté (indisponible)")

    # ------------------------------------------------------------------ transactions et lectures
    def submit(self, msp: str, fn: str, args: list) -> Receipt:
        started = time.perf_counter()
        self._check_up()
        wire = sum(len(str(a).encode("utf-8")) for a in args) + len(fn)
        with self._mutex, FileLock(self.lock_path):
            self._sync()
            number = self._height
            tx_id = derive_tx_id(number, self._last_hash, msp, fn, args)
            stub = _LocalStub(self, msp, tx_id, self._clock())
            value = CONTRACT.invoke(stub, fn, args)          # peut lever ContractError : rien n'est écrit
            if not stub.writes:                              # lecture seule ou déjà ancré : pas de bloc
                return Receipt(value, tx_id, None, (time.perf_counter() - started) * 1000, wire)
            block = {"number": number, "previousHash": self._last_hash, "timestamp": stub.tx_time(), "txId": tx_id,
                     "caller": msp, "function": fn, "args": [str(a) for a in args],
                     "writes": [[k, v] for k, v in stub.writes.items()]}
            block["hash"] = block_hash(block)
            self._append(block)
            return Receipt(value, tx_id, number, (time.perf_counter() - started) * 1000, wire)

    def _append(self, block: dict) -> None:
        line = (json.dumps(block, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self._partial:                                    # on coupe une écriture interrompue avant d'ajouter
            with open(self.path, "r+b") as f:
                f.truncate(self._offset)
            self._partial = False
        with open(self.path, "ab") as f:
            f.write(line)
            f.flush()
            if self._fsync:
                os.fsync(f.fileno())                         # durabilité : aucun ancrage perdu en cas de coupure
        self._apply(block)
        self._offset += len(line)

    def evaluate(self, msp: str, fn: str, args: list) -> str:
        self._check_up()
        with self._mutex:
            size = self.path.stat().st_size if self.path.exists() else 0
            if size != self._offset:
                with FileLock(self.lock_path):
                    self._sync()
            stub = _LocalStub(self, msp, "query", self._clock())
            return CONTRACT.invoke(stub, fn, args)

    # ------------------------------------------------------------------ audit de la chaîne
    def verify_chain(self) -> ChainReport:
        """Relit TOUTE la chaîne depuis le fichier et vérifie chaque bloc (contenu, chaînage, numérotation)."""
        errors: list = []
        height, last = 0, GENESIS_HASH
        first_bad = None
        if self.path.exists():
            with open(self.path, "rb") as f:
                for raw in f:
                    if not raw.strip():
                        continue
                    try:
                        block = json.loads(raw)
                    except ValueError:
                        errors.append(f"bloc {height} : ligne illisible")
                        first_bad = height if first_bad is None else first_bad
                        break
                    if block.get("number") != height:
                        errors.append(f"bloc {block.get('number')} : numéro inattendu (attendu {height})")
                        first_bad = height if first_bad is None else first_bad
                    if block.get("previousHash") != last:
                        errors.append(f"bloc {block.get('number')} : ne se rattache pas au bloc précédent")
                        first_bad = block.get("number") if first_bad is None else first_bad
                    if block_hash(block) != block.get("hash"):
                        errors.append(f"bloc {block.get('number')} : contenu modifié (empreinte différente)")
                        first_bad = block.get("number") if first_bad is None else first_bad
                    elif block.get("txId") != derive_tx_id(block.get("number"), block.get("previousHash"), block.get("caller"),
                                                           block.get("function"), block.get("args", [])):
                        errors.append(f"bloc {block.get('number')} : identifiant de transaction incohérent avec le contenu (bloc réécrit ?)")
                        first_bad = block.get("number") if first_bad is None else first_bad
                    last = block.get("hash", "")
                    height += 1
        return ChainReport(ok=not errors, height=height, head=last, errors=errors, first_bad_block=first_bad)

    def height(self) -> int:
        with self._mutex:
            if self.path.exists():
                self._sync()
            return self._height

    def head(self) -> str:
        with self._mutex:
            if self.path.exists():
                self._sync()
            return self._last_hash

    def blocks(self) -> list:
        """Tous les blocs (lecture brute du fichier), du plus ancien au plus récent."""
        if not self.path.exists():
            return []
        with open(self.path, "rb") as f:
            return [json.loads(raw) for raw in f if raw.strip()]

    def size_bytes(self) -> int:
        return self.path.stat().st_size if self.path.exists() else 0
