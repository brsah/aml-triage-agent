"""Relative-feature experiment tests (T96-T97); no downloads."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
from ml.train import dataset, leave_one_out, relative_report, with_relative

from argus.config import Settings
from argus.ml.relative import HISTORY, RELATIVE, history


def test_t96_relative_features_ignore_the_scale_of_the_data() -> None:
    """T96: multiplying every amount-based feature leaves the relative features unchanged, peers
    are ranked only within their own population, and bursts match a hand calculation."""
    x, y = dataset(3, 80, 40, Settings(_env_file=None))
    one = pd.Series(0, index=x.index)
    base = with_relative(x, y, one)
    money = [c for c in x if c.startswith("volume_") or c == "high_risk_amount"]
    scaled = with_relative(x.assign(**{c: x[c] * 50 for c in money}), y, one)
    assert np.allclose(base[RELATIVE], scaled[RELATIVE])
    assert not base[RELATIVE].isna().any(axis=None)
    pair = with_relative(pd.concat([x, x]), pd.concat([y, y]), pd.concat([one, one + 1]))
    assert np.allclose(pair[RELATIVE].iloc[: len(x)], base[RELATIVE])

    days = [0, 1, 13]  # two weeks: 300 then 100, so the busiest week is 1.5x the average
    stamps = pd.Timestamp("2026-01-01 09:00") + pd.to_timedelta(days, unit="D")
    view = pd.DataFrame({"account_id": "A", "timestamp": stamps, "amount": [100.0, 200.0, 100.0]})
    assert history(view).loc["A", HISTORY].tolist() == pytest.approx([1.5, 4 / 3])


def test_t97_leave_one_out_never_trains_on_the_held_out_source() -> None:
    """T97: changing the held-out source's training rows cannot change its result, and the
    report lists every held-out dataset with both feature sets."""
    s = Settings(_env_file=None)
    frames = {}
    for seed, name in ((1, "synthetic"), (2, "Tide"), (3, "CHASE-AML")):
        x, y = dataset(seed, 120, 40, s)
        rows = with_relative(x, y, pd.Series(0, index=x.index))
        frames[name] = (rows, rows)
    results = leave_one_out(frames)
    rows = frames["Tide"][0]
    flipped = {**frames, "Tide": (rows.assign(label=1 - rows["label"]), rows)}
    assert leave_one_out(flipped)["Tide"] == results["Tide"]
    report = relative_report(results)
    assert all(f"| {name} | relative |" in report for name in frames)
    assert "No model is saved" in report
