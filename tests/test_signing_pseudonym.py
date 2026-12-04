"""Signatures Ed25519 des contributions et pseudonymes HMAC des patients."""
import os
import stat
import sys

import pytest

from common import signing
from common.pseudonym import case_pseudonym, clinic_secret, pseudonymize
from common.workspace import Workspace


def message(**over):
    base = dict(round_no=3, clinic_id="clinic_1", contribution_hash="a" * 64, n_samples=886, privacy="none",
                base_model_hash="b" * 64, federation="fedtrace-ra")
    base.update(over)
    return signing.contribution_message(**base)


def test_sign_and_verify(tmp_path):
    signer = signing.ClinicSigner("clinic_1", tmp_path / "k.pem")
    sig = signer.sign(message())
    assert len(sig) == 128 and len(signer.public_key_hex) == 88
    assert signing.verify(signer.public_key_hex, message(), sig)


@pytest.mark.parametrize("field,value", [("round_no", 4), ("clinic_id", "clinic_2"), ("contribution_hash", "c" * 64),
                                         ("n_samples", 887), ("privacy", "dp"), ("base_model_hash", "d" * 64),
                                         ("federation", "autre")])
def test_signature_binds_every_field(tmp_path, field, value):
    signer = signing.ClinicSigner("clinic_1", tmp_path / "k.pem")
    sig = signer.sign(message())
    assert not signing.verify(signer.public_key_hex, message(**{field: value}), sig)


def test_other_key_cannot_forge(tmp_path):
    a = signing.ClinicSigner("clinic_1", tmp_path / "a.pem")
    b = signing.ClinicSigner("clinic_2", tmp_path / "b.pem")
    assert not signing.verify(a.public_key_hex, message(), b.sign(message()))


@pytest.mark.parametrize("pub,sig", [("zz", "00"), ("", ""), ("30" * 44, "00" * 64)])
def test_verify_never_raises_on_garbage(pub, sig):
    assert signing.verify(pub, message(), sig) is False


def test_key_is_persistent_and_private(tmp_path):
    path = tmp_path / "sub" / "k.pem"
    first = signing.ClinicSigner("clinic_1", path)
    again = signing.ClinicSigner("clinic_1", path)
    assert first.public_key_hex == again.public_key_hex
    if sys.platform != "win32":
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


def test_pseudonym_is_stable_per_clinic_and_differs_between_clinics(ws):
    a1 = pseudonymize(ws, "clinic_1", "test.csv:5")
    assert a1 == pseudonymize(ws, "clinic_1", "test.csv:5")
    assert a1 != pseudonymize(ws, "clinic_2", "test.csv:5")
    assert a1 != pseudonymize(ws, "clinic_1", "test.csv:6")
    assert a1.startswith("CASE-") and len(a1) == 5 + 16


def test_pseudonym_depends_on_the_secret(tmp_path):
    ws1 = Workspace(data_dir=tmp_path / "d1", outbox=tmp_path / "o1")
    ws2 = Workspace(data_dir=tmp_path / "d2", outbox=tmp_path / "o2")
    assert pseudonymize(ws1, "clinic_1", "p") != pseudonymize(ws2, "clinic_1", "p")
    assert case_pseudonym(b"k" * 32, "p") == case_pseudonym(b"k" * 32, "p")
    assert len(clinic_secret(ws1, "clinic_1")) == 32


def test_pseudonym_does_not_leak_the_identifier(ws):
    p = pseudonymize(ws, "clinic_1", "Jean Dupont 12/03/1970")
    assert "Dupont" not in p and "1970" not in p
