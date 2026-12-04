"""Agent d'ancrage : l'intermédiaire entre un acteur (clinique ou agrégateur) et le registre.

Il applique le motif « outbox » (boîte d'envoi transactionnelle) :

    1. l'acteur CONFIE une demande d'ancrage à l'agent : elle est écrite dans une file SQLite durable
       (sur disque, avant tout appel au registre) ;
    2. l'agent la TRANSMET au registre ;
    3. elle n'est marquée « faite » qu'après la confirmation du registre.

Conséquences (exigence « Résilience » du sujet : aucune perte d'ancrage) :
    * registre arrêté       -> la demande reste en file ; rejouée au redémarrage, dans l'ordre ;
    * crash de l'acteur     -> la demande est retrouvée dans la file au redémarrage ;
    * même demande rejouée  -> sans effet (clé de déduplication + idempotence du contrat) ;
    * condition pas prête   -> p. ex. « round parent pas encore ancré » : la demande attend et sera retentée ;
    * règle violée pour de bon -> la demande est marquée « refusée » avec le code d'erreur : visible, jamais perdue.

États d'une demande : pending (en attente) · done (ancrée) · rejected (refusée par le contrat) ·
stuck (trop de tentatives sur une condition qui ne se réalise jamais).
"""
from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from anchoring.errors import ContractError, LedgerUnavailable
from anchoring.ledger import Ledger

PENDING, DONE, REJECTED, STUCK = "pending", "done", "rejected", "stuck"
DEFAULT_MAX_ATTEMPTS = 50

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dedup_key TEXT UNIQUE NOT NULL,
    kind TEXT NOT NULL,
    fn TEXT NOT NULL,
    args TEXT NOT NULL,
    status TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    tx_id TEXT,
    block_number INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
)
"""


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


@dataclass(frozen=True)
class Job:
    id: int
    dedup_key: str
    kind: str
    fn: str
    args: list
    status: str
    attempts: int
    last_error: Optional[str]
    tx_id: Optional[str]
    block_number: Optional[int]
    created_at: str
    updated_at: str

    def as_dict(self) -> dict:
        return {"id": self.id, "key": self.dedup_key, "kind": self.kind, "function": self.fn, "status": self.status,
                "attempts": self.attempts, "error": self.last_error, "txId": self.tx_id, "block": self.block_number,
                "createdAt": self.created_at, "updatedAt": self.updated_at}


@dataclass
class DrainReport:
    done: int = 0
    rejected: int = 0
    waiting: int = 0          # conditions pas encore réunies (seront retentées)
    stuck: int = 0
    unavailable: bool = False  # le registre n'a pas répondu : on s'arrête, tout reste en file
    remaining: int = 0
    elapsed_ms: float = 0.0
    wire_bytes: int = 0
    txs: list = field(default_factory=list)


class AnchoringAgent:
    def __init__(self, ledger: Ledger, queue_path, max_attempts: int = DEFAULT_MAX_ATTEMPTS):
        self.ledger = ledger
        self.queue_path = Path(queue_path)
        self.max_attempts = max_attempts
        # compteurs cumulés (mesures) : temps passé à dialoguer avec le registre, octets envoyés, transactions
        self.counters = {"drain_ms": 0.0, "wire_bytes": 0, "txs": 0}
        self.queue_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as con:
            con.execute(SCHEMA)

    # une connexion par opération : sûr avec plusieurs threads (console) et plusieurs processus
    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.queue_path, timeout=30)
        con.row_factory = sqlite3.Row
        return con

    @staticmethod
    def _job(row: sqlite3.Row) -> Job:
        return Job(row["id"], row["dedup_key"], row["kind"], row["fn"], json.loads(row["args"]), row["status"],
                   row["attempts"], row["last_error"], row["tx_id"], row["block_number"], row["created_at"], row["updated_at"])

    # ------------------------------------------------------------------ confier une demande
    def enqueue(self, kind: str, fn: str, args: list, dedup_key: str) -> Job:
        """Écrit la demande dans la file (jamais deux fois la même : `dedup_key`)."""
        now = _now()
        with self._connect() as con:
            con.execute(
                "INSERT OR IGNORE INTO jobs (dedup_key, kind, fn, args, status, created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
                (dedup_key, kind, fn, json.dumps([str(a) for a in args]), PENDING, now, now))
            row = con.execute("SELECT * FROM jobs WHERE dedup_key = ?", (dedup_key,)).fetchone()
        return self._job(row)

    def submit(self, kind: str, fn: str, args: list, dedup_key: str) -> Job:
        """Confie la demande ET tente de la transmettre tout de suite (mode synchrone)."""
        job = self.enqueue(kind, fn, args, dedup_key)
        self.drain()
        return self.get(job.dedup_key)

    # ------------------------------------------------------------------ transmettre
    def drain(self, max_jobs: Optional[int] = None) -> DrainReport:
        """Transmet les demandes en attente, dans l'ordre. S'arrête si le registre ne répond pas."""
        report = DrainReport()
        started = time.perf_counter()
        for job in self.pending():
            if max_jobs is not None and report.done + report.rejected + report.waiting >= max_jobs:
                break
            try:
                tx = self.ledger.call(job.fn, job.args)
            except LedgerUnavailable as e:
                report.unavailable = True
                self._note(job.id, None, f"registre injoignable : {e}", count_attempt=False)
                break
            except ContractError as e:
                if e.retryable:
                    attempts = self._note(job.id, None, f"{e.code}: {e.message}", count_attempt=True)
                    if attempts >= self.max_attempts:
                        self._set_status(job.id, STUCK)
                        report.stuck += 1
                    else:
                        report.waiting += 1
                else:
                    self._set_status(job.id, REJECTED, f"{e.code}: {e.message}")
                    report.rejected += 1
                continue
            self._set_status(job.id, DONE, None, tx.tx_id, tx.block_number)
            report.done += 1
            report.wire_bytes += tx.wire_bytes
            report.txs.append({"key": job.dedup_key, "txId": tx.tx_id, "block": tx.block_number, "ms": round(tx.elapsed_ms, 3)})
        report.remaining = len(self.pending())
        report.elapsed_ms = (time.perf_counter() - started) * 1000
        self.counters["drain_ms"] += report.elapsed_ms
        self.counters["wire_bytes"] += report.wire_bytes
        self.counters["txs"] += report.done
        return report

    def _note(self, job_id: int, tx_id, error: str, count_attempt: bool) -> int:
        with self._connect() as con:
            con.execute("UPDATE jobs SET attempts = attempts + ?, last_error = ?, updated_at = ? WHERE id = ?",
                        (1 if count_attempt else 0, error, _now(), job_id))
            return con.execute("SELECT attempts FROM jobs WHERE id = ?", (job_id,)).fetchone()["attempts"]

    def _set_status(self, job_id: int, status: str, error: Optional[str] = None, tx_id=None, block=None) -> None:
        with self._connect() as con:
            con.execute("UPDATE jobs SET status = ?, last_error = ?, tx_id = ?, block_number = ?, updated_at = ? WHERE id = ?",
                        (status, error, tx_id, block, _now(), job_id))

    # ------------------------------------------------------------------ consulter
    def get(self, dedup_key: str) -> Optional[Job]:
        with self._connect() as con:
            row = con.execute("SELECT * FROM jobs WHERE dedup_key = ?", (dedup_key,)).fetchone()
        return self._job(row) if row else None

    def jobs(self, status: Optional[str] = None) -> list:
        with self._connect() as con:
            if status:
                rows = con.execute("SELECT * FROM jobs WHERE status = ? ORDER BY id", (status,)).fetchall()
            else:
                rows = con.execute("SELECT * FROM jobs ORDER BY id").fetchall()
        return [self._job(r) for r in rows]

    def pending(self) -> list:
        return self.jobs(PENDING)

    def stats(self) -> dict:
        with self._connect() as con:
            rows = con.execute("SELECT status, COUNT(*) AS n FROM jobs GROUP BY status").fetchall()
        counts = {PENDING: 0, DONE: 0, REJECTED: 0, STUCK: 0}
        counts.update({r["status"]: r["n"] for r in rows})
        counts["total"] = sum(counts.values())
        return counts
