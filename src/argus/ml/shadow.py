"""Shadow scoring: a candidate model scored next to the live one, for comparison only.

Nothing here writes to a store, changes a live score, or can fail a live request: loading and
scoring errors are logged and swallowed. Off unless ``ARGUS_SHADOW_MODEL_DIR`` is set. The
candidate uses relative features, so the live scorer refuses to load its artifact.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import pandas as pd

from argus.ml.relative import RELATIVE, history, relative_features
from argus.ml.scorer import META_FILE, MODEL_FILE, ModelMetadata

log = logging.getLogger(__name__)


class ShadowScorer:
    """Candidate XGBoost model over ``RELATIVE`` features; probability x 100."""

    def __init__(self, model: Any, meta: ModelMetadata) -> None:
        if meta.features != RELATIVE:
            raise ValueError("candidate was trained on a different feature list; retrain it")
        self._model = model
        self.meta = meta

    @classmethod
    def load(cls, directory: Path) -> ShadowScorer:
        """Load the candidate artifact from ``directory``."""
        from xgboost import XGBClassifier

        model = XGBClassifier()
        model.load_model(str(directory / MODEL_FILE))
        text = (directory / META_FILE).read_text(encoding="utf-8")
        return cls(model, ModelMetadata.model_validate_json(text))

    def score(self, feats: pd.DataFrame, view: pd.DataFrame) -> pd.Series:
        """Score per account from the live (absolute) features and the account view."""
        if feats.empty or view.empty:
            return pd.Series(dtype=float, name="shadow_score")
        x = relative_features(feats.join(history(view)), pd.Series(0, index=feats.index))
        proba = self._model.predict_proba(x.to_numpy())[:, 1]
        return pd.Series((proba * 100).round(2), index=feats.index, name="shadow_score")


def load_shadow(directory: Path | None) -> ShadowScorer | None:
    """The candidate, or None when shadow mode is off or the artifact cannot be used."""
    if directory is None:
        return None
    try:
        return ShadowScorer.load(directory)
    except Exception:
        log.exception("shadow model not loaded; live scoring is unaffected")
        return None


def by_customer(by_account: pd.Series, accounts: pd.DataFrame) -> pd.Series:
    """Highest account score of each customer (the rule the live score uses)."""
    owner = accounts.set_index("account_id")["customer_id"]
    return by_account.groupby(owner.reindex(by_account.index).to_numpy()).max()


def compare(live: pd.Series, shadow: pd.Series, top: int = 100) -> dict[str, float]:
    """Agreement between two score series for the same customers. No customer ids."""
    both = pd.DataFrame({"live": live, "shadow": shadow}).dropna()
    if both.empty:
        return {"customers": 0.0}
    top = min(top, len(both))
    best = [set(both[c].sort_values(ascending=False, kind="stable").index[:top]) for c in both]
    ranks = both.rank()
    varied = bool((ranks.nunique() > 1).all())
    result = {
        "customers": float(len(both)),
        "mean_live": float(both["live"].mean()),
        "mean_shadow": float(both["shadow"].mean()),
        "mean_abs_difference": float((both["live"] - both["shadow"]).abs().mean()),
        "live_over_50": float((both["live"] >= 50).sum()),
        "shadow_over_50": float((both["shadow"] >= 50).sum()),
        "both_over_50": float((both >= 50).all(axis=1).sum()),
        f"top_{top}_overlap": len(best[0] & best[1]) / top,
    }
    if varied:
        result["rank_correlation"] = float(ranks["live"].corr(ranks["shadow"]))
    return {name: round(value, 4) for name, value in result.items()}


def log_shadow(
    scorer: ShadowScorer,
    live_version: str,
    live: dict[str, float],
    feats: pd.DataFrame,
    view: pd.DataFrame,
    accounts: pd.DataFrame,
) -> None:
    """Score with the candidate and log a summary. Never raises and never stores anything."""
    try:
        shadow = by_customer(scorer.score(feats, view), accounts)
        summary = compare(pd.Series(live, dtype=float), shadow)
        log.info(
            "shadow scoring",
            extra={"live_model": live_version, "shadow_model": scorer.meta.version, **summary},
        )
    except Exception:
        log.exception("shadow scoring failed; live scores are unaffected")
