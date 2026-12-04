"""Le backend Fabric, testé contre une FAUSSE passerelle HTTP : la traduction des réponses en erreurs du projet.
(Le réseau Fabric réel est testé séparément : fabric/native/smoke_test.py, voir docs/FABRIC.md.)"""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from anchoring.errors import ContractError, LedgerUnavailable
from anchoring.fabric_backend import FabricGatewayBackend
from anchoring.facade import make_backend


class FakeGateway(BaseHTTPRequestHandler):
    script = {}                           # (chemin, fn) -> (statut, corps)
    seen = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeGateway.seen.append((self.path, body))
        status, payload = FakeGateway.script.get((self.path, body["fn"]), (200, {"ok": True, "value": "{}", "txId": "tx1", "blockNumber": 7}))
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


@pytest.fixture
def gateway():
    FakeGateway.script, FakeGateway.seen = {}, []
    server = HTTPServer(("127.0.0.1", 0), FakeGateway)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield FabricGatewayBackend(f"http://127.0.0.1:{server.server_port}", submit_timeout=5, evaluate_timeout=5)
    server.shutdown()


def test_successful_submit_returns_a_receipt(gateway):
    FakeGateway.script[("/submit", "AnchorRound")] = (200, {"ok": True, "value": '{"round":3}', "txId": "ab", "blockNumber": 12})
    r = gateway.submit("AggregatorMSP", "AnchorRound", ["fed", "{}"])
    assert (r.value, r.tx_id, r.block_number) == ('{"round":3}', "ab", 12) and r.wire_bytes > 5
    assert FakeGateway.seen[0] == ("/submit", {"msp": "AggregatorMSP", "fn": "AnchorRound", "args": ["fed", "{}"]})


def test_idempotent_write_has_no_block(gateway):
    FakeGateway.script[("/submit", "X")] = (200, {"ok": True, "value": '{"idempotent":true}', "txId": "t", "blockNumber": None})
    assert gateway.submit("Clinic1MSP", "X", []).block_number is None


def test_arguments_are_always_sent_as_text(gateway):
    gateway.submit("Clinic1MSP", "AnchorContribution", ["fed", 3, 886])
    assert FakeGateway.seen[0][1]["args"] == ["fed", "3", "886"]


def test_contract_refusal_becomes_a_contract_error_with_its_code(gateway):
    FakeGateway.script[("/submit", "AnchorRound")] = (409, {"ok": False, "error": {"code": "E_PARENT_MISSING", "message": "round 2 absent"}})
    with pytest.raises(ContractError) as e:
        gateway.submit("AggregatorMSP", "AnchorRound", [])
    assert e.value.code == "E_PARENT_MISSING" and e.value.retryable is True
    FakeGateway.script[("/submit", "AnchorRound")] = (409, {"ok": False, "error": {"code": "E_ALREADY_ANCHORED", "message": "x"}})
    with pytest.raises(ContractError) as e:
        gateway.submit("AggregatorMSP", "AnchorRound", [])
    assert e.value.retryable is False


@pytest.mark.parametrize("status,code", [(503, "UNAVAILABLE"), (503, "TX_INVALID"), (500, "INTERNAL")])
def test_network_problems_become_unavailable_so_the_request_is_kept_and_replayed(gateway, status, code):
    FakeGateway.script[("/evaluate", "GetSummary")] = (status, {"ok": False, "error": {"code": code, "message": "m"}})
    with pytest.raises(LedgerUnavailable):
        gateway.evaluate("AuditorMSP", "GetSummary", ["fed"])


def test_unauthorised_and_bad_requests(gateway):
    FakeGateway.script[("/submit", "RevokeModel")] = (403, {"ok": False, "error": {"code": "E_UNAUTHORIZED", "message": "non"}})
    with pytest.raises(ContractError) as e:
        gateway.submit("Clinic1MSP", "RevokeModel", [])
    assert e.value.code == "E_UNAUTHORIZED"
    FakeGateway.script[("/submit", "Z")] = (400, {"ok": False, "error": {"code": "BAD_REQUEST", "message": "fn"}})
    with pytest.raises(ContractError) as e:
        gateway.submit("Clinic1MSP", "Z", [])
    assert e.value.code == "E_BAD_ARGUMENT"


def test_gateway_down_is_unavailable():
    backend = FabricGatewayBackend("http://127.0.0.1:9", submit_timeout=1, evaluate_timeout=1)
    with pytest.raises(LedgerUnavailable):
        backend.submit("Clinic1MSP", "WhoAmI", [])
    assert backend.health() is None


def test_make_backend_selects_fabric(ws, monkeypatch):
    monkeypatch.setenv("FEDTRACE_GATEWAY", "http://127.0.0.1:12345")
    b = make_backend("fabric", ws)
    assert isinstance(b, FabricGatewayBackend) and b.url == "http://127.0.0.1:12345"
    with pytest.raises(ValueError):
        make_backend("inconnu", ws)


def test_the_agent_keeps_the_request_when_fabric_is_unreachable(ws):
    """Bout en bout côté client : passerelle arrêtée -> demande en file ; passerelle revenue -> rejouée."""
    from anchoring.agent import AnchoringAgent
    from anchoring.ledger import Ledger
    down = FabricGatewayBackend("http://127.0.0.1:9", submit_timeout=1)
    agent = AnchoringAgent(Ledger(down, "fedtrace-ra", "Clinic1MSP"), ws.queue_path("clinic_1"))
    job = agent.submit("key", "RegisterClinicKey", ["302a300506032b6570032100" + "ab" * 32], "KEY:1")
    assert job.status == "pending" and "injoignable" in job.last_error
