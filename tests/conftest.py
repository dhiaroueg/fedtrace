"""Fixtures communes : chaque test travaille dans un dossier temporaire (données copiées, clés et registre à lui)."""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services.federation import Federation  # noqa: E402
from services.scenarios import isolated_workspace  # noqa: E402


@pytest.fixture
def ws(tmp_path):
    """Espace de travail isolé (copie des CSV ; outbox, clés et registre créés dans tmp_path)."""
    return isolated_workspace(tmp_path)


@pytest.fixture
def fed(ws):
    """Fédération de configuration C (registre local), pas encore démarrée."""
    return Federation(ws, config="C", strategy="robust")


@pytest.fixture
def done(ws):
    """Fédération C terminée : 5 rounds honnêtes."""
    f = Federation(ws, config="C", strategy="robust")
    f.run(5)
    f.flush_all()
    return f
