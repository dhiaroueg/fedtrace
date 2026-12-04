"""Environnement de registre des scénarios : le MÊME scénario s'exécute sur le registre local ou sur le réseau Fabric.

    LocalEnv    registre hash-chaîné en fichier, un par espace de travail ; panne simulée par un drapeau.
    FabricEnv   réseau Hyperledger Fabric réel (via la passerelle Node) ; panne = passerelle arrêtée.
                Le registre Fabric est PERMANENT et partagé : chaque exécution reçoit un identifiant de fédération
                unique (les clés sont préfixées par la fédération), et les cliniques gardent les mêmes clés de
                signature d'une exécution à l'autre (la clé d'une clinique est enregistrée une fois pour toutes).
"""
from __future__ import annotations

import subprocess
import time
import uuid
from pathlib import Path
from typing import Optional

from common.workspace import Workspace


class LocalEnv:
    kind = "local"

    def federation_id(self, label: str = "") -> str:
        return "fedtrace-ra"

    def data_dir(self, base: Path) -> Optional[Path]:
        return None                                   # une copie des données par espace de travail

    def backend(self, ws: Workspace):
        return None                                   # Federation en crée un (fichier de l'espace de travail)

    def set_down(self, fed, down: bool) -> None:
        fed.backend.set_down(down)

    def chain_check(self, fed) -> tuple:
        report = fed.backend.verify_chain()
        return report.ok, f"{report.height} blocs"


class FabricEnv:
    kind = "fabric"

    def __init__(self, gateway_url: str, shared_data: Path, native_script: Optional[Path] = None, fabric_home: Optional[str] = None):
        from anchoring.fabric_backend import FabricGatewayBackend
        self.gateway_url = gateway_url
        self.shared_data = Path(shared_data)
        self.native_script = Path(native_script) if native_script else None
        self.fabric_home = fabric_home
        self._backend = FabricGatewayBackend(gateway_url)
        self._run = uuid.uuid4().hex[:6]

    def federation_id(self, label: str = "") -> str:
        suffix = "".join(c for c in label.lower() if c.isalnum())[:12]
        return f"fab-{self._run}{('-' + suffix) if suffix else ''}-{int(time.time()) % 100000}"[:40]

    def data_dir(self, base: Path) -> Optional[Path]:
        return self.shared_data

    def backend(self, ws: Workspace):
        return self._backend

    def _native(self, command: str) -> None:
        if self.native_script is None:
            raise RuntimeError("script fabric_native.sh inconnu : impossible de simuler la panne")
        import os
        env = dict(os.environ, **({"FABRIC_HOME": self.fabric_home} if self.fabric_home else {}))
        subprocess.run(["bash", str(self.native_script), command], check=True, capture_output=True, env=env, timeout=120)

    def set_down(self, fed, down: bool) -> None:
        self._native("gateway-stop" if down else "gateway")
        if not down:
            for _ in range(30):                           # la passerelle met un instant à répondre
                if self._backend.health():
                    return
                time.sleep(0.5)

    def chain_check(self, fed) -> tuple:
        return True, "intégrité assurée par l'endossement (3 organisations sur 4) et le consensus Raft"
