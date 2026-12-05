"""Les scripts en ligne de commande, lancés comme un utilisateur le ferait (processus séparés), dans un espace isolé."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.golden_check import assert_matches_reference

ROOT = Path(__file__).resolve().parent.parent
GOLDEN = json.loads((Path(__file__).parent / "golden.json").read_text(encoding="utf-8"))


@pytest.fixture
def space(tmp_path):
    data = tmp_path / "data"
    for src in (ROOT / "data").rglob("*.csv"):
        dst = data / src.relative_to(ROOT / "data")
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
    env = dict(os.environ, FEDTRACE_DATA=str(data), FEDTRACE_OUTBOX=str(tmp_path / "outbox"), PYTHONPATH=str(ROOT))
    env.pop("FEDTRACE_LEDGER", None)
    env.pop("FEDTRACE_CONFIG", None)
    return tmp_path, env


def run(env, *args, check=True, cwd=ROOT):
    p = subprocess.run([sys.executable, *args], cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if check:
        assert p.returncode == 0, f"{args}\n{p.stdout}\n{p.stderr}"
    return p


def test_run_federation_in_separate_processes_matches_the_reference(space):
    tmp, env = space
    p = run(env, "run_federation.py", "--rounds", "2", "--data", env["FEDTRACE_DATA"], "--outbox", env["FEDTRACE_OUTBOX"])
    out_model = Path(env["FEDTRACE_OUTBOX"]) / "server" / "models" / "round_2.json"
    exact = assert_matches_reference(2, json.loads((Path(env["FEDTRACE_OUTBOX"]) / "server" / "rounds" / "round_2.json").read_text(encoding="utf-8"))["model_hash"], out_model)
    if exact:                                                    # même plateforme que la référence : l'empreinte est affichée
        assert GOLDEN["rounds"]["2"]["model_hash"] in p.stdout.replace("\n", "") or GOLDEN["rounds"]["2"]["model_hash"][:12] in p.stdout
    assert "chaine integre" in p.stdout and "15 blocs" in p.stdout          # 3 cles + 9 contributions + 3 rounds
    outbox = Path(env["FEDTRACE_OUTBOX"])
    assert (outbox / "server" / "models" / "round_2.json").exists() and (outbox / "ledger" / "chain.jsonl").exists()


@pytest.mark.parametrize("config", ["A", "B", "C"])
def test_run_federation_in_process_all_configs(space, config):
    tmp, env = space
    p = run(env, "run_federation.py", "--rounds", "2", "--in-process", "--config", config,
            "--data", env["FEDTRACE_DATA"], "--outbox", env["FEDTRACE_OUTBOX"])
    rec = json.loads((Path(env["FEDTRACE_OUTBOX"]) / "server" / "rounds" / "round_2.json").read_text(encoding="utf-8"))
    assert rec["model_hash"][:12] in p.stdout                    # l'empreinte affichée est bien celle du round
    assert_matches_reference(2, rec["model_hash"], Path(env["FEDTRACE_OUTBOX"]) / "server" / "models" / "round_2.json")
    assert ("Registre (local)" in p.stdout) == (config != "A")


def test_full_cli_workflow_diagnose_verify_validate_tamper_outage(space):
    tmp, env = space
    run(env, "run_federation.py", "--rounds", "3", "--in-process", "--data", env["FEDTRACE_DATA"], "--outbox", env["FEDTRACE_OUTBOX"])
    out = run(env, "-m", "clinic.diagnose", "--clinic", "clinic_1", "--row", "5").stdout
    assert "PORTE DE CERTIFICATION (ledger) : OK" in out and "Ancrage       : done" in out
    did = next(line.split()[2] for line in out.splitlines() if line.startswith("Decision"))
    v = run(env, "-m", "common.verify", "--decision", did).stdout
    assert "DECISION VERIFIEE" in v and "[ANOMALIE]" not in v
    assert "Provenance" in v and "round  0" in v

    # le médecin valide : statut ancré
    assert "validated : done" in run(env, "-m", "clinic.validate", "--clinic", "clinic_1", "--decision", did, "--status", "validated").stdout
    assert run(env, "-m", "clinic.validate", "--clinic", "clinic_2", "--decision", did, "--status", "rejected", check=False).returncode == 1

    # falsification de l'explication : code de sortie 1
    expl = Path(env["FEDTRACE_OUTBOX"]) / "clinic_1" / "decisions" / did / "explanation.json"
    saved = expl.read_text(encoding="utf-8")
    data = json.loads(saved)
    data["contributions"][0]["contribution"] += 1
    expl.write_text(json.dumps(data), encoding="utf-8")
    bad = run(env, "-m", "common.verify", "--decision", did, check=False)
    assert bad.returncode == 1 and "FALSIFI" in bad.stdout and "ANOMALIE DETECTEE" in bad.stdout
    expl.write_text(saved, encoding="utf-8")

    # panne du registre : diagnostic refusé, validation en file, puis rejeu
    run(env, "-m", "anchoring.ctl", "down")
    refused = run(env, "-m", "clinic.diagnose", "--clinic", "clinic_1", "--row", "6", check=False)
    assert refused.returncode == 1 and "REFUS" in refused.stdout and "Aucun diagnostic" in refused.stdout
    run(env, "-m", "anchoring.ctl", "up")
    assert "0 encore en attente" in run(env, "-m", "anchoring.ctl", "flush").stdout
    status = run(env, "-m", "anchoring.ctl", "status").stdout
    assert "chaine : integre" in status and "en service" in status
    assert "CHAINE INTEGRE" in run(env, "-m", "anchoring.ctl", "verify").stdout


def test_ledger_tampering_is_reported_by_ctl_verify(space):
    tmp, env = space
    run(env, "run_federation.py", "--rounds", "2", "--in-process", "--data", env["FEDTRACE_DATA"], "--outbox", env["FEDTRACE_OUTBOX"])
    chain = Path(env["FEDTRACE_OUTBOX"]) / "ledger" / "chain.jsonl"
    rows = chain.read_bytes().splitlines()
    block = json.loads(rows[5])
    block["args"][-1] += " "
    rows[5] = json.dumps(block, sort_keys=True, separators=(",", ":")).encode()
    chain.write_bytes(b"\n".join(rows) + b"\n")
    p = run(env, "-m", "anchoring.ctl", "verify", check=False)
    assert p.returncode == 1 and "ALTEREE" in p.stdout


def test_output_never_crashes_on_a_narrow_console_encoding(space):
    """Windows : console en cp1252 / ASCII. Aucun caractère non affichable ne doit faire planter un script."""
    tmp, env = space
    run(env, "run_federation.py", "--rounds", "1", "--in-process", "--data", env["FEDTRACE_DATA"], "--outbox", env["FEDTRACE_OUTBOX"])
    narrow = dict(env, PYTHONIOENCODING="ascii", PYTHONUTF8="0")
    out = run(narrow, "-m", "clinic.diagnose", "--clinic", "clinic_1", "--row", "5").stdout
    did = next(line.split()[2] for line in out.splitlines() if line.startswith("Decision"))
    assert run(narrow, "-m", "common.verify", "--decision", did).returncode == 0
    assert run(narrow, "-m", "anchoring.ctl", "status").returncode == 0


def test_run_scenarios_cli(tmp_path):
    env = dict(os.environ, PYTHONPATH=str(ROOT))
    out_json = tmp_path / "scenarios.json"
    p = run(env, "run_scenarios.py", "--only", "nominal", "falsified_explanation", "--json", str(out_json))
    assert "2/2 scenarios reussis" in p.stdout
    raw = out_json.read_text(encoding="utf-8")
    data = json.loads(raw)
    assert [d["id"] for d in data] == ["nominal", "falsified_explanation"] and all(d["passed"] for d in data)
    # le compte rendu est publiable : ni objets internes, ni chemins de la machine, ni représentations d'objets
    assert all("data" not in d for d in data)
    assert str(ROOT) not in raw and "PosixPath" not in raw and " object at 0x" not in raw


def test_run_attack_cli(space):
    tmp, env = space
    p = run(env, "run_attack.py", "--rounds", "5", "--start", "3", "--data", env["FEDTRACE_DATA"], "--results", str(tmp / "results"))
    assert "Preuve d'exclusion" in p.stdout and "clinic_3 : distance" in p.stdout
    assert (tmp / "results" / "attack_robust" / "ledger" / "chain.jsonl").exists()
    assert (tmp / "results" / "attack_fedavg" / "server" / "rounds" / "round_5.json").exists()
    assert "FEDAVG : precision" in p.stdout


def _git_listing(*args):
    """Liste de fichiers donnee par git, ou None si ce dossier n'est pas un depot Git (archive decompressee, par exemple)."""
    try:
        p = subprocess.run(["git", "ls-files", *args, "--", "data"], cwd=ROOT, capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
    except OSError:
        return None
    return p.stdout.split("\n") if p.returncode == 0 else None


def test_no_secret_material_in_the_repository_data_folder():
    """Les donnees versionnees ne contiennent que des CSV : les cles sont creees a l'execution et ignorees par Git.

    Dans un depot Git, on regarde ce qui serait publie (fichiers suivis + fichiers non ignores) : des cles creees par une
    execution locale (data/<clinique>/signing_key.pem, secret.key) ne comptent pas, car .gitignore les exclut.
    Hors depot Git (archive), le dossier doit etre propre : seulement des CSV."""
    tracked, untracked = _git_listing(), _git_listing("--others", "--exclude-standard")
    if tracked is not None and untracked is not None:
        names = [Path(f).name for f in tracked + untracked if f]
    else:
        names = [p.name for p in (ROOT / "data").rglob("*") if p.is_file()]
    leftovers = [n for n in names if not n.endswith(".csv") and n != "DATA.md"]
    assert leftovers == []
