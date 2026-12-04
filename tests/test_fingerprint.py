"""Les empreintes sont la brique dont dépend toute la vérification : elles doivent être déterministes."""
import math

import numpy as np
import pytest

from common.fingerprint import bytes_fingerprint, canonical_json, fingerprint, sha256_hex, tensor_fingerprint


def test_same_content_same_fingerprint_whatever_the_key_order():
    assert fingerprint({"a": 1, "b": [1, 2]}) == fingerprint({"b": [1, 2], "a": 1})


def test_canonical_form_is_compact_sorted_utf8():
    assert canonical_json({"b": 1, "a": "é"}) == '{"a":"é","b":1}'.encode("utf-8")


def test_known_vector():
    # SHA-256 de la forme canonique d'un objet simple : verrouille le format (le chaincode JS doit donner la même)
    assert fingerprint({"a": 1}) == sha256_hex(b'{"a":1}')
    assert bytes_fingerprint(b"abc") == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"


def test_negative_zero_is_normalised():
    assert fingerprint({"x": -0.0}) == fingerprint({"x": 0.0})
    assert fingerprint([[-0.0, 1.5]]) == fingerprint([[0.0, 1.5]])


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
def test_non_finite_numbers_are_refused(bad):
    with pytest.raises(ValueError):
        fingerprint({"x": bad})


def test_a_one_digit_change_changes_the_fingerprint():
    assert fingerprint({"w": [0.1234567]}) != fingerprint({"w": [0.1234568]})


def test_tensor_fingerprint_is_stable_and_sensitive():
    a = {"w": np.arange(12, dtype=np.float64).reshape(3, 4), "b": np.zeros(3)}
    assert tensor_fingerprint(a) == tensor_fingerprint({"b": np.zeros(3), "w": np.arange(12.0).reshape(3, 4)})
    changed = {"w": a["w"].copy(), "b": np.zeros(3)}
    changed["w"][0, 0] += 1e-3
    assert tensor_fingerprint(a) != tensor_fingerprint(changed)
    # la forme compte : même octets, autre forme -> autre empreinte
    assert tensor_fingerprint({"w": np.arange(12.0).reshape(4, 3)}) != tensor_fingerprint({"w": np.arange(12.0).reshape(3, 4)})


def test_tensor_fingerprint_normalises_negative_zero_and_refuses_nan():
    assert tensor_fingerprint({"w": np.array([-0.0, 1.0])}) == tensor_fingerprint({"w": np.array([0.0, 1.0])})
    with pytest.raises(ValueError):
        tensor_fingerprint({"w": np.array([np.nan])})
