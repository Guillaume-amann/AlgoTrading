"""Write the CSV files the C++ tools read, from Supabase, into AlgoTrading/Database/cache/.

    python3 AlgoTrading/Database/src/app/export_cache.py                    # options of AAPL
    python3 AlgoTrading/Database/src/app/export_cache.py --underlying MSFT

    Universe.csv   the last 252 adjusted closes of every priced asset, one column per
                   symbol and Date last (Instruments: Stock / stockAnalysis)
    Call.csv       latest option-chain snapshot of --underlying:
    Put.csv          StockPrice,Strike,LastPrice,Maturity (years)  (Instruments: IVcalculator)

The cache is git-ignored and rebuilt by each run; Supabase holds the data.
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
from AlgoTrading.Database.src.core.connection import connect

CACHE = Path(__file__).resolve().parents[2] / "cache"   # AlgoTrading/Database/cache


def export_universe(conn, days: int) -> Path | None:
    start = pd.Timestamp.today().normalize() - pd.Timedelta(days=2 * days)   # calendar days, with room
    prices = store.load_prices(conn, start=start, field="adj_close")
    if prices.empty:
        print("Universe.csv: no prices stored yet")
        return None
    window = prices.ffill().bfill().tail(days).dropna(axis=1, how="all")
    table = window.assign(Date=window.index.strftime("%Y-%m-%d"))   # the C++ reader expects Date last
    path = CACHE / "Universe.csv"
    table.to_csv(path, index=False)
    print(f"Universe.csv: {window.shape[1]} assets x {len(table)} days, to {table['Date'].iloc[-1]}")
    return path


def export_options(conn, underlying: str) -> list[Path]:
    chain = store.load_option_chain(conn, underlying).dropna(subset=["underlying_price", "strike", "last_price"])
    chain = chain[chain["expiry"] > chain["quote_date"]]   # expiring on the quote date: no time value, no IV
    if chain.empty:
        print(f"Call.csv / Put.csv: no option quotes for {underlying} (sync_market_data.py --options {underlying})")
        return []
    out = pd.DataFrame({
        "option_type": chain["option_type"],
        "StockPrice": chain["underlying_price"],
        "Strike": chain["strike"],
        "LastPrice": chain["last_price"],
        "Maturity": ((chain["expiry"] - chain["quote_date"]).dt.days / 365.0).round(6),
    })
    paths = []
    for option_type, name in (("call", "Call.csv"), ("put", "Put.csv")):
        rows = out[out["option_type"] == option_type].drop(columns="option_type")
        rows.to_csv(CACHE / name, index=False)
        paths.append(CACHE / name)
    print(f"Call.csv / Put.csv: {underlying} quoted {chain['quote_date'].iloc[0]:%Y-%m-%d}, "
          f"{(out['option_type'] == 'call').sum()} calls, {(out['option_type'] == 'put').sum()} puts")
    return paths


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--underlying", default="AAPL", help="option chain to export (default AAPL)")
    ap.add_argument("--days", type=int, default=252, help="trading days in Universe.csv (default 252)")
    args = ap.parse_args(argv)

    CACHE.mkdir(parents=True, exist_ok=True)
    with connect() as conn:
        export_universe(conn, args.days)
        export_options(conn, args.underlying)


if __name__ == "__main__":
    main()
