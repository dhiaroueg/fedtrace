"""L'agent d'ancrage (motif « outbox ») : aucune demande perdue, jamais deux fois, erreurs définitives visibles."""
import json

import pytest

from anchoring.agent import DONE, PENDING, REJECTED, STUCK, AnchoringAgent
from anchoring.ledger import Ledger
from anchoring.local_ledger import LocalLedger
from common import signing
from tests.test_contract import FED, H, Net


@pytest.fixture
def env(tmp_path):
    net = Net(tmp_path)                                   # registre + clés de signature de 3 cliniques
    def agent(i=1, max_attempts=50):
        return AnchoringAgent(Ledger(net.ledger, FED, f"Clinic{i}MSP"), tmp_path / f"q{i}.db", max_attempts)
    return net, agent


def key_args(net, i):
    return [signing.public_key_hex(net.keys[i].public_key())]


def test_submit_confirms_then_marks_done(env):
    net, agent = env
    job = agent().submit("key", "RegisterClinicKey", key_args(net, 1), "KEY:1")
    assert job.status == DONE and job.tx_id and job.block_number == 0 and job.attempts == 0


def test_same_request_is_never_queued_twice(env):
    net, agent = env
    a = agent()
    first = a.enqueue("key", "RegisterClinicKey", key_args(net, 1), "KEY:1")
    second = a.enqueue("key", "RegisterClinicKey", key_args(net, 1), "KEY:1")
    assert first.id == second.id and len(a.jobs()) == 1


def test_outage_keeps_the_request_then_replays_it(env):
    net, agent = env
    a = agent()
    net.ledger.set_down(True)
    job = a.submit("key", "RegisterClinicKey", key_args(net, 1), "KEY:1")
    assert job.status == PENDING and "injoignable" in job.last_error and job.attempts == 0   # une panne n'use pas les tentatives
    net.ledger.set_down(False)
    report = a.drain()
    assert report.done == 1 and report.remaining == 0 and not report.unavailable
    assert a.get("KEY:1").status == DONE


def test_pending_requests_survive_a_crash_of_the_actor(env):
    net, agent = env
    a = agent()
    a.enqueue("key", "RegisterClinicKey", key_args(net, 1), "KEY:1")          # écrit sur disque, jamais transmis
    reborn = agent()                                                            # le processus a redémarré
    assert [j.dedup_key for j in reborn.pending()] == ["KEY:1"]
    assert reborn.drain().done == 1 and net.ledger.height() == 1


def test_requests_are_replayed_in_order(env):
    net, agent = env
    a = agent()
    net.ledger.set_down(True)
    for i in (1, 2, 3):
        a.enqueue("x", "RegisterClinicKey", key_args(net, i), f"K:{i}")
    net.ledger.set_down(False)
    # une seule identité (Clinic1MSP) : les 2 derniers sont refusés pour conflit de clé, le premier passe
    report = a.drain()
    assert [t["key"] for t in report.txs] == ["K:1"]
    assert report.rejected == 2


def test_retryable_condition_waits_then_succeeds(env):
    """La contribution du round 1 attend que le round 0 soit ancré : erreur « réessayable »."""
    net, agent = env
    net.register(1)
    a = agent()
    args = [FED, 1, H("3"), 100, "none", H("a"), net.sign(1, 1, H("3"), base=H("a"))]
    job = a.submit("contribution", "AnchorContribution", args, "C1")
    assert job.status == PENDING and "E_PARENT_MISSING" in job.last_error and job.attempts == 1
    # le round 0 est ancré par ailleurs (clinic_2 contribue, l'agrégateur ancre)
    net.register(2)
    net.contribute(1, 0, H("1"))
    net.contribute(2, 0, H("2"))
    net.anchor_round(net.payload(0, H("a"), accepted=["clinic_1", "clinic_2"],
                                 contribs=[("clinic_1", H("1"), 100), ("clinic_2", H("2"), 100)]))
    assert a.drain().done == 1 and a.get("C1").status == DONE


def test_final_error_is_marked_rejected_with_its_code_and_never_retried(env):
    net, agent = env
    net.register(1)
    a = agent()
    bad = [FED, 0, H("1"), 100, "none", "", net.sign(2, 0, H("1"))]           # signée par la mauvaise clé
    job = a.submit("contribution", "AnchorContribution", bad, "C0")
    assert job.status == REJECTED and job.last_error.startswith("E_SIGNATURE_INVALID")
    attempts = a.get("C0").attempts
    assert a.drain().done == 0 and a.get("C0").attempts == attempts            # plus jamais retentée
    assert a.stats()[REJECTED] == 1


def test_request_that_never_becomes_ready_ends_up_stuck(env):
    net, agent = env
    net.register(1)
    a = agent(max_attempts=3)
    args = [FED, 1, H("3"), 100, "none", H("a"), net.sign(1, 1, H("3"), base=H("a"))]
    a.enqueue("contribution", "AnchorContribution", args, "C1")
    for _ in range(3):
        a.drain()
    assert a.get("C1").status == STUCK and a.stats()[STUCK] == 1


def test_already_anchored_by_another_path_is_done_without_a_new_block(env):
    net, agent = env
    a = agent()
    net.call("Clinic1MSP", "RegisterClinicKey", *key_args(net, 1))             # déjà ancré (par une tentative précédente)
    height = net.ledger.height()
    job = a.submit("key", "RegisterClinicKey", key_args(net, 1), "KEY:1")
    assert job.status == DONE and net.ledger.height() == height


def test_counters_feed_the_measurements(env):
    net, agent = env
    a = agent()
    a.submit("key", "RegisterClinicKey", key_args(net, 1), "KEY:1")
    assert a.counters["txs"] == 1 and a.counters["wire_bytes"] > 100 and a.counters["drain_ms"] > 0
