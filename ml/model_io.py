import hashlib
import hmac
import io
import json
import re
from pathlib import Path

import joblib


def model_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_model(path: Path):
    """Load a local model only after checking it against trusted metadata."""
    model, _ = load_model_artifact(path)
    return model


def load_model_artifact(path: Path):
    metadata = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
    expected_hash = metadata.get("sha256") if isinstance(metadata, dict) else None
    if not isinstance(expected_hash, str) or re.fullmatch(r"[0-9a-f]{64}", expected_hash) is None:
        raise ValueError("Model metadata must contain a valid SHA-256 digest.")

    model_bytes = path.read_bytes()
    actual_hash = hashlib.sha256(model_bytes).hexdigest()
    if not hmac.compare_digest(actual_hash, expected_hash):
        raise ValueError("Model SHA-256 does not match its metadata.")

    # Deserialize the same bytes that were verified, even if the file has changed since the read.
    return joblib.load(io.BytesIO(model_bytes)), metadata
