"""La console web pilote le vrai pipeline : chaque bouton est testé par son API (serveur réel, HTTP réel)."""
import json
import shutil
import threading
from http.client import HTTPConnection

import pytest

from ui import server as ui


@pytest.fixture(scope="module")
def port():
    srv = ui.serve(0, "local", open_browser=False, initial_rounds=2)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield srv.server_address[1]
    srv.shutdown()
    srv.server_close()
    shutil.rmtree(ui.SESSION.base, ignore_errors=True)


@pytest.fixture()
def api(port):
    def call(method, path, body=None, headers=None):
        conn = HTTPConnection("127.0.0.1", port, timeout=120)
        h = dict(headers or {})
        if body is not None:
            h["Content-Type"] = "application/json"
        conn.request(method, path, json.dumps(body) if body is not None else None, h)
        resp = conn.getresponse()
        raw = resp.read()
        conn.close()
        try:
            return resp.status, json.loads(raw)
        except ValueError:
            return resp.status, raw

    status, state = call("POST", "/api/run", {"rounds": 3, "strategy": "robust", "config": "C"})   # fédération neuve à chaque test
    assert status == 200
    return call


def test_index_and_initial_state(api):
    status, html = api("GET", "/")
    assert status == 200 and b"FedTrace Console" in html and b'id="t-dashboard"' in html
    status, s = api("GET", "/api/state")
    assert s["ready"] and len(s["rounds"]) == 4 and s["classes"] == ["sain", "seropositif", "seronegatif"]
    assert s["ledger"]["chainOk"] and s["ledger"]["summary"]["rounds"] == 4 and s["queue"]["pending"] == 0
    assert s["nTest"] == 570 and s["cfg"]["config"] == "C"


def test_diagnose_audit_then_tamper_explanation_and_restore(api):
    status, d = api("POST", "/api/diagnose", {"clinic": "clinic_1", "row": 5})
    assert status == 200 and not d["refused"] and d["gate"]["status"] == "certified" and d["job"]["status"] == "done"
    did = d["decision"]["decision_id"]
    status, ok = api("GET", f"/api/audit?decision={did}")
    assert ok["verdict"] == "VERIFIED" and len(ok["checks"]) > 40 and [n["round"] for n in ok["tree"]["rounds"]] == [3, 2, 1, 0]

    api("POST", "/api/tamper", {"target": "explanation", "id": did})
    bad = api("GET", f"/api/audit?decision={did}")[1]
    assert bad["verdict"] == "ANOMALY" and any(c["id"] == "explanation_intact" and not c["ok"] for c in bad["checks"])
    api("POST", "/api/restore", {"target": "explanation", "id": did})
    assert api("GET", f"/api/audit?decision={did}")[1]["verdict"] == "VERIFIED"

    api("POST", "/api/tamper", {"target": "decision", "id": did})
    bad = api("GET", f"/api/audit?decision={did}")[1]
    assert any(c["id"] == "decision_file" and not c["ok"] for c in bad["checks"])
    api("POST", "/api/restore", {"target": "decision", "id": did})
    assert api("GET", f"/api/audit?decision={did}")[1]["verdict"] == "VERIFIED"


def test_validation_only_by_issuing_clinic(api):
    did = api("POST", "/api/diagnose", {"clinic": "clinic_1", "row": 7})[1]["decision"]["decision_id"]
    status, other = api("POST", "/api/validate", {"id": did, "status": "rejected", "by": "clinic_2"})
    assert status == 200 and other["job"]["status"] == "rejected" and "E_UNAUTHORIZED" in other["job"]["error"]
    status, mine = api("POST", "/api/validate", {"id": did, "status": "validated"})
    assert mine["job"]["status"] == "done"
    assert next(x for x in mine["state"]["decisions"] if x["id"] == did)["validation"] == "validated"
    tree = api("GET", f"/api/audit?decision={did}")[1]["tree"]["decision"]
    assert tree["status"] == "validated" and [h["status"] for h in tree["statusHistory"]][-1] == "validated"


def test_outage_queues_refuses_then_replays_without_loss(api):
    api("POST", "/api/outage", {"down": True})
    s = api("GET", "/api/state")[1]
    assert s["ledger"]["down"] and not s["ledger"]["available"] and s["ledger"]["summaryError"]
    refused = api("POST", "/api/diagnose", {"clinic": "clinic_2", "row": 8})[1]
    assert refused["refused"] and refused["gate"]["status"] == "unreachable"
    s = api("POST", "/api/round", {})[1]
    assert s["queue"]["pending"] == 4 and len(s["rounds"]) == 5            # 3 contributions + 1 round, mis en file
    api("POST", "/api/outage", {"down": False})
    s = api("POST", "/api/flush", {})[1]
    assert s["queue"]["pending"] == 0 and s["ledger"]["chainOk"] and s["ledger"]["summary"]["rounds"] == 5
    assert s["ledger"]["summary"]["contributions"] == 15
    assert api("GET", "/api/audit")[1]["verdict"] == "VERIFIED"


def test_tampered_ledger_fails_closed_and_can_be_restored(api):
    out = api("POST", "/api/tamper", {"target": "ledger"})[1]
    led = out["state"]["ledger"]
    assert not led["chainOk"] and led["firstBad"] == out["block"] and "modifié" in " ".join(led["errors"])
    refused = api("POST", "/api/diagnose", {"clinic": "clinic_1", "row": 9})[1]
    assert refused["refused"] and refused["gate"]["status"] == "unreachable"
    status, report = api("GET", "/api/audit")
    assert status == 200 and report["verdict"] == "ANOMALY" and any("registre" in c["detail"] for c in report["checks"] if not c["ok"])
    again = api("POST", "/api/diagnose", {"clinic": "clinic_1", "row": 9})[1]
    assert "bloc" in again["gate"]["reason"] and "mal chaîné (attendu" not in again["gate"]["reason"]   # même diagnostic à chaque lecture
    restored = api("POST", "/api/restore", {"target": "ledger"})[1]["state"]["ledger"]
    assert restored["chainOk"] and not api("POST", "/api/diagnose", {"clinic": "clinic_1", "row": 9})[1]["refused"]


def test_rogue_model_refused_then_revoked_model_refused(api):
    rogue = api("POST", "/api/diagnose", {"clinic": "clinic_1", "row": 3, "model": "rogue"})[1]
    assert rogue["refused"] and rogue["gate"]["status"] == "unknown" and rogue["usedModel"] == "rogue"
    s = api("POST", "/api/revoke", {})[1]
    assert s["ledger"]["summary"]["revokedModels"] == 1
    revoked = api("POST", "/api/diagnose", {"clinic": "clinic_1", "row": 3})[1]
    assert revoked["refused"] and revoked["gate"]["status"] == "revoked"
    report = api("GET", "/api/audit")[1]
    assert report["verdict"] == "ANOMALY" and any(c["id"] == "model_certified" and not c["ok"] for c in report["checks"])


def test_attack_is_rejected_by_robust_and_shown_in_state(api):
    s = api("POST", "/api/run", {"rounds": 5, "strategy": "robust", "config": "C", "attacker": True, "factor": 10, "attackFrom": 3})[1]
    rejected = {r["round"]: [x["clinic_id"] for x in r["rejected"]] for r in s["rounds"]}
    assert rejected[2] == [] and rejected[3] == rejected[5] == ["clinic_3"]
    s = api("POST", "/api/run", {"rounds": 5, "strategy": "fedavg", "config": "C", "attacker": True, "factor": 10, "attackFrom": 3})[1]
    assert all(not r["rejected"] for r in s["rounds"]) and s["rounds"][-1]["metrics"]["accuracy"] < 0.5


def test_stepping_round_by_round(api):
    s = api("POST", "/api/run", {"rounds": 0, "strategy": "robust", "config": "C"})[1]
    assert len(s["rounds"]) == 1
    s = api("POST", "/api/round", {})[1]
    s = api("POST", "/api/round", {})[1]
    assert [r["round"] for r in s["rounds"]] == [0, 1, 2] and s["ledger"]["summary"]["rounds"] == 3


def test_configuration_a_has_no_ledger_and_uses_the_weak_local_gate(api):
    s = api("POST", "/api/run", {"rounds": 2, "strategy": "robust", "config": "A"})[1]
    assert s["ledger"] is None and s["queue"] is None
    d = api("POST", "/api/diagnose", {"clinic": "clinic_1", "row": 3})[1]
    assert not d["refused"] and d["gate"]["mode"] == "local-files" and d["job"] is None
    status, err = api("GET", "/api/audit")
    assert status == 400 and "Configuration A" in err["error"]
    status, err = api("POST", "/api/tamper", {"target": "ledger"})
    assert status == 400


def test_configuration_b_anchors_models_only(api):
    s = api("POST", "/api/run", {"rounds": 2, "strategy": "robust", "config": "B"})[1]
    assert s["ledger"]["summary"]["rounds"] == 3 and s["ledger"]["summary"]["contributions"] == 0
    assert api("GET", "/api/audit")[1]["verdict"] in ("VERIFIED", "ANOMALY")
    d = api("POST", "/api/diagnose", {"clinic": "clinic_1", "row": 3})[1]
    assert d["gate"]["mode"] == "local-files"                              # B : la porte reste celle des fichiers locaux
    status, err = api("GET", f"/api/audit?decision={d['decision']['decision_id']}")
    assert status == 400 and "configuration C" in err["error"]


def test_block_endpoint(api):
    status, b = api("GET", "/api/block?i=0")
    assert status == 200 and b["function"] == "RegisterClinicKey" and b["number"] == 0
    assert api("GET", "/api/block?i=99999")[0] == 400


def test_scenario_endpoint_runs_the_real_scenario(api):
    status, out = api("POST", "/api/scenario", {"id": "falsified_explanation"})
    assert status == 200 and out["passed"] and len(out["steps"]) == 3
    assert api("POST", "/api/scenario", {"id": "inconnu"})[0] == 400


def test_bad_requests_are_refused_cleanly(api):
    assert api("POST", "/api/diagnose", {"clinic": "clinic_9", "row": 3})[0] == 400
    assert api("POST", "/api/diagnose", {"clinic": "clinic_1", "row": 0})[0] == 400
    assert api("POST", "/api/diagnose", {"clinic": "clinic_1", "row": 571})[0] == 400
    assert api("POST", "/api/validate", {"id": "DEC-inconnue", "status": "validated"})[0] == 400
    assert api("POST", "/api/tamper", {"target": "explanation"})[0] in (400, 500)
    assert api("POST", "/api/run", {"strategy": "n'importe quoi"})[0] == 400
    assert api("GET", "/api/nulle-part")[0] == 404
    status, err = api("POST", "/api/flush", {}, {"Origin": "http://evil.example"})
    assert status == 403
    assert api("GET", "/api/bench")[0] == 200
