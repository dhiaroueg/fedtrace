"""Moteur de registre « Hyperledger Fabric » : parle à la passerelle Node (fabric/gateway/server.js) en HTTP/JSON.

Même interface que le registre local (`submit` / `evaluate`), mêmes erreurs :

    passerelle 200                           -> Receipt (transaction validée dans un bloc)
    passerelle 409 {code: "E_..."}           -> ContractError (le chaincode a refusé : règle violée ou condition pas prête)
    passerelle 503 / réseau injoignable      -> LedgerUnavailable (la demande reste en file d'attente et sera rejouée)
    passerelle 403 / 400                     -> ContractError (identité non autorisée / argument mal formé)

Aucune dépendance (bibliothèque standard). L'adresse de la passerelle vient de $FEDTRACE_GATEWAY
(défaut http://127.0.0.1:8088).
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from typing import Optional

from anchoring.backend import Receipt
from anchoring.errors import E_BAD_ARGUMENT, E_UNAUTHORIZED, ContractError, LedgerUnavailable


class FabricGatewayBackend:
    name = "fabric"

    def __init__(self, url: str = "http://127.0.0.1:8088", submit_timeout: float = 120.0, evaluate_timeout: float = 30.0):
        self.url = url.rstrip("/")
        self.submit_timeout = submit_timeout
        self.evaluate_timeout = evaluate_timeout

    # ------------------------------------------------------------------ HTTP
    def _post(self, path: str, body: dict, timeout: float) -> dict:
        data = json.dumps(body).encode("utf-8")
        request = urllib.request.Request(self.url + path, data=data, headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as http_error:
            try:
                payload = json.loads(http_error.read().decode("utf-8"))
                error = payload.get("error", {})
            except (ValueError, AttributeError):
                error = {}
            code, message = error.get("code", f"HTTP_{http_error.code}"), error.get("message", http_error.reason)
            if http_error.code == 409 or code.startswith("E_"):
                raise ContractError(code, message) from None
            if http_error.code == 403:
                raise ContractError(E_UNAUTHORIZED, message) from None
            if http_error.code in (400, 413):
                raise ContractError(E_BAD_ARGUMENT, message) from None
            raise LedgerUnavailable(f"réseau Fabric : {code} : {message}") from None
        except (urllib.error.URLError, ConnectionError, TimeoutError, OSError) as exc:
            raise LedgerUnavailable(f"passerelle Fabric injoignable ({self.url}) : {exc}") from None

    # ------------------------------------------------------------------ interface commune
    def submit(self, msp: str, fn: str, args: list) -> Receipt:
        started = time.perf_counter()
        wire = sum(len(str(a).encode("utf-8")) for a in args) + len(fn)
        out = self._post("/submit", {"msp": msp, "fn": fn, "args": [str(a) for a in args]}, self.submit_timeout)
        return Receipt(out["value"], out.get("txId") or "", out.get("blockNumber"), (time.perf_counter() - started) * 1000, wire)

    def evaluate(self, msp: str, fn: str, args: list) -> str:
        return self._post("/evaluate", {"msp": msp, "fn": fn, "args": [str(a) for a in args]}, self.evaluate_timeout)["value"]

    # ------------------------------------------------------------------ outils
    def health(self) -> Optional[dict]:
        try:
            with urllib.request.urlopen(self.url + "/health", timeout=5) as response:
                return json.loads(response.read().decode("utf-8"))
        except (urllib.error.URLError, OSError, ValueError):
            return None
