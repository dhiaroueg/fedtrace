"""Données, scaler fédéré, entraînement local, agrégation (FedAvg / robust) : le socle de la partie A."""
import json
import math

import numpy as np
import pytest

from clinic import clinic_stats
from common.dataset import DataValidationError, FEATURE_ORDER, NUMERIC_FEATURES, load_records
from common.model import N_PARAMS, init_params, params_to_vector, softmax, vector_to_params
from common.preprocess import transform
from server import aggregate, federated_scaler

HEADER = "Age,Gender,RF,Anti_CCP,CRP,ESR,label\n"


def write_csv(tmp_path, body, header=HEADER):
    p = tmp_path / "x.csv"
    p.write_text(header + body, encoding="utf-8")
    return p


# ------------------------------------------------------------------------------------ validation des CSV
def test_repository_data_is_valid_and_balanced_enough(ws):
    for c in ("clinic_1", "clinic_2", "clinic_3"):
        recs = load_records(ws.train_csv(c))
        assert len(recs) == 886
        assert {r["label"] for r in recs} == {0, 1, 2}
    assert len(load_records(ws.val_csv)) == 570 and len(load_records(ws.test_csv)) == 570


def test_missing_markers_are_none_not_zero(tmp_path):
    recs = load_records(write_csv(tmp_path, "50,Male,,3.0,,10,0\n"))
    assert recs[0]["RF"] is None and recs[0]["CRP"] is None and recs[0]["Anti_CCP"] == 3.0


@pytest.mark.parametrize("body,fragment", [
    ("50,Other,1,1,1,1,0\n", "Gender"),
    ("50,Male,1,1,1,1,3\n", "label"),
    (",Male,1,1,1,1,0\n", "Age manquant"),
    ("150,Male,1,1,1,1,0\n", "bornes"),
    ("50,Male,-1,1,1,1,0\n", "bornes"),
    ("50,Male,abc,1,1,1,0\n", "numerique"),
    ("50,Male,nan,1,1,1,0\n", "infinie ou NaN"),
])
def test_invalid_rows_are_refused(tmp_path, body, fragment):
    with pytest.raises(DataValidationError, match=fragment):
        load_records(write_csv(tmp_path, body))


def test_wrong_columns_and_empty_file_are_refused(tmp_path):
    with pytest.raises(DataValidationError, match="Colonnes"):
        load_records(write_csv(tmp_path, "1,2,3\n", header="a,b,c\n"))
    with pytest.raises(DataValidationError, match="aucun patient"):
        load_records(write_csv(tmp_path, ""))


# ------------------------------------------------------------------------------------ scaler fédéré
def test_federated_scaler_equals_the_centralised_one(ws):
    """Les 4 agrégats par clinique suffisent : moyenne et écart-type sont ceux des données regroupées."""
    stats = [{"features": clinic_stats.compute_stats(load_records(ws.train_csv(c)))} for c in ("clinic_1", "clinic_2", "clinic_3")]
    fed = federated_scaler.combine(stats)
    pooled = [r for c in ("clinic_1", "clinic_2", "clinic_3") for r in load_records(ws.train_csv(c))]
    for f in NUMERIC_FEATURES:
        values = np.array([r[f] for r in pooled if r[f] is not None])
        assert fed["mean"][f] == pytest.approx(values.mean(), rel=1e-12)
        # l'écart-type du projet divise par N (patients, valeurs manquantes comprises) : formule documentée
        n_obs, n_total = len(values), len(pooled)
        expected = math.sqrt(max((np.sum(values ** 2) - n_obs * values.mean() ** 2) / n_total, 0.0))
        assert fed["std"][f] == pytest.approx(expected, rel=1e-9)


def test_stats_are_independent_of_row_order(ws):
    recs = load_records(ws.train_csv("clinic_1"))
    a = clinic_stats.compute_stats(recs)
    b = clinic_stats.compute_stats(list(reversed(recs)))
    assert a == b                                      # fsum : exact, donc identique bit à bit


def test_scaler_refuses_degenerate_features():
    flat = {"features": {f: {"n_total": 10, "n_obs": 10, "sum": 50.0, "sum_sq": 250.0} for f in NUMERIC_FEATURES}}
    with pytest.raises(ValueError, match="ecart-type nul"):
        federated_scaler.combine([flat])
    empty = {"features": {f: {"n_total": 10, "n_obs": 0, "sum": 0.0, "sum_sq": 0.0} for f in NUMERIC_FEATURES}}
    with pytest.raises(ValueError, match="aucune valeur"):
        federated_scaler.combine([empty])


def test_transform_imputes_with_the_federated_mean_then_standardises():
    scaler = {"mean": {f: 10.0 for f in NUMERIC_FEATURES}, "std": {f: 2.0 for f in NUMERIC_FEATURES}}
    rec = {"Age": 14.0, "Gender": 1.0, "RF": None, "Anti_CCP": 10.0, "CRP": 8.0, "ESR": 10.0, "label": 2}
    X, y = transform([rec], scaler)
    assert list(X[0]) == [2.0, 1.0, 0.0, 0.0, -1.0, 0.0] and y[0] == 2       # l'imputée tombe sur 0 après centrage


# ------------------------------------------------------------------------------------ modèle
def test_model_vector_roundtrip_and_shapes():
    p = init_params()
    v = params_to_vector(p)
    assert v.shape == (N_PARAMS,) == (21,)
    q = vector_to_params(v + 1.0)
    assert q["W"].shape == (3, 6) and q["b"].shape == (3,)
    assert np.allclose(params_to_vector(q), v + 1.0)


def test_softmax_is_a_distribution_and_stable():
    P = softmax(np.array([[1000.0, 1000.0, 1000.0], [0.0, 1.0, 2.0]]))
    assert np.allclose(P.sum(axis=1), 1.0) and np.all(np.isfinite(P))


# ------------------------------------------------------------------------------------ agrégation
def contribs(vectors, weights):
    return [{"clinic_id": f"clinic_{i + 1}", "vector": np.array(v, dtype=float), "n_samples": n}
            for i, (v, n) in enumerate(zip(vectors, weights))]


def test_fedavg_is_the_weighted_mean():
    out = aggregate.fedavg(contribs([[0, 0], [10, 20]], [1, 3]))
    assert list(out) == [7.5, 15.0]


def test_robust_filter_rejects_the_outlier_only():
    g = np.zeros(2)
    c = contribs([[0.1, 0.1], [0.11, 0.09], [-1.0, -1.0]], [100, 100, 100])
    kept, rejected, ref = aggregate.robust_filter(c, g)
    assert [x["clinic_id"] for x in kept] == ["clinic_1", "clinic_2"]
    assert [x["clinic_id"] for x in rejected] == ["clinic_3"]
    assert rejected[0]["distance"] > aggregate.ROBUST_THRESHOLD * ref


def test_robust_filter_keeps_everyone_when_clinics_are_alike():
    g = np.zeros(2)
    kept, rejected, _ = aggregate.robust_filter(contribs([[0.1, 0.1], [0.1, 0.1], [0.1, 0.1]], [1, 1, 1]), g)
    assert len(kept) == 3 and not rejected          # le plancher MIN_DISTANCE évite de tout rejeter


def test_robust_filter_with_two_clinics_cannot_decide():
    """Avec 2 cliniques, la médiane est le milieu : les deux sont à égale distance, aucune n'est écartée."""
    kept, rejected, _ = aggregate.robust_filter(contribs([[0.1, 0.1], [-5.0, -5.0]], [1, 1]), np.zeros(2))
    assert len(kept) == 2 and not rejected


def test_local_training_is_deterministic_and_reduces_loss(ws):
    from clinic.local_train import train_local
    from common.model import log_loss
    from common.preprocess import load_dataset
    from server import federated_scaler as fs, init_round0
    from clinic import clinic_stats as cs
    for c in ("clinic_1", "clinic_2", "clinic_3"):
        cs.run(ws, c, None)
    fs.run(ws, ["clinic_1", "clinic_2", "clinic_3"])
    X, y, _ = load_dataset(ws.train_csv("clinic_1"), ws.scaler_path)
    p0 = init_params()
    a, b = train_local(p0, X, y), train_local(p0, X, y)
    assert np.array_equal(params_to_vector(a), params_to_vector(b))
    assert log_loss(a, X, y) < log_loss(p0, X, y)
