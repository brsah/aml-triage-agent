"""Runtime risk scorer: loads the trained XGBoost artifact and turns features into 0-100.

Never reads labels. The artifact is ``<dir>/risk_model.json`` (XGBoost native JSON) plus
``<dir>/risk_model.meta.json`` (feature list, version, training metrics) written by
``ml/train.py``. A feature-list mismatch refuses to score rather than silently mis-scoring.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pandas as pd
from pydantic import BaseModel

from argus.ml.features import FEATURES

MODEL_FILE = "risk_model.json"
META_FILE = "risk_model.meta.json"


class ModelMetadata(BaseModel):
    """What was trained, when, on what, and how well (holdout metrics from the trainer)."""

    version: str
    trained_at: str
    features: list[str]
    n_train: int
    n_test: int
    metrics: dict[str, float]
    params: dict[str, Any]
    data: str


class RiskScorer:
    """XGBoost classifier probability x 100, rounded to 2 decimals."""

    def __init__(self, model: Any, meta: ModelMetadata) -> None:
        if meta.features != FEATURES:
            raise ValueError("model was trained on a different feature list; retrain it")
        self._model = model
        self.meta = meta

    @classmethod
    def load(cls, directory: Path) -> RiskScorer:
        """Load the artifact from ``directory``."""
        from xgboost import XGBClassifier

        model = XGBClassifier()
        model.load_model(str(directory / MODEL_FILE))
        meta = ModelMetadata.model_validate_json((directory / META_FILE).read_text())
        return cls(model, meta)

    def score(self, features: pd.DataFrame) -> pd.Series:
        """Risk score in [0, 100] per row of ``features`` (index preserved)."""
        if features.empty:
            return pd.Series(dtype=float, name="risk_score")
        proba = self._model.predict_proba(features[FEATURES].to_numpy())[:, 1]
        return pd.Series((proba * 100).round(2), index=features.index, name="risk_score")


def save_artifact(model: Any, meta: ModelMetadata, directory: Path) -> None:
    """Write model + metadata (used by the trainer)."""
    directory.mkdir(parents=True, exist_ok=True)
    model.save_model(str(directory / MODEL_FILE))
    (directory / META_FILE).write_text(json.dumps(meta.model_dump(), indent=1))
