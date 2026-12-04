"""La porte de certification (fail-closed) et l'audit de provenance : ce que la vérification détecte, et pourquoi."""
import json

import pytest

from anchoring.ledger import Ledger
from clinic import diagnose
from common.fingerprint import fingerprint
from common.model import load_model, save_model
from services.gate import LedgerGate, LocalFileGate
from services.provenance import audit_decision, audit_model
import numpy as np


def led(done):
    return Ledger(done.backend, done.ws.federation, "AuditorMSP")


def final_hash(done):
    return done.final_record()["model_hash"]


# ====================================================================================== porte
def test_gate_allows_a_certified_model(done):
    r = LedgerGate(led(done)).check(final_hash(done))
    assert r.allowed and r.status == "certified" and r.round == 5 and r.mode == "ledger" and r.record_hash


def test_gate_refuses_an_unknown_model(done):
    r = LedgerGate(led(done)).check(fingerprint({"model": "rogue"}))
    assert not r.allowed and r.status == "unknown"


def test_gate_refuses_a_revoked_model(done):
    done.anchoring("aggregator").revoke_model(final_hash(done), "defaut constate")
    r = LedgerGate(led(done)).check(final_hash(done))
    assert not r.allowed and r.status == "revoked" and "defaut constate" in r.reason
    assert LedgerGate(led(done)).check(done.records[4]["model_hash"]).allowed          # les autres modèles restent valides


def test_gate_fails_closed_when_the_ledger_is_down(done):
    done.backend.set_down(True)
    r = LedgerGate(led(done)).check(final_hash(done))
    assert not r.allowed and r.status == "unreachable"


def test_gate_fails_closed_when_the_chain_is_corrupted(done, ws):
    rows = ws.ledger_path.read_bytes().splitlines()
    block = json.loads(rows[3])
    block["args"][-1] = block["args"][-1] + " "
    rows[3] = json.dumps(block, sort_keys=True, separators=(",", ":")).encode()
    ws.ledger_path.write_bytes(b"\n".join(rows) + b"\n")
    from anchoring.local_ledger import LocalLedger
    r = LedgerGate(Ledger(LocalLedger(ws.ledger_path), ws.federation, "AuditorMSP")).check(final_hash(done))
    assert not r.allowed and r.status == "unreachable"


def test_local_gate_is_fooled_by_editing_the_round_file_but_the_ledger_gate_is_not(done, ws):
    rogue = {"W": np.full((3, 6), 0.123), "b": np.zeros(3)}
    _, scaler_hash, _ = load_model(ws.model_path(5))
    save_model(rogue, scaler_hash, ws.model_path(5))
    rogue_hash = load_model(ws.model_path(5))[2]
    rec = json.loads(ws.round_path(5).read_text(encoding="utf-8"))
    rec["model_hash"] = rogue_hash
    ws.round_path(5).write_text(json.dumps(rec), encoding="utf-8")
    assert LocalFileGate(ws).check(rogue_hash).allowed is True                    # A/B : trompée
    assert LedgerGate(led(done)).check(rogue_hash).allowed is False               # C : refuse


# ====================================================================================== audit
def make_decision(done, ws, clinic="clinic_1", row=3):
    out = diagnose.run(ws, clinic, row, anchoring=done.anchoring(clinic))
    assert not out["refused"]
    return out["decision"]["decision_id"], out["dir"]


def verdict(done, ws, did):
    return audit_decision(ws, led(done), did, done.backend)


def failed(report):
    return sorted({c.id for c in report.checks if not c.ok})


def test_untouched_decision_is_verified_with_a_full_tree(done, ws):
    did, _ = make_decision(done, ws)
    rep = verdict(done, ws, did)
    assert rep.verdict == "VERIFIED" and failed(rep) == []
    assert [r["round"] for r in rep.tree["rounds"]] == [5, 4, 3, 2, 1, 0]
    assert all(c["fileOk"] and c["signatureOk"] for r in rep.tree["rounds"] for c in r["contributions"])
    assert rep.tree["decision"]["status"] == "pending"
    assert any(c.id == "receipts" and c.ok for c in rep.checks)                    # recoupement des accusés de réception


def test_each_kind_of_tampering_is_detected_by_the_right_check(done, ws):
    did, d_dir = make_decision(done, ws)

    def tamper(path, edit):
        original = path.read_text(encoding="utf-8")
        data = json.loads(original)
        edit(data)
        path.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
        report = verdict(done, ws, did)
        path.write_text(original, encoding="utf-8")                               # on remet : chaque cas est indépendant
        return failed(report)

    assert tamper(d_dir / "explanation.json", lambda e: e["contributions"].reverse()) == ["explanation_intact"]
    assert tamper(d_dir / "decision.json", lambda d: d.update(probability=0.99)) == ["decision_file"]
    assert tamper(d_dir / "decision.json", lambda d: d.update(case_pseudonym="CASE-" + "0" * 16)) == ["decision_file"]
    assert tamper(ws.model_path(3), lambda m: m["b"].__setitem__(0, m["b"][0] + 1)) == ["model_file"]
    assert tamper(ws.round_path(2), lambda r: r["metrics"].update(accuracy=0.999)) == ["round_record"]
    assert tamper(ws.update_path("clinic_2", 4), lambda u: u["b"].__setitem__(0, u["b"][0] + 1)) == ["contribution_file"]
    assert tamper(ws.stats_path("clinic_3"), lambda s: s["features"]["Age"].update(sum=1.0)) == ["contribution_file"]
    assert verdict(done, ws, did).verdict == "VERIFIED"                            # tout remis en l'état : verdict revenu


def test_scaler_tampering_is_detected(done, ws):
    did, _ = make_decision(done, ws)
    s = json.loads(ws.scaler_path.read_text(encoding="utf-8"))
    s["mean"]["Age"] += 1
    ws.scaler_path.write_text(json.dumps(s), encoding="utf-8")
    assert "scaler_file" in failed(verdict(done, ws, did))


def test_ledger_tampering_is_reported_as_a_chain_anomaly(done, ws):
    did, _ = make_decision(done, ws)
    rows = ws.ledger_path.read_bytes().splitlines()
    block = json.loads(rows[10])
    block["args"][-1] = block["args"][-1] + " "
    rows[10] = json.dumps(block, sort_keys=True, separators=(",", ":")).encode()
    ws.ledger_path.write_bytes(b"\n".join(rows) + b"\n")
    from anchoring.local_ledger import LocalLedger
    backend = LocalLedger(ws.ledger_path)
    rep = audit_decision(ws, Ledger(backend, ws.federation, "AuditorMSP"), did, backend)
    assert rep.verdict == "ANOMALY" and "chain" in failed(rep)


def test_unknown_decision_and_missing_files(done, ws):
    rep = verdict(done, ws, "DEC-" + "0" * 16)
    assert rep.verdict == "ANOMALY" and failed(rep) == ["decision_files"]
    did, d_dir = make_decision(done, ws)
    (d_dir / "explanation.json").unlink()
    assert "decision_files" in failed(verdict(done, ws, did))


def test_the_ledger_is_the_reference_not_the_decision_file(done, ws):
    """Le falsificateur qui retouche l'explication ET l'empreinte écrite dans decision.json est quand même pris."""
    did, d_dir = make_decision(done, ws)
    e = json.loads((d_dir / "explanation.json").read_text(encoding="utf-8"))
    e["contributions"][0]["contribution"] += 1.0
    (d_dir / "explanation.json").write_text(json.dumps(e, indent=2, sort_keys=True), encoding="utf-8")
    d = json.loads((d_dir / "decision.json").read_text(encoding="utf-8"))
    d["explanation_hash"] = fingerprint(e)
    (d_dir / "decision.json").write_text(json.dumps(d, indent=2, sort_keys=True), encoding="utf-8")
    assert set(failed(verdict(done, ws, did))) == {"explanation_intact", "decision_file"}


def test_audit_of_a_model_alone_and_of_a_revoked_model(done, ws):
    rep = audit_model(ws, led(done), final_hash(done))
    assert rep.verdict == "VERIFIED" and rep.tree["model"]["status"] == "certified"
    done.anchoring("aggregator").revoke_model(final_hash(done), "defaut")
    rep = audit_model(ws, led(done), final_hash(done))
    assert rep.verdict == "ANOMALY" and "model_certified" in failed(rep) and rep.tree["model"]["status"] == "revoked"
    unknown = audit_model(ws, led(done), "9" * 64)
    assert unknown.verdict == "ANOMALY" and unknown.tree["model"]["status"] == "unknown"


def test_audit_reports_an_unreachable_ledger_instead_of_crashing(done, ws):
    did, _ = make_decision(done, ws)
    done.backend.set_down(True)
    rep = audit_decision(ws, led(done), did, done.backend)
    assert rep.verdict == "ANOMALY"


def test_diagnosis_is_refused_for_an_uncertified_model_and_nothing_is_anchored(done, ws):
    save_model({"W": np.full((3, 6), 0.5), "b": np.zeros(3)}, load_model(ws.model_path(5))[1], ws.model_path(5))
    out = diagnose.run(ws, "clinic_1", 3, anchoring=done.anchoring("clinic_1"))
    assert out["refused"] and out["gate"].status == "unknown" and "decision" not in out
    assert led(done).summary()["decisions"] == 0


def test_decision_status_change_is_anchored_with_its_history(done, ws):
    did, _ = make_decision(done, ws)
    job = done.anchoring("clinic_1").update_decision_status(did, "validated", "confirme par le medecin")
    assert job.status == "done"
    anchored = led(done).get_decision(did)
    assert anchored["status"] == "validated" and [h["status"] for h in anchored["statusHistory"]] == ["pending", "validated"]
    assert verdict(done, ws, did).tree["decision"]["status"] == "validated"
    assert done.anchoring("clinic_2").update_decision_status(did, "rejected", "").status == "rejected"      # pas la sienne
