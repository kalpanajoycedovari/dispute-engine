import pandas as pd
import pytest

from ml.generate_dataset import generate_dataset
from ml.model_io import load_model
from ml.train import FEATURE_COLUMNS, chronological_split, save_model, train_and_evaluate


@pytest.fixture(scope="module")
def synthetic_data():
    return generate_dataset(rows=600, seed=42)


@pytest.fixture(scope="module")
def trained_model(synthetic_data):
    return train_and_evaluate(synthetic_data, seed=42)


def test_generation_and_training_are_deterministic(synthetic_data, trained_model):
    same_data = generate_dataset(rows=600, seed=42)
    pd.testing.assert_frame_equal(synthetic_data, same_data)
    second_model, second_report = train_and_evaluate(same_data.sample(frac=1, random_state=10), seed=42)
    first_model, first_report = trained_model
    assert second_report == first_report
    features = synthetic_data[list(FEATURE_COLUMNS)]
    assert (first_model.predict_proba(features) == second_model.predict_proba(features)).all()


def test_probabilities_and_reliability_bins_cover_the_test_set(synthetic_data, trained_model):
    training, calibration, test = chronological_split(synthetic_data)
    assert (len(training), len(calibration), len(test)) == (420, 90, 90)
    assert training.dispute_date.max() < calibration.dispute_date.min()
    assert calibration.dispute_date.max() < test.dispute_date.min()
    model, report = trained_model
    probabilities = model.predict_proba(test[list(FEATURE_COLUMNS)])[:, 1]
    assert ((probabilities >= 0) & (probabilities <= 1)).all()
    assert report["training_win_rate"] == training.outcome.eq("won").mean()
    for bins in report["reliability"].values():
        assert len(bins) == 10
        assert sum(row["count"] for row in bins) == len(test)


def test_feature_list_only_contains_approved_pre_response_facts():
    assert set(FEATURE_COLUMNS) == {
        "reason", "amount_minor_bucket", "evidence_count", "evidence_share", "delivery_confirmed",
        "tracking_present", "days_order_to_dispute", "days_left_when_responding",
    }


def test_loader_checks_hash_before_deserialization(tmp_path, trained_model, monkeypatch):
    model, report = trained_model
    path = save_model(model, report, tmp_path, seed=42)
    assert isinstance(load_model(path), type(model))
    path.write_bytes(path.read_bytes() + b"tampered")

    def unexpected_load(*args, **kwargs):
        pytest.fail("Tampered data reached the deserializer")

    monkeypatch.setattr("ml.model_io.joblib.load", unexpected_load)
    with pytest.raises(ValueError, match="SHA-256 does not match"):
        load_model(path)
