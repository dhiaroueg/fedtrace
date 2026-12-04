"""Le contrat d'ancrage (version Python) : conformité avec les vecteurs partagés, puis règles une à une.

Les vecteurs de tests/vectors/contract_vectors.json sont aussi rejoués par le chaincode JavaScript (npm test) :
mêmes réponses, même état final -> même comportement.
"""
import json
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from anchoring import errors as E
from anchoring.contract import PUBLIC_FUNCTIONS
from anchoring.errors import ContractError
from anchoring.local_ledger import LocalLedger
from common import signing
from tests.vector_harness import run_steps

VECTORS = json.loads((Path(__file__).parent / "vectors" / "contract_vectors.json").read_text(encoding="utf-8"))
FED = "fedtrace-ra"
AGG = "AggregatorMSP"


def H(c: str) -> str:
    return c * 64


# =========================================================================== vecteurs de conformité
@pytest.mark.parametrize("scenario", VECTORS["scenarios"], ids=lambda s: s["name"])
def test_vectors_replay_identically(scenario):
    results, final_state = run_steps(scenario["steps"])
    assert len(results) == len(scenario["steps"])
    for i, (step, got) in enumerate(zip(scenario["steps"], results), start=1):
        assert got == step["expect"], f"appel {i} ({step['fn']}, {step['note']}) : {got} <> {step['expect']}"
        want = step["want"]
        if want in ("ok", "idempotent"):
            assert got["ok"] is True
            result = got["result"]
            assert (isinstance(result, dict) and result.get("idempotent") is True) == (want == "idempotent")
        else:
            assert got == {"ok": False, "code": want}
    assert final_state == scenario["finalState"]


def test_vectors_cover_all_error_codes_and_all_functions():
    codes, fns = set(), set()
    for sc in VECTORS["scenarios"]:
        for st in sc["steps"]:
            fns.add(st["fn"])
            if st["want"] not in ("ok", "idempotent"):
                codes.add(st["want"])
    assert codes == set(E.ALL_CODES), f"codes non couverts : {set(E.ALL_CODES) - codes}"
    assert set(PUBLIC_FUNCTIONS) <= fns, f"fonctions non couvertes : {set(PUBLIC_FUNCTIONS) - fns}"
    assert sum(len(sc["steps"]) for sc in VECTORS["scenarios"]) >= 140


# =========================================================================== règles, une à une
class Net:
    """Un registre local minimal et des clés de signature pour 3 cliniques."""

    def __init__(self, tmp_path):
        self.ledger = LocalLedger(tmp_path / "chain.jsonl")
        self.keys = {i: Ed25519PrivateKey.generate() for i in (1, 2, 3)}

    @staticmethod
    def msp(i):
        return f"Clinic{i}MSP"

    def call(self, who, fn, *args):
        """Retourne le résultat JSON ; lève ContractError si le contrat refuse."""
        return json.loads(self.ledger.submit(who, fn, [str(a) for a in args]).value)

    def code(self, who, fn, *args):
        with pytest.raises(ContractError) as info:
            self.call(who, fn, *args)
        return info.value.code

    def register(self, *ids):
        for i in ids:
            self.call(self.msp(i), "RegisterClinicKey", signing.public_key_hex(self.keys[i].public_key()))

    def sign(self, i, r, h, n=100, privacy="none", base="", fed=FED):
        msg = signing.contribution_message(round_no=r, clinic_id=f"clinic_{i}", contribution_hash=h, n_samples=n,
                                           privacy=privacy, base_model_hash=base, federation=fed)
        return self.keys[i].sign(msg).hex()

    def contribute(self, i, r, h, n=100, base="", privacy="none"):
        return self.call(self.msp(i), "AnchorContribution", FED, r, h, n, privacy, base, self.sign(i, r, h, n, privacy, base))

    @staticmethod
    def payload(r, model, parent=None, accepted=(), rejected=(), contribs=(), **over):
        p = {"round": r, "recordHash": H("e"), "modelHash": model, "scalerHash": H("5"), "strategy": "robust",
             "accepted": list(accepted), "rejected": [{"clinicId": c, "reason": why} for c, why in rejected],
             "contributions": [{"clinicId": c, "contributionHash": h, **({"nSamples": n} if n else {})} for c, h, n in contribs],
             "metrics": {"accuracy": 0.9}}
        if r > 0:
            p["parentRound"], p["parentModelHash"] = r - 1, parent
        p.update(over)
        return json.dumps(p)

    def anchor_round(self, payload):
        return self.call(AGG, "AnchorRound", FED, payload)

    def round0(self, model=H("a")):
        """Round 0 complet : 2 cliniques ont ancré leurs agrégats, le round les cite."""
        self.register(1, 2)
        self.contribute(1, 0, H("1"))
        self.contribute(2, 0, H("2"))
        return self.anchor_round(self.payload(0, model, accepted=["clinic_1", "clinic_2"],
                                              contribs=[("clinic_1", H("1"), 100), ("clinic_2", H("2"), 100)]))


@pytest.fixture
def net(tmp_path):
    return Net(tmp_path)


def test_unknown_function_and_identities(net):
    assert net.code(AGG, "Nope") == E.E_BAD_ARGUMENT
    assert net.code("AuditorMSP", "RegisterClinicKey", "00") == E.E_UNAUTHORIZED
    assert net.code(AGG, "RegisterClinicKey", "00") == E.E_UNAUTHORIZED
    net.register(1)
    assert net.code(AGG, "AnchorContribution", FED, 0, H("1"), 10, "none", "", "00" * 64) == E.E_UNAUTHORIZED
    assert net.code(net.msp(1), "AnchorRound", FED, net.payload(0, H("a"))) == E.E_UNAUTHORIZED
    assert net.code(net.msp(1), "RevokeModel", FED, H("a"), "raison") == E.E_UNAUTHORIZED
    assert net.call("AuditorMSP", "WhoAmI")["role"] == "unknown"
    assert net.call(net.msp(7), "WhoAmI")["clinicId"] == "clinic_7"


def test_clinic_key_registration(net):
    pub = signing.public_key_hex(net.keys[1].public_key())
    first = net.call(net.msp(1), "RegisterClinicKey", pub)
    assert first["clinicId"] == "clinic_1" and "idempotent" not in first
    assert net.call(net.msp(1), "RegisterClinicKey", pub)["idempotent"] is True
    other = signing.public_key_hex(Ed25519PrivateKey.generate().public_key())
    assert net.code(net.msp(1), "RegisterClinicKey", other) == E.E_KEY_CONFLICT
    assert net.code(net.msp(2), "RegisterClinicKey", "zz") == E.E_BAD_ARGUMENT
    assert net.code(net.msp(2), "RegisterClinicKey", "ab" * 44) == E.E_BAD_ARGUMENT       # pas une clé Ed25519 SPKI
    assert net.call("AuditorMSP", "GetClinicKey", "clinic_1")["publicKey"] == pub
    assert net.code("AuditorMSP", "GetClinicKey", "clinic_2") == E.E_NOT_FOUND


def test_contribution_must_be_signed_by_the_registered_key(net):
    h = H("1")
    assert net.code(net.msp(1), "AnchorContribution", FED, 0, h, 100, "none", "", net.sign(1, 0, h)) == E.E_KEY_MISSING
    net.register(1, 2)
    assert net.code(net.msp(1), "AnchorContribution", FED, 0, h, 100, "none", "", "") == E.E_SIGNATURE_REQUIRED
    assert net.code(net.msp(1), "AnchorContribution", FED, 0, h, 100, "none", "", "ab") == E.E_BAD_ARGUMENT
    # signée par quelqu'un d'autre, ou signée pour d'autres conditions : refusée
    assert net.code(net.msp(1), "AnchorContribution", FED, 0, h, 100, "none", "", net.sign(2, 0, h)) == E.E_SIGNATURE_INVALID
    assert net.code(net.msp(1), "AnchorContribution", FED, 0, h, 999, "none", "", net.sign(1, 0, h, n=100)) == E.E_SIGNATURE_INVALID
    ok = net.contribute(1, 0, h)
    assert ok["clinicId"] == "clinic_1" and ok["submitterMSP"] == "Clinic1MSP"


def test_the_clinic_identity_comes_from_the_transaction_not_from_the_arguments(net):
    """Une clinique ne peut contribuer qu'EN SON NOM : l'identité vient du certificat, pas d'un argument."""
    net.register(1, 2)
    rec = net.contribute(2, 0, H("2"))
    assert rec["clinicId"] == "clinic_2"
    assert net.call("AuditorMSP", "GetContribution", FED, 0, "clinic_2")["submitterMSP"] == "Clinic2MSP"


def test_contribution_is_never_overwritten_and_identical_replay_is_idempotent(net):
    net.register(1)
    first = net.contribute(1, 0, H("1"))
    again = net.contribute(1, 0, H("1"))
    assert again["idempotent"] is True and again["txId"] == first["txId"]
    assert net.code(net.msp(1), "AnchorContribution", FED, 0, H("9"), 100, "none", "", net.sign(1, 0, H("9"))) == E.E_ALREADY_ANCHORED
    blocks = net.ledger.height()
    net.contribute(1, 0, H("1"))
    assert net.ledger.height() == blocks                 # un rejeu identique n'écrit rien


def test_base_model_rules(net):
    net.register(1)
    assert net.code(net.msp(1), "AnchorContribution", FED, 0, H("1"), 100, "none", H("a"), net.sign(1, 0, H("1"), base=H("a"))) == E.E_BAD_ARGUMENT
    assert net.code(net.msp(1), "AnchorContribution", FED, 1, H("1"), 100, "none", "", net.sign(1, 1, H("1"))) == E.E_BAD_ARGUMENT
    assert net.code(net.msp(1), "AnchorContribution", FED, 1, H("1"), 100, "none", H("a"), net.sign(1, 1, H("1"), base=H("a"))) == E.E_PARENT_MISSING


def test_round_must_cite_exactly_the_anchored_contributions(net):
    net.register(1, 2)
    net.contribute(1, 0, H("1"))
    # citation d'une contribution jamais ancrée
    assert net.code(AGG, "AnchorRound", FED, net.payload(0, H("a"), accepted=["clinic_1", "clinic_2"],
                    contribs=[("clinic_1", H("1"), 100), ("clinic_2", H("2"), 100)])) == E.E_CONTRIB_MISSING
    net.contribute(2, 0, H("2"))
    # empreinte falsifiée, effectif falsifié
    assert net.code(AGG, "AnchorRound", FED, net.payload(0, H("a"), accepted=["clinic_1", "clinic_2"],
                    contribs=[("clinic_1", H("7"), 100), ("clinic_2", H("2"), 100)])) == E.E_CONTRIB_MISMATCH
    assert net.code(AGG, "AnchorRound", FED, net.payload(0, H("a"), accepted=["clinic_1", "clinic_2"],
                    contribs=[("clinic_1", H("1"), 101), ("clinic_2", H("2"), 100)])) == E.E_CONTRIB_MISMATCH
    # omission : clinic_2 a contribué mais le round n'en parle pas
    assert net.code(AGG, "AnchorRound", FED, net.payload(0, H("a"), accepted=["clinic_1"],
                    contribs=[("clinic_1", H("1"), 100)])) == E.E_CONTRIB_OMITTED
    ok = net.anchor_round(net.payload(0, H("a"), accepted=["clinic_1", "clinic_2"],
                                      contribs=[("clinic_1", H("1"), 100), ("clinic_2", H("2"), 100)]))
    assert ok["submitterMSP"] == AGG


def test_round_is_closed_to_late_contributions_and_never_overwritten(net):
    net.round0()
    net.register(3)
    assert net.code(net.msp(3), "AnchorContribution", FED, 0, H("3"), 100, "none", "", net.sign(3, 0, H("3"))) == E.E_ROUND_CLOSED
    same = net.anchor_round(net.payload(0, H("a"), accepted=["clinic_1", "clinic_2"],
                            contribs=[("clinic_1", H("1"), 100), ("clinic_2", H("2"), 100)]))
    assert same["idempotent"] is True
    assert net.code(AGG, "AnchorRound", FED, net.payload(0, H("b"), accepted=["clinic_1", "clinic_2"],
                    contribs=[("clinic_1", H("1"), 100), ("clinic_2", H("2"), 100)])) == E.E_ALREADY_ANCHORED


def test_round_chain_is_enforced(net):
    net.round0()
    assert net.code(AGG, "AnchorRound", FED, net.payload(2, H("c"), parent=H("b"))) == E.E_PARENT_MISSING
    assert net.code(AGG, "AnchorRound", FED, net.payload(1, H("b"), parent=H("f"))) == E.E_PARENT_MISMATCH
    assert net.code(AGG, "AnchorRound", FED, net.payload(1, H("b"), parent=H("a"), parentRound=0 + 5)) == E.E_BAD_ARGUMENT
    net.contribute(1, 1, H("3"), base=H("a"))
    assert net.code(net.msp(1), "AnchorContribution", FED, 1, H("4"), 100, "none", H("f"), net.sign(1, 1, H("4"), base=H("f"))) == E.E_ALREADY_ANCHORED
    net.register(2)
    assert net.code(net.msp(2), "AnchorContribution", FED, 1, H("4"), 100, "none", H("f"), net.sign(2, 1, H("4"), base=H("f"))) == E.E_PARENT_MISMATCH


@pytest.mark.parametrize("mutation,why", [
    ({"patientName": "Jean Dupont"}, "champ hors schéma"),
    ({"metrics": {"note": "né à Tunis, 12/03/1970"}}, "texte libre non ASCII/avec virgule d'état civil"),
    ({"rejected": [{"clinicId": "clinic_1", "reason": "écartée"}]}, "accent"),
    ({"rejected": [{"clinicId": "clinic_1", "reason": "ligne1\nligne2"}]}, "retour à la ligne"),
    ({"rejected": [{"clinicId": "clinic_1", "reason": "x" * 301}]}, "trop long"),
    ({"rejected": [{"clinicId": "clinic_1", "reason": "ok", "extra": 1}]}, "champ en plus"),
    ({"strategy": "Robust Médian"}, "stratégie invalide"),
    ({"accepted": ["clinic_1", "clinic_1"]}, "doublon"),
    ({"accepted": ["clinic_1"], "rejected": [{"clinicId": "clinic_1", "reason": "x"}]}, "retenue ET écartée"),
    ({"metrics": {"accuracy": float("nan")}}, "NaN"),
    ({"recordHash": "xyz"}, "empreinte mal formée"),
    ({"round": "0"}, "round non entier"),
])
def test_round_payload_schema_is_a_whitelist(net, mutation, why):
    """Rien ne peut être glissé dans une transaction : tout champ ou texte hors schéma est refusé."""
    base = json.loads(net.payload(0, H("a"), accepted=[], contribs=[]))
    base.update(mutation)
    text = json.dumps(base) if "nan" not in json.dumps(base, allow_nan=True).lower() else json.dumps(base, allow_nan=True)
    assert net.code(AGG, "AnchorRound", FED, text) == E.E_BAD_ARGUMENT, why


def test_model_index_first_round_wins_and_revocation(net):
    net.round0()
    net.contribute(1, 1, H("3"), base=H("a"))
    # le round 1 produit exactement le même modèle que le round 0 (cas limite) : le round 0 reste « le » round certifié
    net.anchor_round(net.payload(1, H("a"), parent=H("a"), accepted=["clinic_1"], contribs=[("clinic_1", H("3"), 100)]))
    assert net.call("AuditorMSP", "VerifyModel", FED, H("a"))["round"] == 0
    # inconnu
    unknown = net.call("AuditorMSP", "VerifyModel", FED, H("9"))
    assert unknown["certified"] is False and unknown["status"] == "unknown"
    # révocation : agrégateur seul, motif ASCII, idempotente
    assert net.code(net.msp(1), "RevokeModel", FED, H("a"), "x") == E.E_UNAUTHORIZED
    assert net.code(AGG, "RevokeModel", FED, H("9"), "x") == E.E_MODEL_UNKNOWN
    assert net.code(AGG, "RevokeModel", FED, H("a"), "défaut") == E.E_BAD_ARGUMENT
    revoked = net.call(AGG, "RevokeModel", FED, H("a"), "defaut constate")
    assert revoked["status"] == "revoked" and revoked["revokedReason"] == "defaut constate"
    assert net.call(AGG, "RevokeModel", FED, H("a"), "defaut constate")["idempotent"] is True
    v = net.call("AuditorMSP", "VerifyModel", FED, H("a"))
    assert v["certified"] is False and v["status"] == "revoked"


def decide(net, i=1, dec="DEC-" + "0" * 16, model=H("a"), proba="0.9", pseudo="CASE-" + "1" * 16, status="pending", expl=H("d")):
    return net.call(net.msp(i), "AnchorDecision", FED, dec, pseudo, model, expl, 1, proba, status)


def test_decisions_rules(net):
    net.round0()
    assert net.code(net.msp(1), "AnchorDecision", FED, "DEC-0", "CASE-" + "1" * 16, H("a"), H("d"), 1, "0.9", "pending") == E.E_BAD_ARGUMENT
    for pseudo in ("Jean Dupont", "jean@example.org", "CASE-12", "CASE-" + "g" * 16):
        assert net.code(net.msp(1), "AnchorDecision", FED, "DEC-" + "0" * 16, pseudo, H("a"), H("d"), 1, "0.9", "pending") == E.E_BAD_ARGUMENT
    for proba in ("1e-05", "1.5", "-0.1", "abc", "0,9", ""):
        assert net.code(net.msp(1), "AnchorDecision", FED, "DEC-" + "0" * 16, "CASE-" + "1" * 16, H("a"), H("d"), 1, proba, "pending") == E.E_BAD_ARGUMENT
    assert net.code(net.msp(1), "AnchorDecision", FED, "DEC-" + "0" * 16, "CASE-" + "1" * 16, H("a"), H("d"), 1, "0.9", "validated") == E.E_BAD_STATUS
    assert net.code(net.msp(1), "AnchorDecision", FED, "DEC-" + "0" * 16, "CASE-" + "1" * 16, H("9"), H("d"), 1, "0.9", "pending") == E.E_MODEL_UNKNOWN
    assert net.code(AGG, "AnchorDecision", FED, "DEC-" + "0" * 16, "CASE-" + "1" * 16, H("a"), H("d"), 1, "0.9", "pending") == E.E_UNAUTHORIZED
    d = decide(net)
    assert d["status"] == "pending" and d["modelRound"] == 0 and d["clinicId"] == "clinic_1"
    assert decide(net)["idempotent"] is True
    assert net.code(net.msp(1), "AnchorDecision", FED, "DEC-" + "0" * 16, "CASE-" + "1" * 16, H("a"), H("e"), 1, "0.9", "pending") == E.E_ALREADY_ANCHORED


def test_decision_probability_formats_accepted(net):
    net.round0()
    for k, proba in enumerate(("0", "1", "0.5", "0.999999", "1.0", "0.000001")):
        d = decide(net, dec=f"DEC-{k:016x}", proba=proba)
        assert 0.0 <= d["probability"] <= 1.0


def test_decision_cannot_use_a_revoked_model(net):
    net.round0()
    net.call(AGG, "RevokeModel", FED, H("a"), "defaut")
    assert net.code(net.msp(1), "AnchorDecision", FED, "DEC-" + "0" * 16, "CASE-" + "1" * 16, H("a"), H("d"), 1, "0.9", "pending") == E.E_MODEL_REVOKED


def test_decision_status_lifecycle(net):
    net.round0()
    decide(net)
    dec = "DEC-" + "0" * 16
    assert net.code(net.msp(2), "UpdateDecisionStatus", dec, "validated", "") == E.E_UNAUTHORIZED     # une autre clinique
    assert net.code(AGG, "UpdateDecisionStatus", dec, "validated", "") == E.E_UNAUTHORIZED
    assert net.code(net.msp(1), "UpdateDecisionStatus", dec, "pending", "") == E.E_BAD_STATUS
    assert net.code(net.msp(1), "UpdateDecisionStatus", dec, "validated", "accentué") == E.E_BAD_ARGUMENT
    assert net.code(net.msp(1), "UpdateDecisionStatus", "DEC-" + "f" * 16, "validated", "") == E.E_NOT_FOUND
    done = net.call(net.msp(1), "UpdateDecisionStatus", dec, "validated", "confirme par le medecin")
    assert done["status"] == "validated" and [h["status"] for h in done["statusHistory"]] == ["pending", "validated"]
    assert net.call(net.msp(1), "UpdateDecisionStatus", dec, "validated", "")["idempotent"] is True
    assert net.code(net.msp(1), "UpdateDecisionStatus", dec, "rejected", "") == E.E_BAD_STATUS          # définitif


def test_verify_decision_detects_a_modified_explanation(net):
    net.round0()
    decide(net, expl=H("d"))
    dec = "DEC-" + "0" * 16
    assert net.call("AuditorMSP", "VerifyDecision", dec, H("d"))["explanationMatches"] is True
    assert net.call("AuditorMSP", "VerifyDecision", dec, H("c"))["explanationMatches"] is False
    assert net.call("AuditorMSP", "VerifyDecision", "DEC-" + "9" * 16, H("d"))["found"] is False


def test_history_keeps_every_state_of_a_key(net):
    net.round0()
    decide(net)
    dec = "DEC-" + "0" * 16
    net.call(net.msp(1), "UpdateDecisionStatus", dec, "validated", "ok")
    history = net.call("AuditorMSP", "GetHistory", f"DECISION:{dec}")
    assert [h["value"]["status"] for h in history] == ["pending", "validated"]
    assert net.code("AuditorMSP", "GetHistory", "SECRET:x") == E.E_BAD_ARGUMENT


def test_provenance_walks_back_to_round_zero(net):
    net.round0()
    net.contribute(1, 1, H("3"), base=H("a"))
    net.contribute(2, 1, H("4"), base=H("a"))
    net.anchor_round(net.payload(1, H("b"), parent=H("a"), accepted=["clinic_1"], rejected=[("clinic_2", "distance 9 > 3 x mediane 1")],
                                 contribs=[("clinic_1", H("3"), 100), ("clinic_2", H("4"), 100)]))
    prov = net.call("AuditorMSP", "GetModelProvenance", FED, H("b"))
    assert prov["complete"] is True and prov["problems"] == []
    assert [c["round"]["round"] for c in prov["chain"]] == [1, 0]
    assert {c["clinicId"] for c in prov["chain"][0]["contributions"]} == {"clinic_1", "clinic_2"}
    assert set(prov["clinicKeys"]) == {"clinic_1", "clinic_2"}
    assert net.code("AuditorMSP", "GetModelProvenance", FED, H("9")) == E.E_MODEL_UNKNOWN


def test_federations_are_isolated(net):
    net.round0()
    other = net.call(AGG, "GetSummary", "autre-fed")
    assert other["rounds"] == 0 and other["contributions"] == 0
    assert net.call(AGG, "GetSummary", FED)["rounds"] == 1
    assert net.code(AGG, "GetSummary", "mauvaise:fed") == E.E_BAD_ARGUMENT
