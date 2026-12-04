"""Les cinq scénarios de démonstration du sujet (§9) : chaque étape de chaque scénario doit réussir."""
import json

import pytest

from services import scenarios


@pytest.mark.parametrize("name", list(scenarios.ALL_SCENARIOS))
def test_scenario_passes(name, tmp_path):
    result = scenarios.ALL_SCENARIOS[name](tmp_path)
    failed = [s for s in result.steps if not s["ok"]]
    assert not failed, "\n".join(f"{s['label']} -- {s['detail']}" for s in failed)
    assert len(result.steps) >= 3


def test_nominal_data(tmp_path):
    r = scenarios.scenario_nominal(tmp_path, rounds=3)
    assert r.data["report"]["verdict"] == "VERIFIED"
    assert r.data["decision"]["decision_id"].startswith("DEC-")


def test_malicious_scenario_numbers(tmp_path):
    r = scenarios.scenario_malicious_clinic(tmp_path)
    robust, fedavg = r.data["curve"]["robust"], r.data["curve"]["fedavg"]
    assert min(robust[1:]) > 0.9                         # robust : jamais dégradé
    assert fedavg[-1] < 0.05 and fedavg[2] > 0.9         # fedavg : bon jusqu'à l'attaque (round 3), détruit ensuite
    assert robust[:3] == fedavg[:3]                      # avant l'attaque, les deux stratégies coïncident


@pytest.mark.parametrize("attacker,start", [("clinic_1", 2), ("clinic_2", 4)])
def test_the_attack_is_caught_whoever_the_attacker_is(attacker, start, tmp_path):
    r = scenarios.scenario_malicious_clinic(tmp_path, rounds=5, attacker=attacker, start=start)
    assert r.passed


def test_outage_scenario_keeps_the_federation_going(tmp_path):
    r = scenarios.scenario_outage(tmp_path, rounds=7, down_from=2, down_to=5)
    assert r.passed
    fed = r.data["federation"]
    assert fed.pending_count() == 0 and len(fed.records) == 8


def test_scenario_results_are_serialisable(tmp_path):
    r = scenarios.scenario_falsified_explanation(tmp_path)
    json.dumps(r.as_dict(), default=str)
