"""Les mesures du sujet (§10) : le script tourne de bout en bout et ses résultats respectent les propriétés annoncées.

On exécute la version RAPIDE (moins de répétitions, mêmes mesures) : ce sont des propriétés, pas des chiffres de performance.
"""
import argparse
import json
import sys

import pytest

from measures import run_measures as rm


@pytest.fixture(scope="module")
def measures():
    args = argparse.Namespace(only=None, fabric=False, quick=True, rounds=None, repeats=None, trials=None, depth=None)
    return rm.run(args)


def test_every_falsification_is_detected_without_false_alarm(measures):
    f = measures["falsification"]
    assert f["rate"] == 1.0 and f["detected"] == f["trials"] > 60
    assert f["falseAlarms"] == 0 and f["controls"] > 20
    layers = {c["layer"] for c in f["cases"]}
    assert layers == {"hors chaîne", "registre", "écriture"}
    assert all(c["detected"] == c["trials"] and not c["missed"] for c in f["cases"])
    ids = {c["id"] for c in f["cases"]}
    assert {"explanation", "model_file", "ledger_full_rewrite", "ledger_truncate", "write_wrong_key", "write_overwrite"} <= ids


def test_gate_has_no_false_accept_and_closes_during_an_outage(measures):
    g = measures["gate"]
    assert g["falseRefusals"] == 0 and g["certifiedTrials"] > 20
    assert g["falseAccepts"] == 0 and g["uncertifiedTrials"] > 100
    assert g["revokedRefused"] == g["revokedTrials"] == 3 and g["otherModelsStillCertified"]
    assert g["outageRefusals"] == g["outageTrials"] > 0 and g["recoveredAfterOutage"]
    assert g["endToEnd"]["certifiedAllowed"] == g["endToEnd"]["certifiedTrials"]
    assert g["endToEnd"]["rogueRefused"] == g["endToEnd"]["rogueTrials"]


def test_what_is_anchored_does_not_depend_on_the_model_size(measures):
    rows = measures["bytesVsModelSize"]
    assert measures["anchoredBytesConstant"] and len({r["roundPayloadBytes"] for r in rows}) == 1
    assert len({r["anchoredBytesPerRound"] for r in rows}) == 1 and rows[0]["anchoredBytesPerRound"] > 0
    assert rows[-1]["nParams"] == 10_000_000 and rows[-1]["modelBytes"] == 40_000_000
    assert rows[-1]["anchoredBytesPerRound"] < rows[-1]["modelBytes"] / 10_000


def test_provenance_cost_grows_with_depth_and_every_audit_is_verified(measures):
    rows = measures["provenanceVsDepth"]
    assert [r["depth"] for r in rows] == sorted(r["depth"] for r in rows) and len(rows) >= 3
    assert all(r["verdict"] == "VERIFIED" for r in rows)
    assert [r["checks"] for r in rows] == sorted(r["checks"] for r in rows) and rows[-1]["checks"] > rows[0]["checks"]


def test_overhead_is_measured_for_each_configuration(measures):
    a, b, c = measures["overhead"]
    assert (a["config"], b["config"], c["config"]) == ("A", "B", "C")
    assert a["txsPerRound"] == 0 and a["wireBytesPerRound"] == 0 and a["overheadPct"] is None
    assert b["txsPerRound"] == 1 and c["txsPerRound"] == 4                 # 1 round ; 3 contributions + 1 round
    assert c["wireBytesPerRound"] > b["wireBytesPerRound"] > 0
    assert measures["txLatency"]["n"] > 20


def test_ledger_grows_linearly(measures):
    rows = measures["ledgerGrowth"]
    assert [r["round"] for r in rows] == list(range(len(rows)))
    steps = {rows[i + 1]["blocks"] - rows[i]["blocks"] for i in range(1, len(rows) - 1)}
    assert steps == {4} and measures["ledgerBlocksPerRound"] == 4
    assert measures["ledgerGrowthPerRound"] > 0


def test_federation_is_useful_and_the_robust_filter_protects_it(measures):
    att = {r["kind"]: r for r in measures["utility"]["rows"] if r["group"] == "attack"}
    assert att["attack-fedavg"]["accuracy"] < 0.2                          # une seule clinique malveillante détruit fedavg
    assert att["attack-robust"]["accuracy"] > 0.85
    fed = next(r for r in measures["utility"]["rows"] if r["group"] == "iid" and r["kind"] == "federated")
    central = [r for r in measures["utility"]["rows"] if r["group"] == "iid" and r["kind"] == "centralized"]
    assert fed["accuracy"] > 0.85 and abs(fed["accuracy"] - central[0]["accuracy"]) < 0.02
    nf = next(r for r in measures["utility"]["rows"] if r["group"] == "noniid" and r["kind"] == "federated")
    nl = [r for r in measures["utility"]["rows"] if r["group"] == "noniid" and r["kind"] == "local"]
    assert nf["f1Macro"] > max(r["f1Macro"] for r in nl)                   # déséquilibre : le fédéré corrige les modèles locaux


def test_signatures_are_cheap(measures):
    assert 0 < measures["signatures"]["signMicroseconds"] < 5000 and 0 < measures["signatures"]["verifyMicroseconds"] < 5000


def test_reports_are_written_and_readable_by_the_console(measures, tmp_path):
    rm.write_reports(tmp_path, measures)
    data = json.loads((tmp_path / "measures.json").read_text(encoding="utf-8"))
    for key in ("overhead", "overheadNote", "bytesVsModelSize", "provenanceVsDepth", "falsification", "gate", "ledgerGrowth",
                "ledgerGrowthPerRound", "machine", "ledger", "params", "generatedAt", "utility"):
        assert key in data, key                                            # exactement ce que lit l'onglet « Mesures »
    md = (tmp_path / "measures.md").read_text(encoding="utf-8")
    assert "SYNTHÉTIQUE" in md and "Taux de détection : 100.0 %" in md
    rows = (tmp_path / "measures.csv").read_text(encoding="utf-8-sig").splitlines()
    assert rows[0] == "section;élément;mesure;valeur;unité" and len(rows) > 100


def test_trajectory_under_attack_is_recorded_round_by_round(measures):
    t = measures["utility"]["attackTrajectory"]
    n = measures["utility"]["rounds"] + 1
    assert t["attackFrom"] == 3 and len(t["fedavg"]) == len(t["robust"]) == n
    assert t["fedavg"][:3] == t["robust"][:3]                              # avant l'attaque : exactement les mêmes modèles
    assert t["fedavg"][-1] < 0.2 and t["robust"][-1] > 0.85                # après : fedavg s'effondre, robust tient


def test_partial_measure_replaces_its_sections_and_keeps_the_others():
    previous = {"generatedAt": "A", "machine": "m", "ledger": "l", "params": {"rounds": 6}, "seconds": 11.4,
                "overhead": [1], "signatures": {"signMicroseconds": 1}}
    partial = {"generatedAt": "B", "machine": "m2", "ledger": "l2", "params": {"rounds": 3}, "seconds": 0.3,
               "signatures": {"signMicroseconds": 2}}
    merged = rm.merge_partial(previous, partial)
    assert merged["overhead"] == [1] and merged["signatures"] == {"signMicroseconds": 2}
    assert (merged["generatedAt"], merged["params"], merged["seconds"]) == ("A", {"rounds": 6}, 11.4)
    assert rm.merge_partial({}, partial)["generatedAt"] == "B"             # pas de mesure précédente : rien à garder


def test_only_option_does_not_erase_the_other_sections_of_the_report(measures, tmp_path, monkeypatch):
    rm.write_reports(tmp_path, measures)
    monkeypatch.setattr(sys, "argv", ["run_measures", "--only", "signatures", "--quick", "--out", str(tmp_path)])
    assert rm.main() == 0
    data = json.loads((tmp_path / "measures.json").read_text(encoding="utf-8"))
    assert "falsification" in data and "utility" in data and "overhead" in data   # toujours là
    assert data["generatedAt"] == measures["generatedAt"]


def test_unknown_section_is_refused():
    args = argparse.Namespace(only="nimporte", fabric=False, quick=True, rounds=None, repeats=None, trials=None, depth=None)
    with pytest.raises(SystemExit):
        rm.run(args)
