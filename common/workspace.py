"""Organisation des dossiers d'une exécution FedTrace.

Tout ce qui est produit PENDANT une fédération (modèles, mises à jour, explications,
registre local, files d'ancrage) vit dans l'« outbox » : c'est le stockage HORS CHAÎNE
du projet. Les cliniques et le serveur ne communiquent que par ces fichiers
(ils jouent le rôle du réseau) ; le registre, lui, ne contient que des empreintes.

Un `Workspace` regroupe les chemins d'une exécution. Les tests, la console et les
mesures en créent un par exécution (dossier temporaire) ; les scripts en ligne de
commande utilisent celui par défaut : `outbox/` à la racine du projet.

Variables d'environnement reconnues (toutes facultatives) :
    FEDTRACE_DATA        dossier des données       (défaut : data/)
    FEDTRACE_OUTBOX      dossier des résultats     (défaut : outbox/)
    FEDTRACE_FEDERATION  identifiant de fédération (défaut : fedtrace-ra)
"""
from __future__ import annotations

import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CLINICS = ["clinic_1", "clinic_2", "clinic_3"]
AGGREGATOR = "aggregator"
DEFAULT_FEDERATION = "fedtrace-ra"

_FED_RE = re.compile(r"^[A-Za-z0-9_.-]{1,40}$")


def display_path(path) -> str:
    """Chemin lisible : relatif à la racine du projet quand c'est possible (affichage seulement)."""
    path = Path(path)
    try:
        return path.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return str(path)


def check_federation_id(value: str) -> str:
    """Un identifiant de fédération sert de préfixe de clé dans le registre : pas de « : »."""
    if not _FED_RE.match(value or ""):
        raise ValueError(f"Identifiant de fédération invalide : {value!r} (1 à 40 caractères A-Z a-z 0-9 _ . -)")
    return value


@dataclass(frozen=True)
class Workspace:
    data_dir: Path = ROOT / "data"
    outbox: Path = ROOT / "outbox"
    federation: str = DEFAULT_FEDERATION

    # ------------------------------------------------------------ construction
    @classmethod
    def default(cls) -> "Workspace":
        return cls(
            data_dir=Path(os.environ.get("FEDTRACE_DATA", ROOT / "data")),
            outbox=Path(os.environ.get("FEDTRACE_OUTBOX", ROOT / "outbox")),
            federation=check_federation_id(os.environ.get("FEDTRACE_FEDERATION", DEFAULT_FEDERATION)),
        )

    def with_outbox(self, outbox) -> "Workspace":
        return Workspace(self.data_dir, Path(outbox), self.federation)

    def with_federation(self, federation: str) -> "Workspace":
        return Workspace(self.data_dir, self.outbox, check_federation_id(federation))

    # ------------------------------------------------------------ données (privées à chaque clinique)
    def train_csv(self, clinic_id: str) -> Path:
        return self.data_dir / clinic_id / "train.csv"

    @property
    def val_csv(self) -> Path:
        return self.data_dir / "server" / "val.csv"

    @property
    def test_csv(self) -> Path:
        return self.data_dir / "server" / "test.csv"

    def secret_key_path(self, clinic_id: str) -> Path:
        """Clé HMAC de pseudonymisation de la clinique (ne quitte jamais la clinique)."""
        return self.data_dir / clinic_id / "secret.key"

    def signing_key_path(self, clinic_id: str) -> Path:
        """Clé privée Ed25519 de signature des contributions (ne quitte jamais la clinique)."""
        return self.data_dir / clinic_id / "signing_key.pem"

    # ------------------------------------------------------------ outbox : côté serveur
    @property
    def server_dir(self) -> Path:
        return self.outbox / "server"

    @property
    def scaler_path(self) -> Path:
        return self.server_dir / "scaler.json"

    @property
    def models_dir(self) -> Path:
        return self.server_dir / "models"

    @property
    def rounds_dir(self) -> Path:
        return self.server_dir / "rounds"

    def model_path(self, round_no: int) -> Path:
        return self.models_dir / f"round_{round_no}.json"

    def round_path(self, round_no: int) -> Path:
        return self.rounds_dir / f"round_{round_no}.json"

    # ------------------------------------------------------------ outbox : côté clinique
    def clinic_dir(self, clinic_id: str) -> Path:
        return self.outbox / clinic_id

    def stats_path(self, clinic_id: str) -> Path:
        return self.clinic_dir(clinic_id) / "stats.json"

    def update_path(self, clinic_id: str, round_no: int) -> Path:
        return self.clinic_dir(clinic_id) / f"round_{round_no}" / "update.json"

    def decisions_dir(self, clinic_id: str) -> Path:
        return self.clinic_dir(clinic_id) / "decisions"

    # ------------------------------------------------------------ registre et files d'ancrage
    @property
    def ledger_dir(self) -> Path:
        return self.outbox / "ledger"

    @property
    def ledger_path(self) -> Path:
        return self.ledger_dir / "chain.jsonl"

    def queue_path(self, actor: str) -> Path:
        """File d'attente d'ancrage d'un acteur (SQLite) : ce qui n'a pas encore pu être écrit."""
        return self.outbox / actor / "anchor_queue.db"

    @property
    def federation_file(self) -> Path:
        return self.outbox / "federation.json"

    # ------------------------------------------------------------ utilitaires
    def reset(self) -> None:
        """Efface les résultats d'une exécution (jamais les données)."""
        if self.outbox.exists():
            shutil.rmtree(self.outbox)

    def latest_round(self) -> int | None:
        rounds = [int(p.stem.split("_")[1]) for p in self.rounds_dir.glob("round_*.json")]
        return max(rounds) if rounds else None
