"""Load the old CSV store into Supabase, for the Guest demo client. One-off, safe to re-run.

    python3 AlgoTrading/Database/src/app/import_legacy.py                  # client = DEMO_CLIENT_EMAIL
    python3 AlgoTrading/Database/src/app/import_legacy.py --client someone@example.com other/folder

<folder>/assets.csv   symbol,region                   -> assets (region kept as given)
<folder>/trades.csv   date,symbol,quantity,amount     -> portfolio_trades of that client
                      (ISO dates; quantity in units or amount in the asset's currency;
                       negative = sell)

The client account must exist (Supabase: Authentication -> Users -> Add user).
The file replaces all of that client's trades, so don't re-run it once you have
recorded new ones. Symbols traded but missing from assets.csv are registered too.
Then fetch names and prices (assets without any price are backfilled from 2024-01-01):

    python3 AlgoTrading/DataFetching/src/app/sync_market_data.py
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

root_dir = str(Path(__file__).resolve().parents[4])   # folder containing AlgoTrading/
if root_dir not in sys.path:
    sys.path.append(root_dir)

import pandas as pd

from AlgoTrading.Database.src.core import store
from AlgoTrading.Database.src.core.connection import connect, demo_client

LEGACY = Path(__file__).resolve().parents[2] / "legacy"


def read_trades(path: Path) -> pd.DataFrame:
    raw = pd.read_csv(path, skipinitialspace=True)
    trades = pd.DataFrame({
        "symbol": raw["symbol"].str.strip(),
        "trade_date": pd.to_datetime(raw["date"], errors="coerce").dt.date,
        "quantity": pd.to_numeric(raw["quantity"], errors="coerce"),
        "amount": pd.to_numeric(raw["amount"], errors="coerce"),
    })
    bad = trades["trade_date"].isna() | (trades["quantity"].isna() & trades["amount"].isna())
    if bad.any():
        print(f"  {path.name}: skipping {bad.sum()} unreadable rows")
    return trades[~bad]


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder", nargs="?", type=Path, default=LEGACY)
    ap.add_argument("--client", help="email of the account that owns the trades (default: DEMO_CLIENT_EMAIL)")
    args = ap.parse_args(argv)
    client = args.client or demo_client()

    assets = pd.read_csv(args.folder / "assets.csv", skipinitialspace=True)
    trades = read_trades(args.folder / "trades.csv")
    traded = sorted(set(trades["symbol"]) - set(assets["symbol"]))
    assets = pd.concat([assets, pd.DataFrame({"symbol": traded})], ignore_index=True)

    with connect() as conn:
        store.client_id(conn, client)   # fail before writing anything if the account is missing
        store.upsert_assets(conn, assets)
        print(f"Assets: {len(assets)} registered ({len(traded)} found only in trades: {', '.join(traded) or '-'})")
        n = store.replace_trades(conn, client, trades)
        print(f"Trades: {n}, {trades['trade_date'].min()} .. {trades['trade_date'].max()}")
    print("Next: sync_market_data.py fills in names, classes and prices.")


if __name__ == "__main__":
    main()
