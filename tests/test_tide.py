"""Tide loader and training tests (T90-T92) on a tiny Tide-shaped dataset; no downloads."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from ml import tide
from ml.train import held_out, tide_dataset, tide_split, train, train_tide

from argus.config import Settings
from argus.ml.scorer import RiskScorer

N_OWNERS = 60


def _write_tide(directory: Path) -> None:
    """60 owners with one bank account and one cash wallet each; every 4th owner launders."""
    rng = np.random.default_rng(3)
    nodes, owned, txns = [], [], []
    for i in range(N_OWNERS):
        person, bank, wallet = f"individual_{i}", f"account_{i}", f"account_{1000 + i}"
        country = "DE" if i % 2 else "KY"
        nodes += [
            (person, "NodeType.INDIVIDUAL", None, country, None),
            (bank, "NodeType.ACCOUNT", "Current", country, "2025-01-01 00:00:00"),
            (wallet, "NodeType.ACCOUNT", "AccountCategory.CASH", country, None),
        ]
        owned += [(person, bank), (person, wallet)]
        for day in range(0, 360, 6):
            stamp = str(pd.Timestamp("2025-01-01 10:00") + pd.Timedelta(days=day))
            peer = f"account_{int(rng.integers(0, N_OWNERS))}"
            txns.append((bank, peer, float(rng.uniform(5, 90)), False, stamp, "PAYMENT"))
            if i % 4 == 0 and day % 30 == 0:
                txns.append((person, bank, 9_400.0, True, stamp, "DEPOSIT"))
            elif i % 4 == 1 and day % 60 == 0:
                txns.append((wallet, bank, 300.0, False, stamp, "DEPOSIT"))
    columns = ["node_id", "node_type", "account_category", "country_code", "creation_date"]
    pd.DataFrame(nodes, columns=columns).to_csv(directory / tide.NODES, index=False)
    pd.DataFrame(owned, columns=["src", "dest"]).to_csv(directory / tide.OWNERSHIP, index=False)
    columns = ["src", "dest", "amount", "is_fraudulent", "timestamp", "transaction_type"]
    frame = pd.DataFrame(txns, columns=columns)
    frame["transaction_type"] = "TransactionType." + frame["transaction_type"]
    frame.to_csv(directory / tide.TRANSACTIONS, index=False)


@pytest.fixture(scope="module")
def tide_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    directory = tmp_path_factory.mktemp("tide")
    _write_tide(directory)
    return directory


def test_t90_loader_is_label_free_and_hides_the_deposit_artefact(tide_dir: Path) -> None:
    """T90: the loader exposes no label, skips cash wallets, resolves owners, and gives normal
    and suspicious deposits the same counterparty, channel and country."""
    accounts, txns = tide.load_accounts(tide_dir), tide.load_transactions(tide_dir)
    assert len(accounts) == N_OWNERS
    assert accounts.set_index("account_id").loc["account_7", "owner"] == "individual_7"
    assert "is_fraudulent" not in txns
    view = tide.account_view(txns, accounts, tide_dir)
    assert "is_fraudulent" not in view
    cash = view[view["channel"] == "cash"]
    assert set(cash["amount"]) == {300.0, 9_400.0}  # normal and suspicious deposits
    assert set(cash["counterparty"]) == {tide.CASH} and set(cash["country"]) == {tide.HOME}
    assert set(cash["direction"]) == {"in"}
    paid = view[view["channel"] == "card"]
    same = (
        paid["account_id"].str[8:].astype(int) % 2 == paid["counterparty"].str[8:].astype(int) % 2
    )
    assert paid.loc[same, "country"].eq(tide.HOME).all()
    assert paid.loc[~same, "country"].isin(["KY", "DE"]).all()


def test_t91_split_separates_owners_and_time(tide_dir: Path) -> None:
    """T91: no owner is in both splits, every test window is later than training, and labels
    follow suspicious transactions."""
    data = tide_dataset(tide_dir, Settings(_env_file=None))
    x_train, x_test = tide_split(data)
    assert len(x_train) and len(x_test)
    assert not set(x_train["owner"]) & set(x_test["owner"])
    assert x_train["window"].max() < x_test["window"].min()
    launderers = {f"account_{i}" for i in range(0, N_OWNERS, 4)}
    assert set(data.index[data["label"] == 1]) == launderers
    owners = pd.Series([f"o{i}" for i in range(5_000)])
    assert held_out(owners).mean() == pytest.approx(0.2, abs=0.03)
    assert held_out(owners).equals(held_out(owners))


def test_t92_tide_training_reports_and_keeps_the_live_model(tide_dir: Path, tmp_path: Path) -> None:
    """T92: training writes a loadable model and a four-way report to its own directory, leaves
    the live model byte-identical, and refuses to overwrite it."""
    live = tmp_path / "live"
    train(live, train_seeds=[1], test_seed=9, n_accounts=100, days=40)
    before = {p.name: p.read_bytes() for p in live.iterdir()}
    results = train_tide(tide_dir, tmp_path / "tide", live)
    assert len(results) == 4 and results["Tide model on Tide"]["roc_auc"] > 0.9
    assert {p.name: p.read_bytes() for p in live.iterdir()} == before
    assert "CC BY 4.0" in RiskScorer.load(tmp_path / "tide").meta.data
    assert "not used at runtime" in (tmp_path / "tide" / "report.md").read_text()
    with pytest.raises(ValueError, match="live model"):
        train_tide(tide_dir, live, live)
