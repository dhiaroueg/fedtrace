"""Le pipeline fédéré ancré, de bout en bout : résultats identiques à ceux du projet de départ (empreintes de
référence), l'ancrage ne change jamais le modèle, et rien de sensible n'atteint le registre."""
import json
import re
from pathlib import Path

import pytest

from anchoring.ledger import Ledger
from clinic import local_train
from common.fingerprint import fingerprint
from common.model import load_model
from server import aggregate
from services.federation import Federation
from tests.golden_check import assert_matches_reference

GOLDEN = json.loads((Path(__file__).parent / "golden.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def reference_run(tmp_path_factory):
    """Une fédération de 10 rounds (configuration C, robust), partagée par les tests en lecture seule."""
    from services.scenarios import isolated_workspace
    ws = isolated_workspace(tmp_path_factory.mktemp("ref"))
    fed = Federation(ws, config="C", strategy="robust")
    fed.run(10)
    fed.flush_all()
    return ws, fed


def test_results_are_identical_to_the_original_project(reference_run):
    """Régression : mêmes agrégats, même scaler, mêmes 11 modèles, mêmes métriques que le code de départ
    (avant ajout de l'ancrage) : fusionner n'a rien changé au calcul."""
    ws, fed = reference_run
    scaler = json.loads(ws.scaler_path.read_text(encoding="utf-8"))
    assert fingerprint(scaler) == GOLDEN["scaler_hash"]
    for clinic, expected in GOLDEN["stats_hash"].items():
        assert fingerprint(json.loads(ws.stats_path(clinic).read_text(encoding="utf-8"))) == expected
    for r in range(11):
        want = GOLDEN["rounds"][str(r)]
        rec = fed.records[r]
        assert_matches_reference(r, rec["model_hash"], ws.model_path(r))
        assert round(rec["metrics"]["accuracy"], 6) == want["accuracy"]
        assert round(rec["metrics"]["log_loss"], 6) == want["log_loss"]
        assert round(rec["metrics"]["f1_macro"], 6) == want["f1"]


def test_model_file_matches_its_round_record(reference_run):
    ws, fed = reference_run
    for r in range(11):
        _, _, file_hash = load_model(ws.model_path(r))
        assert file_hash == fed.records[r]["model_hash"] == json.loads(ws.round_path(r).read_text(encoding="utf-8"))["model_hash"]


def test_every_round_record_is_anchored_with_the_hash_of_its_file(reference_run):
    ws, fed = reference_run
    led = Ledger(fed.backend, ws.federation, "AuditorMSP")
    for r in range(11):
        anchored = led.get_round(r)
        assert anchored["recordHash"] == fingerprint(json.loads(ws.round_path(r).read_text(encoding="utf-8")))
        assert anchored["modelHash"] == fed.records[r]["model_hash"]
        assert anchored["parentRound"] == (None if r == 0 else r - 1)
    summary = led.summary()
    assert (summary["rounds"], summary["contributions"], summary["models"]) == (11, 33, 11)
    assert fed.backend.verify_chain().height == 47                 # 3 clés + 33 contributions + 11 rounds


@pytest.mark.parametrize("config,rounds_anchored,contribs_anchored", [("A", 0, 0), ("B", 4, 0), ("C", 4, 12)])
def test_anchoring_never_changes_the_model(tmp_path, config, rounds_anchored, contribs_anchored):
    """Les trois configurations comparées par le sujet produisent EXACTEMENT les mêmes modèles."""
    from services.scenarios import isolated_workspace
    ws = isolated_workspace(tmp_path)
    fed = Federation(ws, config=config, strategy="robust")
    fed.run(3)
    fed.flush_all() if config != "A" else None
    for r in range(4):
        assert_matches_reference(r, fed.records[r]["model_hash"], ws.model_path(r))
    if config == "A":
        assert fed.backend is None and not ws.ledger_dir.exists()
        return
    s = Ledger(fed.backend, ws.federation, "AuditorMSP").summary()
    assert s["rounds"] == rounds_anchored and s["contributions"] == contribs_anchored


def test_ledger_never_contains_weights_data_or_secrets(reference_run):
    """Exigence de confidentialité : seules des empreintes, des identifiants pseudonymes et des métriques."""
    ws, fed = reference_run
    text = ws.ledger_path.read_text(encoding="utf-8")
    secret = ws.secret_key_path("clinic_1")
    forbidden = ["BEGIN PRIVATE KEY", "Age", "Gender", "Male", "Female", "Anti_CCP", '"W"', '"b":[', "weights", "patient"]
    for needle in forbidden:
        assert needle not in text, needle
    assert not secret.exists() or secret.read_text().strip() not in text
    # chaque écriture est un objet JSON dont les valeurs sont des empreintes, des entiers, des métriques ou des identifiants
    long_numbers = re.findall(r"\d+\.\d{9,}", text)
    assert long_numbers == []                                      # aucun vecteur de poids déguisé en nombres
    assert ws.ledger_path.stat().st_size < 120_000                 # ~47 blocs : quelques dizaines de Ko


def test_wire_volume_per_round_is_small_and_constant(reference_run):
    ws, fed = reference_run
    per_round = [t.wire_bytes for t in fed.timings[1:]]            # rounds 1..10 : 3 contributions + 1 round
    assert max(per_round) - min(per_round) < 200                   # constant (ne dépend pas des poids)
    assert 1500 < per_round[0] < 3500


def test_update_not_starting_from_the_current_model_is_refused(ws, fed):
    fed.start()
    fed.run_round(1)
    local_train.run(ws, "clinic_1", 2, fed.anchoring("clinic_1"))
    p = ws.update_path("clinic_1", 2)
    upd = json.loads(p.read_text(encoding="utf-8"))
    upd["base_model_hash"] = "0" * 64
    p.write_text(json.dumps(upd), encoding="utf-8")
    _, scaler_hash, base_hash = load_model(ws.model_path(1))
    with pytest.raises(ValueError, match="n'est pas partie du modele global courant"):
        aggregate.load_update(ws, "clinic_1", 2, base_hash, scaler_hash)


@pytest.mark.parametrize("field,value,fragment", [
    ("schema", "autre", "schema inattendu"), ("round", 9, "round declare"), ("clinic_id", "clinic_2", "se declare"),
    ("scaler_hash", "1" * 64, "autre scaler"), ("n_samples", 0, "n_samples invalide"), ("n_samples", "12", "n_samples invalide"),
])
def test_incoherent_updates_are_refused(ws, fed, field, value, fragment):
    fed.start()
    local_train.run(ws, "clinic_1", 1, fed.anchoring("clinic_1"))
    p = ws.update_path("clinic_1", 1)
    upd = json.loads(p.read_text(encoding="utf-8"))
    upd[field] = value
    p.write_text(json.dumps(upd), encoding="utf-8")
    _, scaler_hash, base_hash = load_model(ws.model_path(0))
    with pytest.raises(ValueError, match=fragment):
        aggregate.load_update(ws, "clinic_1", 1, base_hash, scaler_hash)


def test_update_with_nan_is_refused(ws, fed):
    fed.start()
    local_train.run(ws, "clinic_1", 1, fed.anchoring("clinic_1"))
    p = ws.update_path("clinic_1", 1)
    text = p.read_text(encoding="utf-8")
    p.write_text(re.sub(r"(\"b\": \[\s*)(-?[0-9.e-]+)", r"\1NaN", text, count=1), encoding="utf-8")
    _, scaler_hash, base_hash = load_model(ws.model_path(0))
    with pytest.raises(ValueError):
        aggregate.load_update(ws, "clinic_1", 1, base_hash, scaler_hash)


def test_clinic_cannot_publish_when_the_ledger_refuses_its_anchoring(ws, fed):
    """Ancrage refusé de façon définitive (autre clé déjà enregistrée sous ce nom) : le paquet n'est PAS envoyé."""
    fed.start()
    # la clé de clinic_1 est déjà au registre (round 0) : on change sa clé locale pour simuler un vol de nom
    ws.signing_key_path("clinic_1").unlink()
    with pytest.raises(SystemExit, match="REFUSE"):
        local_train.run(ws, "clinic_1", 1, fed.anchoring("clinic_1"))
    assert not ws.update_path("clinic_1", 1).exists()


def test_round_is_not_published_if_the_ledger_refuses_it(ws, fed):
    fed.start()
    for c in fed.clinics:
        local_train.run(ws, c, 1, fed.anchoring(c))
    # une contribution supplémentaire ancrée sous le nom d'une 4e clinique -> le round ne la cite pas : omission interdite
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from common import signing
    key = Ed25519PrivateKey.generate()
    fed.backend.submit("Clinic4MSP", "RegisterClinicKey", [signing.public_key_hex(key.public_key())])
    msg = signing.contribution_message(round_no=1, clinic_id="clinic_4", contribution_hash="b" * 64, n_samples=50, privacy="none",
                                       base_model_hash=fed.records[0]["model_hash"], federation=ws.federation)
    fed.backend.submit("Clinic4MSP", "AnchorContribution",
                       [ws.federation, 1, "b" * 64, 50, "none", fed.records[0]["model_hash"], key.sign(msg).hex()])
    with pytest.raises(SystemExit, match="REFUSE"):
        aggregate.run(ws, 1, "robust", fed.clinics, fed.anchoring("aggregator"))
    assert not ws.model_path(1).exists()                       # modèle non publié tant que le round n'est pas ancré