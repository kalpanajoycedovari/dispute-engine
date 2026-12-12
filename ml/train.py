import argparse
import json
from datetime import UTC, datetime
from pathlib import Path

import joblib
import pandas as pd
from sklearn.calibration import CalibratedClassifierCV
from sklearn.compose import ColumnTransformer
from sklearn.frozen import FrozenEstimator
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import brier_score_loss, log_loss, roc_auc_score
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler

from app.features import CATEGORICAL_FEATURES, FEATURE_COLUMNS, NUMERIC_FEATURES, PreResponseFacts, calculate_features
from ml.generate_dataset import DEFAULT_DATASET, DEFAULT_SEED
from ml.model_io import model_sha256

MODEL_VERSION = "win-probability-v0.1.0"


def training_features(dataset: pd.DataFrame) -> pd.DataFrame:
    dates = ("dispute_date", "order_date", "delivered_at", "response_due_at", "responding_at")
    normalized = dataset.assign(**{column: pd.to_datetime(dataset[column], utc=True) for column in dates})
    rows = []
    for row in normalized.itertuples(index=False):
        rows.append(calculate_features(PreResponseFacts(
            reason=row.reason,
            amount_minor=row.amount_minor,
            evidence_kinds=frozenset(row.evidence_kinds.split("|")) if pd.notna(row.evidence_kinds) else frozenset(),
            tracking_available=bool(row.tracking_available),
            order_at=row.order_date,
            dispute_at=row.dispute_date,
            delivered_at=row.delivered_at if pd.notna(row.delivered_at) else None,
            response_due_at=row.response_due_at,
            as_of=row.responding_at,
        )))
    return pd.DataFrame(rows, columns=FEATURE_COLUMNS, index=dataset.index)


def chronological_split(dataset: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    ordered = dataset.assign(dispute_date=pd.to_datetime(dataset["dispute_date"], utc=True))
    ordered = ordered.sort_values("dispute_date", kind="stable")
    train_end = len(ordered) * 70 // 100
    calibration_end = len(ordered) * 85 // 100
    training = ordered.iloc[:train_end]
    calibration = ordered.iloc[train_end:calibration_end]
    test = ordered.iloc[calibration_end:]
    if any(set(partition["outcome"]) != {"won", "lost"} for partition in (training, calibration, test)):
        raise ValueError("Training, calibration, and test partitions must each contain wins and losses.")
    if (
        ordered["dispute_date"].isna().any()
        or training["dispute_date"].max() >= calibration["dispute_date"].min()
        or calibration["dispute_date"].max() >= test["dispute_date"].min()
    ):
        raise ValueError("Dispute dates must be present with no timestamp ties across split boundaries.")
    return training, calibration, test


def reliability_bins(outcomes: pd.Series, predictions) -> list[dict]:
    outcomes = outcomes.reset_index(drop=True)
    probabilities = pd.Series(predictions)
    rows = []
    for index in range(10):
        lower = index / 10
        upper = (index + 1) / 10
        in_bin = probabilities.ge(lower) & (probabilities.lt(upper) if index < 9 else probabilities.le(upper))
        count = int(in_bin.sum())
        rows.append({
            "bin": f"[{lower:.1f}, {upper:.1f}{')' if index < 9 else ']'}",
            "count": count,
            "mean_probability": float(probabilities[in_bin].mean()) if count else None,
            "observed_win_rate": float(outcomes[in_bin].mean()) if count else None,
        })
    return rows


def train_and_evaluate(dataset: pd.DataFrame, seed: int = DEFAULT_SEED) -> tuple[CalibratedClassifierCV, dict]:
    training, calibration, test = chronological_split(dataset)
    train_outcomes = training["outcome"].eq("won").astype(int)
    calibration_outcomes = calibration["outcome"].eq("won").astype(int)
    test_outcomes = test["outcome"].eq("won").astype(int)
    preprocessing = ColumnTransformer([
        ("categorical", OneHotEncoder(handle_unknown="ignore"), list(CATEGORICAL_FEATURES)),
        ("numeric", StandardScaler(), list(NUMERIC_FEATURES)),
    ])
    classifier = Pipeline([
        ("features", preprocessing),
        ("classifier", LogisticRegression(random_state=seed, max_iter=1_000)),
    ])
    classifier.fit(training_features(training), train_outcomes)
    calibrated = CalibratedClassifierCV(FrozenEstimator(classifier), method="sigmoid")
    calibrated.fit(training_features(calibration), calibration_outcomes)

    training_win_rate = float(train_outcomes.mean())
    predictions = {
        "baseline": [training_win_rate] * len(test),
        "model": calibrated.predict_proba(training_features(test))[:, 1],
    }
    metrics = {}
    reliability = {}
    for name, probabilities in predictions.items():
        metrics[name] = {
            "roc_auc": float(roc_auc_score(test_outcomes, probabilities)),
            "brier_score": float(brier_score_loss(test_outcomes, probabilities)),
            "log_loss": float(log_loss(test_outcomes, probabilities, labels=[0, 1])),
        }
        reliability[name] = reliability_bins(test_outcomes, probabilities)
    return calibrated, {
        "split_sizes": {"train": len(training), "calibration": len(calibration), "test": len(test)},
        "training_win_rate": training_win_rate,
        "metrics": metrics,
        "reliability": reliability,
    }


def save_model(model: CalibratedClassifierCV, report: dict, output_dir: Path, seed: int) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    model_path = output_dir / f"{MODEL_VERSION}.joblib"
    joblib.dump(model, model_path, compress=3)
    metadata = {
        "version": MODEL_VERSION,
        "features": list(FEATURE_COLUMNS),
        "training_date": datetime.now(UTC).date().isoformat(),
        "seed": seed,
        "data_source": "synthetic",
        "sha256": model_sha256(model_path),
        **report,
    }
    model_path.with_suffix(".json").write_text(json.dumps(metadata, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    return model_path


def print_report(report: dict) -> None:
    print("Synthetic held-out test metrics")
    print("| Predictor | ROC-AUC | Brier score | Log loss |\n| --- | ---: | ---: | ---: |")
    for name, metrics in report["metrics"].items():
        print(f"| {name} | {metrics['roc_auc']:.4f} | {metrics['brier_score']:.4f} | {metrics['log_loss']:.4f} |")

    print("\n| Probability bin | Baseline n | Mean p | Win rate | Model n | Mean p | Win rate |")
    print("| --- | ---: | ---: | ---: | ---: | ---: | ---: |")
    for baseline, model in zip(report["reliability"]["baseline"], report["reliability"]["model"], strict=True):
        cells = [baseline["bin"]]
        for row in (baseline, model):
            cells.append(str(row["count"]))
            for field in ("mean_probability", "observed_win_rate"):
                value = row[field]
                cells.append(f"{value:.4f}" if value is not None else "—")
        print("| " + " | ".join(cells) + " |")


def main() -> None:
    parser = argparse.ArgumentParser(description="Train and evaluate on synthetic disputes.")
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    parser.add_argument("--output-dir", type=Path, default=Path("models"))
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    args = parser.parse_args()
    model, report = train_and_evaluate(pd.read_csv(args.dataset), args.seed)
    print_report(report)
    print(f"\nSaved {save_model(model, report, args.output_dir, args.seed)} and its metadata.")


if __name__ == "__main__":
    main()
