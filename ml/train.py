"""Offline XGBoost trainer for the account risk score (SPEC Section 5).

This and ``eval/`` are the only code that reads ground-truth labels. Sources:

* ``synthetic`` (default): the seeded generator; several datasets for training, one unseen
  dataset (different seed) for the holdout metrics.
* ``tide``: the public Tide dataset (``ml/tide.py``). Trains on the first 240 days of 80% of
  account owners, tests on later days of the other 20%, and compares with the live model.
  Writes to its own directory and never touches the live model.
* ``combined``: synthetic + Tide training data, equally weighted. Compared with the other two
  models on both held-out sets and on CHASE-AML (``ml/chase.py``), which no saved model trains on.
* ``relative``: experiment comparing the live (absolute) features with relative ones
  (``argus/ml/relative.py``), training on two datasets and testing on the third. Report only.
* ``shadow``: the candidate for shadow mode, relative features on synthetic + Tide data.

Run: ``make train``, ``make train-tide``, ``make train-combined``,
``make train-relative`` or ``make train-shadow``.
"""

from __future__ import annotations

import argparse
import hashlib
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pandas as pd
from xgboost import XGBClassifier

from argus.config import Settings
from argus.infrastructure.synthetic import SUSPICIOUS_PATTERNS, generate
from argus.ml.features import FEATURES, build_features
from argus.ml.relative import RELATIVE, history, relative_features
from argus.ml.scorer import ModelMetadata, RiskScorer, save_artifact
from ml import chase, tide

PARAMS = {
    "n_estimators": 300,
    "max_depth": 4,
    "learning_rate": 0.08,
    "subsample": 0.9,
    "colsample_bytree": 0.9,
    "min_child_weight": 2,
    "eval_metric": "aucpr",
    "tree_method": "hist",
    "random_state": 7,
    "n_jobs": 4,
}


WINDOW_DAYS = 60  # same look-back as the synthetic datasets the live model was trained on
TRAIN_WINDOWS, TEST_WINDOWS = (0, 1, 2, 3), (4, 5)
TEST_OWNER_SHARE = 0.2
SYNTHETIC_SEEDS = (1, 2, 3, 4, 5, 6)
CHASE_LABEL = "Is_suspicious"


def dataset(seed: int, n_accounts: int, days: int, s: Settings) -> tuple[pd.DataFrame, pd.Series]:
    """Features and binary labels (1 = planted suspicious typology) for one dataset."""
    data = generate(n_accounts=n_accounts, days=days, seed=seed)
    feats = build_features(
        data.transactions, data.accounts, s.high_risk_countries, s.structuring_threshold
    )
    feats = feats.join(history(data.transactions))
    labels = data.labels
    suspicious = set(labels.loc[labels["pattern"].isin(SUSPICIOUS_PATTERNS), "account_id"])
    y = pd.Series([int(a in suspicious) for a in feats.index], index=feats.index, name="label")
    feats.index = [f"s{seed}:{a}" for a in feats.index]
    y.index = feats.index
    return feats, y


def roc_auc(y: np.ndarray, p: np.ndarray) -> float:
    """Area under the ROC curve via the rank-sum (Mann-Whitney) statistic."""
    pos, neg = int(y.sum()), int(len(y) - y.sum())
    if pos == 0 or neg == 0:
        return float("nan")
    ranks = pd.Series(p).rank(method="average").to_numpy()
    return float((ranks[y == 1].sum() - pos * (pos + 1) / 2) / (pos * neg))


def average_precision(y: np.ndarray, p: np.ndarray) -> float:
    """Area under the precision-recall curve (step-wise average precision)."""
    order = np.argsort(-p, kind="stable")
    hits = y[order]
    if hits.sum() == 0:
        return float("nan")
    precision = np.cumsum(hits) / np.arange(1, len(hits) + 1)
    return float((precision * hits).sum() / hits.sum())


def threshold_metrics(y: np.ndarray, p: np.ndarray, cut: float = 0.5) -> dict[str, float]:
    """Precision and recall at a probability cut."""
    pred = p >= cut
    tp = int((pred & (y == 1)).sum())
    return {
        "precision_at_0_5": tp / max(int(pred.sum()), 1),
        "recall_at_0_5": tp / max(int(y.sum()), 1),
    }


def evaluate(y: np.ndarray, p: np.ndarray, top: int = 100) -> dict[str, float]:
    """Ranking and threshold metrics; ``prevalence`` is the average precision of guessing."""
    best = np.argsort(-p, kind="stable")[:top]
    metrics = {
        "roc_auc": roc_auc(y, p),
        "average_precision": average_precision(y, p),
        "prevalence": float(y.mean()),
        f"precision_top_{top}": float(y[best].mean()),
        **threshold_metrics(y, p),
    }
    return {k: round(v, 4) for k, v in metrics.items()} | {"test_positives": float(y.sum())}


def best_single_feature(x: pd.DataFrame, y: pd.Series) -> tuple[str, float]:
    """The feature that alone ranks best (either direction) and its ROC AUC.

    A value near 1 means the test set has a shortcut and says little about a model.
    """
    truth = y.to_numpy()
    scores = {f: roc_auc(truth, x[f].to_numpy(dtype=float)) for f in FEATURES}
    name = max(scores, key=lambda f: max(scores[f], 1 - scores[f]))
    return name, scores[name]


def balanced_weights(y: pd.Series, source: pd.Series) -> np.ndarray:
    """Row weights giving every source, and both classes within it, the same total weight."""
    group = pd.Series(source.to_numpy()).astype(str) + "|" + pd.Series(y.to_numpy()).astype(str)
    size = group.map(group.value_counts()).to_numpy(dtype=float)
    return np.asarray(len(group) / (group.nunique() * size))


def fit(x: pd.DataFrame, y: pd.Series) -> tuple[XGBClassifier, dict[str, object]]:
    """Fit the class-weighted classifier; returns it with the parameters used."""
    pos = max(int(y.sum()), 1)
    params = {**PARAMS, "scale_pos_weight": round((len(y) - pos) / pos, 3)}
    model = XGBClassifier(**params)
    model.fit(x[FEATURES].to_numpy(), y.to_numpy())
    return model, params


def held_out(owners: pd.Series, share: float = TEST_OWNER_SHARE) -> pd.Series:
    """True for the stable, hash-chosen ``share`` of owners kept out of training."""
    buckets = owners.map(lambda o: int(hashlib.sha256(str(o).encode()).hexdigest()[:8], 16))
    return buckets % 1000 < share * 1000


def tide_dataset(directory: Path, s: Settings) -> pd.DataFrame:
    """One row per (account, 60-day window): FEATURES plus ``label``, ``window``, ``owner``.

    The label is 1 if the account sent or received a suspicious transaction in that window.
    Accounts without activity in a window are left out.
    """
    accounts, txns = tide.load_accounts(directory), tide.load_transactions(directory)
    illicit = pd.read_csv(directory / tide.TRANSACTIONS, usecols=["is_fraudulent"])["is_fraudulent"]
    owners = accounts.set_index("account_id")["owner"]
    age = (txns["timestamp"] - txns["timestamp"].min().normalize()).dt.days
    parts = []
    for window in (*TRAIN_WINDOWS, *TEST_WINDOWS):
        view = tide.account_view(txns[age // WINDOW_DAYS == window], accounts, directory)
        active = accounts[accounts["account_id"].isin(view["account_id"].unique())]
        feats = build_features(
            view, active, tide.HIGH_RISK, s.structuring_threshold, home_country=tide.HOME
        ).join(history(view))
        flagged = set(view.loc[illicit.to_numpy(dtype=bool)[view["row"]], "account_id"])
        parts.append(
            feats.assign(
                label=feats.index.isin(flagged).astype(int),
                window=window,
                owner=owners.reindex(feats.index),
            )
        )
    return pd.concat(parts)


def tide_split(data: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Train on early windows; test on later windows of owners never seen in training."""
    test_owner = held_out(data["owner"])
    train_rows = data["window"].isin(TRAIN_WINDOWS) & ~test_owner
    return data[train_rows], data[data["window"].isin(TEST_WINDOWS) & test_owner]


def train_tide(directory: Path, out: Path, live: Path) -> dict[str, dict[str, float]]:
    """Train on Tide, compare with the ``live`` model on Tide and synthetic data, and write
    the new artifact plus ``report.md`` to ``out``. Returns the metrics of each comparison."""
    if out.resolve() == live.resolve():
        raise ValueError("--out must differ from the live model directory")
    s = Settings(_env_file=None)
    train_rows, test_rows = tide_split(tide_dataset(directory, s))
    model, params = fit(train_rows, train_rows["label"])
    x_syn, y_syn = dataset(42, 500, 60, s)
    current = RiskScorer.load(live)
    results: dict[str, dict[str, float]] = {}
    for data_name, x, y in (("Tide", test_rows, test_rows["label"]), ("synthetic", x_syn, y_syn)):
        truth = y.to_numpy()
        results[f"live model on {data_name}"] = evaluate(
            truth, current.score(x).to_numpy(dtype=float) / 100
        )
        proba = model.predict_proba(x[FEATURES].to_numpy())[:, 1]
        results[f"Tide model on {data_name}"] = evaluate(truth, proba)
    now = datetime.now(UTC)
    meta = ModelMetadata(
        version=now.strftime("%Y%m%d%H%M%S"),
        trained_at=now.isoformat(),
        features=FEATURES,
        n_train=len(train_rows),
        n_test=len(test_rows),
        metrics=results["Tide model on Tide"],
        params=params,
        data="Tide HI (zenodo.org/records/20591329, CC BY 4.0); 60-day account windows, "
        "train days 0-239 of 80% of owners, test days 240-359 of the other 20%",
    )
    save_artifact(model, meta, out)
    (out / "report.md").write_text(
        tide_report(meta, train_rows, results, model.feature_importances_.tolist())
    )
    return results


def chase_labels(view: pd.DataFrame) -> pd.Series:
    """1 for accounts with any suspicious transaction in the period (same rule as Tide)."""
    return view.groupby("account_id")[CHASE_LABEL].max().astype(int)


def chase_dataset(directory: Path, s: Settings) -> tuple[pd.DataFrame, pd.Series]:
    """CHASE-AML test set: features and labels of sampled accounts over the first 60 days."""
    view = chase.account_view(directory, WINDOW_DAYS, extra=[CHASE_LABEL])
    accounts = pd.DataFrame({"account_id": view["account_id"].unique()})
    feats = build_features(
        view, accounts, chase.HIGH_RISK, s.structuring_threshold, home_country=chase.HOME
    ).join(history(view))
    return feats, chase_labels(view).reindex(feats.index)


def train_combined(
    tide_dir: Path, chase_dir: Path, out: Path, live: Path
) -> dict[str, dict[str, dict[str, float]]]:
    """Train one model on synthetic + Tide data and compare it with the live and Tide models.

    CHASE-AML is only ever a test set. Returns ``{test set: {model: metrics}}``.
    """
    if out.resolve() in (live.resolve(), (live / "tide").resolve()):
        raise ValueError("--out must differ from the existing model directories")
    s = Settings(_env_file=None)
    own = [dataset(seed, 500, WINDOW_DAYS, s) for seed in SYNTHETIC_SEEDS]
    tide_train, tide_test = tide_split(tide_dataset(tide_dir, s))
    x = pd.concat([*(f for f, _ in own), tide_train[FEATURES]])
    y = pd.concat([*(labels for _, labels in own), tide_train["label"]])
    source = pd.Series(["tide"] * len(x), index=range(len(x)))
    source.iloc[: sum(len(f) for f, _ in own)] = "synthetic"
    model = XGBClassifier(**PARAMS)
    model.fit(x[FEATURES].to_numpy(), y.to_numpy(), sample_weight=balanced_weights(y, source))
    now = datetime.now(UTC)
    meta = ModelMetadata(
        version=now.strftime("%Y%m%d%H%M%S"),
        trained_at=now.isoformat(),
        features=FEATURES,
        n_train=len(x),
        n_test=len(tide_test),
        metrics={},
        params={**PARAMS, "sample_weight": "equal per source and class"},
        data=f"synthetic seeds {list(SYNTHETIC_SEEDS)} + Tide HI training split",
    )
    models = {
        "live": RiskScorer.load(live),
        "Tide-only": RiskScorer.load(live / "tide"),
        "combined": RiskScorer(model, meta),
    }
    tests = {
        "synthetic": dataset(42, 500, WINDOW_DAYS, s),
        "Tide": (tide_test[FEATURES], tide_test["label"]),
        "CHASE-AML": chase_dataset(chase_dir, s),
    }
    results = {
        test: {
            name: evaluate(yt.to_numpy(), scorer.score(xt).to_numpy(dtype=float) / 100)
            for name, scorer in models.items()
        }
        for test, (xt, yt) in tests.items()
    }
    meta.metrics = {
        f"{test}: {k}": v
        for test, by_model in results.items()
        for k, v in by_model["combined"].items()
    }
    shortcuts = {test: best_single_feature(xt, yt) for test, (xt, yt) in tests.items()}
    save_artifact(model, meta, out)
    (out / "report.md").write_text(combined_report(meta, results, shortcuts), newline="\n")
    return results


def combined_report(
    meta: ModelMetadata,
    results: dict[str, dict[str, dict[str, float]]],
    shortcuts: dict[str, tuple[str, float]],
) -> str:
    """Markdown report: every model on every test set."""
    names = list(next(iter(next(iter(results.values())).values())))
    lines = [
        "# Combined risk model report (generated by `ml/train.py --source combined`)",
        "",
        f"Version {meta.version}. Training data: {meta.data} ({meta.n_train} rows, both sources "
        "weighted equally). CHASE-AML was never used for training.",
        "",
        "| Test set | Model | " + " | ".join(names) + " |",
        "|---" * (len(names) + 2) + "|",
        *[
            f"| {test} | {name} | " + " | ".join(f"{m[k]:g}" for k in names) + " |"
            for test, by_model in results.items()
            for name, m in by_model.items()
        ],
        "",
        "Best single feature per test set (ROC AUC of the raw feature; near 0 or 1 means the "
        "test set can be solved without a model): "
        + "; ".join(f"{test}: {name} {auc:.3f}" for test, (name, auc) in shortcuts.items())
        + ".",
        "",
        "CHASE-AML test rows: a hash-chosen 5% of accounts over the first 60 days, positive if the "
        "account sent or received any suspicious transaction (the same rule as Tide).",
        "",
        "`prevalence` is the average precision that random guessing would reach. All three "
        "datasets are synthetic, so these numbers are not evidence of performance on real bank "
        "data. This model is not used at runtime.",
        "",
        "Data credit (CC BY 4.0; changes: converted to per-account features): Tide, "
        "https://zenodo.org/records/20591329; CHASE-AML, https://zenodo.org/records/24242392.",
    ]
    return "\n".join(lines) + "\n"


def with_relative(x: pd.DataFrame, y: pd.Series, population: pd.Series) -> pd.DataFrame:
    """Absolute and relative features plus ``label`` in one table."""
    extra = relative_features(x, population).drop(columns=FEATURES, errors="ignore")
    columns = {str(name): extra[name].to_numpy() for name in extra}
    return x[FEATURES].assign(**columns, label=y.to_numpy())


Folds = dict[str, dict[str, dict[str, dict[str, float]]]]


def leave_one_out(sources: dict[str, tuple[pd.DataFrame, pd.DataFrame]]) -> Folds:
    """Train on all sources but one, for each feature set, and test on every source.

    ``sources`` maps a name to (training rows, test rows). Returns
    ``{held-out source: {feature set: {tested source: metrics}}}``.
    """
    results: Folds = {}
    for held in sources:
        seen = {name: pair[0] for name, pair in sources.items() if name != held}
        rows = pd.concat(seen.values(), ignore_index=True)
        origin = pd.Series([name for name, frame in seen.items() for _ in range(len(frame))])
        weights = balanced_weights(rows["label"], origin)
        results[held] = {}
        for kind, columns in (("absolute", FEATURES), ("relative", RELATIVE)):
            model = XGBClassifier(**PARAMS)
            model.fit(rows[columns].to_numpy(), rows["label"].to_numpy(), sample_weight=weights)
            results[held][kind] = {
                name: evaluate(
                    test["label"].to_numpy(), model.predict_proba(test[columns].to_numpy())[:, 1]
                )
                for name, (_, test) in sources.items()
            }
    return results


def relative_sources(
    tide_dir: Path, chase_dir: Path
) -> dict[str, tuple[pd.DataFrame, pd.DataFrame]]:
    """(training rows, test rows) of all three datasets with both feature sets."""
    s = Settings(_env_file=None)

    def synthetic(seeds: tuple[int, ...]) -> pd.DataFrame:
        frames = []
        for seed in seeds:
            x, y = dataset(seed, 500, WINDOW_DAYS, s)
            frames.append(with_relative(x, y, pd.Series(seed, index=x.index)))
        return pd.concat(frames)

    everyone = tide_dataset(tide_dir, s)
    ranked = with_relative(everyone, everyone["label"], everyone["window"])
    ranked = ranked.assign(window=everyone["window"].to_numpy(), owner=everyone["owner"].to_numpy())
    chase_x, chase_y = chase_dataset(chase_dir, s)
    chase_rows = with_relative(chase_x, chase_y, pd.Series(0, index=chase_x.index))
    return {
        "synthetic": (synthetic(SYNTHETIC_SEEDS), synthetic((42,))),
        "Tide": tide_split(ranked),
        "CHASE-AML": (chase_rows, chase_rows),
    }


def fit_shadow(
    train_rows: dict[str, pd.DataFrame], out: Path, data: str
) -> tuple[XGBClassifier, ModelMetadata]:
    """Train the candidate on relative features and save it to ``out``."""
    rows = pd.concat(train_rows.values(), ignore_index=True)
    origin = pd.Series([name for name, frame in train_rows.items() for _ in range(len(frame))])
    model = XGBClassifier(**PARAMS)
    weights = balanced_weights(rows["label"], origin)
    model.fit(rows[RELATIVE].to_numpy(), rows["label"].to_numpy(), sample_weight=weights)
    now = datetime.now(UTC)
    meta = ModelMetadata(
        version=f"shadow-{now:%Y%m%d%H%M%S}",
        trained_at=now.isoformat(),
        features=RELATIVE,
        n_train=len(rows),
        n_test=0,
        metrics={},
        params={**PARAMS, "sample_weight": "equal per source and class"},
        data=data,
    )
    save_artifact(model, meta, out)
    return model, meta


def train_shadow(
    tide_dir: Path, chase_dir: Path, out: Path, live: Path
) -> dict[str, dict[str, dict[str, float]]]:
    """Train the shadow candidate and compare it with the live model on all three datasets."""
    if out.resolve() == live.resolve():
        raise ValueError("--out must differ from the live model directory")
    sources = relative_sources(tide_dir, chase_dir)
    data = f"synthetic seeds {list(SYNTHETIC_SEEDS)} + Tide HI training split; relative features"
    model, meta = fit_shadow({n: sources[n][0] for n in ("synthetic", "Tide")}, out, data)
    current = RiskScorer.load(live)
    results = {}
    for name, (_, test) in sources.items():
        truth = test["label"].to_numpy()
        results[name] = {
            "live": evaluate(truth, current.score(test).to_numpy(dtype=float) / 100),
            "candidate": evaluate(truth, model.predict_proba(test[RELATIVE].to_numpy())[:, 1]),
        }
    names = list(results["Tide"]["live"])
    lines = [
        "# Shadow candidate report (generated by `ml/train.py --source shadow`)",
        "",
        f"Version {meta.version}. Training data: {meta.data} ({meta.n_train} rows). "
        "Only used for comparison in shadow mode, never in investigations.",
        "",
        "| Test set | Model | " + " | ".join(names) + " |",
        "|---" * (len(names) + 2) + "|",
        *[
            f"| {test} | {kind} | " + " | ".join(f"{m[k]:g}" for k in names) + " |"
            for test, kinds in results.items()
            for kind, m in kinds.items()
        ],
        "",
        "The candidate never trained on CHASE-AML. All datasets are synthetic: these numbers are "
        "not evidence of performance on real bank data.",
        "",
        "Data credit (CC BY 4.0; changes: converted to per-account features): Tide, "
        "https://zenodo.org/records/20591329; CHASE-AML, https://zenodo.org/records/24242392.",
    ]
    (out / "report.md").write_text("\n".join(lines) + "\n", newline="\n")
    return results


def relative_experiment(tide_dir: Path, chase_dir: Path, out: Path) -> Folds:
    """Compare absolute and relative features across datasets; writes ``out/report.md`` only."""
    results = leave_one_out(relative_sources(tide_dir, chase_dir))
    out.mkdir(parents=True, exist_ok=True)
    (out / "report.md").write_text(relative_report(results), newline="\n")
    return results


def relative_report(results: Folds) -> str:
    """Markdown report: the unseen-dataset table first, then the datasets trained on."""

    def row(first: str, kind: str, m: dict[str, float]) -> str:
        keys = ("roc_auc", "average_precision", "prevalence", "precision_top_100")
        return f"| {first} | {kind} | " + " | ".join(f"{m[k]:g}" for k in keys) + " |"

    head = "| {} | Features | roc_auc | average_precision | prevalence | precision_top_100 |"
    unseen = [
        row(held, kind, tests[held])
        for held, kinds in results.items()
        for kind, tests in kinds.items()
    ]
    seen = [
        row(f"{name} (model without {held})", kind, tests[name])
        for held, kinds in results.items()
        for name in results
        if name not in (held, "CHASE-AML")
        for kind, tests in kinds.items()
    ]
    lines = [
        "# Relative-feature experiment (generated by `ml/train.py --source relative`)",
        "",
        "Each model is trained on two datasets (equal weight) and tested on the third. "
        "`absolute` are the live model's features; `relative` are from `argus/ml/relative.py`. "
        "Same model settings for all. No model is saved.",
        "",
        "## Unseen dataset",
        "",
        head.format("Tested on (never trained on)"),
        "|---|---|---|---|---|---|",
        *unseen,
        "",
        "## Datasets trained on (held-out rows)",
        "",
        head.format("Tested on"),
        "|---|---|---|---|---|---|",
        *seen,
        "",
        "CHASE-AML has no separate held-out rows, so it is listed only as an unseen dataset. "
        "`prevalence` is the average precision of random guessing. All datasets are synthetic: "
        "these numbers are not evidence of performance on real bank data.",
        "",
        "Data credit (CC BY 4.0; changes: converted to per-account features): Tide, "
        "https://zenodo.org/records/20591329; CHASE-AML, https://zenodo.org/records/24242392.",
    ]
    return "\n".join(lines) + "\n"


def tide_report(
    meta: ModelMetadata,
    train_rows: pd.DataFrame,
    results: dict[str, dict[str, float]],
    importance: list[float],
) -> str:
    """Markdown report comparing both models on both test sets."""
    names = list(next(iter(results.values())))
    ranked = sorted(zip(FEATURES, importance, strict=True), key=lambda kv: -kv[1])
    lines = [
        "# Tide risk model report (generated by `ml/train.py --source tide`)",
        "",
        f"Version {meta.version}. Data: {meta.data}.",
        "",
        f"Training rows: {meta.n_train} account windows, {int(train_rows['label'].sum())} "
        f"positive. Test rows: {meta.n_test}.",
        "",
        "| Comparison | " + " | ".join(names) + " |",
        "|---" * (len(names) + 1) + "|",
        *[
            f"| {name} | " + " | ".join(f"{m[k]:g}" for k in names) + " |"
            for name, m in results.items()
        ],
        "",
        "`prevalence` is the average precision that random guessing would reach. Tide is "
        "synthetic, so these numbers are not evidence of performance on real bank data. This "
        "model is not used at runtime.",
        "",
        "Feature importance (gain-based, top 10):",
        "",
        *[f"- {name}: {weight:.3f}" for name, weight in ranked[:10]],
        "",
        "Data credit: Tide AML dataset, https://zenodo.org/records/20591329, CC BY 4.0. "
        "Changes: converted to per-account features.",
    ]
    return "\n".join(lines) + "\n"


def train(
    out: Path,
    train_seeds: list[int],
    test_seed: int,
    n_accounts: int = 500,
    days: int = 60,
) -> ModelMetadata:
    """Train, evaluate on the unseen dataset, and write the artifact + report."""
    s = Settings(_env_file=None)
    parts = [dataset(seed, n_accounts, days, s) for seed in train_seeds]
    x_train = pd.concat([f for f, _ in parts])
    y_train = pd.concat([y for _, y in parts])
    x_test, y_test = dataset(test_seed, n_accounts, days, s)
    model, params = fit(x_train, y_train)
    proba = model.predict_proba(x_test[FEATURES].to_numpy())[:, 1]
    yt = y_test.to_numpy()
    metrics = {
        "roc_auc": round(roc_auc(yt, proba), 4),
        "average_precision": round(average_precision(yt, proba), 4),
        **{k: round(v, 4) for k, v in threshold_metrics(yt, proba).items()},
        "test_positives": float(yt.sum()),
    }
    meta = ModelMetadata(
        version=datetime.now(UTC).strftime("%Y%m%d%H%M%S"),
        trained_at=datetime.now(UTC).isoformat(),
        features=FEATURES,
        n_train=len(y_train),
        n_test=len(y_test),
        metrics=metrics,
        params=params,
        data=f"synthetic generator; train seeds {train_seeds}, test seed {test_seed}, "
        f"{n_accounts} accounts x {days} days each",
    )
    save_artifact(model, meta, out)
    importance = sorted(
        zip(FEATURES, model.feature_importances_.tolist(), strict=True), key=lambda kv: -kv[1]
    )
    lines = [
        "# Risk model report (generated by `ml/train.py`)",
        "",
        f"Version {meta.version}. Data: {meta.data}.",
        "",
        "Holdout metrics on the unseen synthetic dataset (not production performance):",
        "",
        "| Metric | Value |",
        "|---|---|",
        *[f"| {k} | {v} |" for k, v in metrics.items()],
        "",
        "Caveat: the generator plants typologies that differ strongly from normal accounts "
        "(especially in volume), so near-perfect separation here is expected and says nothing "
        "about performance on real bank data. Validate on labelled production outcomes "
        "(e.g. analyst dispositions) before relying on the score.",
        "",
        "Feature importance (gain-based, top 10):",
        "",
        *[f"- {name}: {weight:.3f}" for name, weight in importance[:10]],
    ]
    (out / "report.md").write_text("\n".join(lines) + "\n")
    return meta


def main() -> None:
    """CLI entry point."""
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--source",
        choices=["synthetic", "tide", "combined", "relative", "shadow"],
        default="synthetic",
    )
    ap.add_argument("--out", type=Path, help="default: models, or models/<source>")
    ap.add_argument("--live", type=Path, default=Path("models"), help="model to compare with")
    ap.add_argument("--tide-dir", type=Path, default=Path("data/external/tide"))
    ap.add_argument("--chase-dir", type=Path, default=Path("data/external/chase"))
    ap.add_argument("--train-seeds", type=int, nargs="+", default=[1, 2, 3, 4, 5, 6])
    ap.add_argument("--test-seed", type=int, default=42)
    ap.add_argument("--accounts", type=int, default=500)
    ap.add_argument("--days", type=int, default=60)
    a = ap.parse_args()
    if a.source == "tide":
        tide.download(a.tide_dir)
        out = a.out or a.live / "tide"
        for name, metrics in train_tide(a.tide_dir, out, a.live).items():
            print(f"{name}: {metrics}")
        return
    if a.source in ("combined", "relative", "shadow"):
        tide.download(a.tide_dir)
        chase.download(a.chase_dir)
    if a.source == "shadow":
        train_shadow(a.tide_dir, a.chase_dir, a.out or a.live / "shadow", a.live)
        return
    if a.source == "relative":
        relative_experiment(a.tide_dir, a.chase_dir, a.out or a.live / "relative")
        return
    if a.source == "combined":
        out = a.out or a.live / "combined"
        for test, by_model in train_combined(a.tide_dir, a.chase_dir, out, a.live).items():
            for name, metrics in by_model.items():
                print(f"{test} | {name}: {metrics}")
        return
    out = a.out or Path("models")
    meta = train(out, a.train_seeds, a.test_seed, a.accounts, a.days)
    print(f"wrote {out} (version {meta.version}): {meta.metrics}")


if __name__ == "__main__":
    main()
