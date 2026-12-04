"""Verrou de fichier portable (Windows / Linux / macOS), sans dépendance.

Plusieurs processus (les cliniques et l'agrégateur sont des processus distincts) peuvent écrire
dans le même registre local : le verrou garantit qu'une seule écriture à la fois ajoute un bloc
à la chaîne. Principe : créer un fichier en mode « exclusif » ; tant qu'il existe, les autres attendent.
Un verrou abandonné (processus tué) est considéré périmé après `stale` secondes.
"""
from __future__ import annotations

import os
import time
from pathlib import Path

from anchoring.errors import LedgerUnavailable


class FileLock:
    def __init__(self, path, timeout: float = 20.0, stale: float = 30.0):
        self.path = Path(path)
        self.timeout = timeout
        self.stale = stale
        self._fd = None

    def acquire(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + self.timeout
        delay = 0.002
        while True:
            try:
                self._fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(self._fd, str(os.getpid()).encode("ascii"))
                return
            except FileExistsError:
                try:
                    if time.time() - self.path.stat().st_mtime > self.stale:
                        self.path.unlink()          # verrou abandonné
                        continue
                except FileNotFoundError:
                    continue
                except OSError:
                    pass
                if time.monotonic() > deadline:
                    raise LedgerUnavailable(f"verrou du registre indisponible : {self.path.name}")
                time.sleep(delay)
                delay = min(delay * 1.5, 0.05)

    def release(self) -> None:
        if self._fd is not None:
            try:
                os.close(self._fd)
            finally:
                self._fd = None
                try:
                    self.path.unlink()
                except FileNotFoundError:
                    pass

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *exc):
        self.release()
        return False
