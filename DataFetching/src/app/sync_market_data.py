"""Bring the Supabase market data up to date from Yahoo Finance.

    python3 AlgoTrading/DataFetching/src/app/sync_market_data.py                     # daily run
    python3 AlgoTrading/DataFetching/src/app/sync_market_data.py --add NVDA ASML.AS  # register assets first
    python3 AlgoTrading/DataFetching/src/app/sync_market_data.py --since 2024-01-01  # (re)load history from a date
    python3 AlgoTrading/DataFetching/src/app/sync_market_data.py --options AAPL      # also snapshot AAPL's options

1. --add: register new assets with their Yahoo metadata.
2. Fill in name, class, currency, exchange, country, sector and region for assets
   that have none yet (e.g. just imported); values already stored are kept. Then
   register the fund's benchmark and an exchange rate (EURUSD=X...) for every
   currency in use, so everything can be valued in EUR.
3. Prices for every active listed asset: from a week before the last stored day,
   or from DEFAULT_START for assets without history. When Yahoo's adjusted closes
   no longer match the stored ones (a dividend or split since the last run), that
   asset's whole history is reloaded so adj_close stays consistent.
4. --options: one snapshot of each underlying's option chain.
"""
from __future__ import annotations

import argparse
import datetime as dt
import sys
from pathlib import Path

root_dir = str(Path(__file__).resolve().parents[4])   # folder containing AlgoTrading/
if root_dir not in sys.path:
    sys.path.append(root_dir)

import pandas as pd

from AlgoTrading.Database.src.core import store
from AlgoTrading.Database.src.core.connection import connect
from AlgoTrading.DataFetching.src.core import yahoo

DEFAULT_START = "2024-01-01"
OVERLAP_DAYS = 7                      # re-download the last week: late corrections, adjustments
STALE_DAYS = 30                       # no price for this long: fetched in a batch of their own
PRICED_CLASSES = ["equity", "preferred", "etf", "fund", "index", "fx", "crypto", "future"]
ADJ_TOLERANCE = 1e-4                  # relative change in adj_close that means "history was re-adjusted"


def register(conn, symbols: list[str]) -> list[str]:
    """Add the symbols not yet in assets, with their metadata. Returns the ones added."""
    new = sorted(set(symbols) - set(store.asset_ids(conn, symbols)))
    if not new:
        return []
    meta = yahoo.fetch_metadata(new)
    store.upsert_assets(conn, meta)
    for symbol in sorted(set(new) - set(meta["symbol"])):
        print(f"  {symbol}: not added")
    return meta["symbol"].tolist()


def enrich(conn) -> int:
    """Fetch metadata for listed assets missing a name or a currency; never overwrite stored values."""
    assets = store.get_assets(conn, asset_classes=PRICED_CLASSES, active_only=True)
    todo = assets[(assets["name"].isna() | assets["currency"].isna())
                  & (assets["symbol"] != store.HOUSE_FUND)].set_index("symbol")
    if todo.empty:
        return 0
    print(f"Metadata for {len(todo)} assets")
    meta = yahoo.fetch_metadata(todo.index).set_index("symbol")
    for column in meta.columns:
        stored = todo[column].reindex(meta.index)
        if column == "asset_class":
            keep = stored != "equity"           # only replace the default class
        else:
            keep = stored.notna()
        meta.loc[keep, column] = None
    store.upsert_assets(conn, meta.reset_index())
    return len(meta)


def ensure_reference_assets(conn) -> list[str]:
    """Register what valuations need: the benchmark, and the rate of every currency in use."""
    currencies = store.get_assets(conn, active_only=True)["currency"].dropna().unique()
    wanted = {store.BENCHMARK} | {p for p in map(store.fx_pair, currencies) if p}
    return register(conn, sorted(wanted))


def readjusted(conn, fetched: pd.DataFrame) -> list[str]:
    """Symbols whose stored history no longer matches Yahoo's: a dividend (adj_close) or a
    split (close and adj_close) since the last run.

    Only completed days are compared: the last stored day may have been saved mid-session.
    """
    if fetched.empty:
        return []
    changed = set()
    for field in ("close", "adj_close"):
        new = fetched.pivot(index="date", columns="symbol", values=field)
        old = store.load_prices(conn, new.columns, start=new.index.min(), field=field)
        for symbol in new.columns.intersection(old.columns):
            b = old[symbol].dropna()
            a = new[symbol].reindex(b.index[b.index < b.index.max()])
            both = a.notna()
            if both.any() and ((a[both] / b[a.index][both] - 1).abs() > ADJ_TOLERANCE).any():
                changed.add(symbol)
    return sorted(changed)


def sync_prices(conn, symbols: list[str] | None = None, since: str | None = None) -> int:
    assets = store.get_assets(conn, symbols, asset_classes=PRICED_CLASSES, active_only=symbols is None)
    wanted = [s for s in assets["symbol"] if s != store.HOUSE_FUND]
    coverage = store.price_coverage(conn)

    if since:
        batches = [(wanted, since, False)]
    else:
        # assets without history; then the ones up to date; then stale ones (delisted, suspended),
        # kept apart so they don't drag everyone's download window back to their last price
        cutoff = dt.date.today() - dt.timedelta(days=STALE_DAYS)
        batches = [([s for s in wanted if s not in coverage], DEFAULT_START, False)]
        for group in ([s for s in wanted if s in coverage and coverage[s][1] >= cutoff],
                      [s for s in wanted if s in coverage and coverage[s][1] < cutoff]):
            if group:
                start = min(coverage[s][1] for s in group) - dt.timedelta(days=OVERLAP_DAYS)
                batches.append((group, start, True))

    stored = 0
    for batch, start, incremental in batches:
        if not batch:
            continue
        print(f"Prices for {len(batch)} assets from {pd.Timestamp(start):%Y-%m-%d}")
        fetched = yahoo.fetch_prices(batch, start)
        if incremental:
            again = readjusted(conn, fetched)
            if again:
                first = min(coverage[s][0] for s in again)
                print(f"  adjusted history changed for {', '.join(again)}: reloading from {first:%Y-%m-%d}")
                fetched = pd.concat([fetched[~fetched["symbol"].isin(again)], yahoo.fetch_prices(again, first)])
        stored += store.upsert_prices(conn, fetched)
        conn.commit()
        silent = sorted(set(batch) - set(fetched["symbol"]))
        if silent:
            print(f"  no prices from Yahoo for {', '.join(silent)}")
    return stored


def sync_options(conn, underlying: str, max_expiries: int | None) -> int:
    register(conn, [underlying])
    chain = yahoo.fetch_option_chain(underlying, max_expiries)
    if chain.empty:
        print(f"  {underlying}: no option chain on Yahoo")
        return 0
    n = store.upsert_option_chain(conn, underlying, chain)
    print(f"Options for {underlying}: {n} contracts, {chain['expiry'].nunique()} expiries, "
          f"quoted {chain['quote_date'].iloc[0]}")
    return n


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--add", nargs="+", default=[], metavar="SYMBOL", help="register these Yahoo symbols first")
    ap.add_argument("--symbols", nargs="+", metavar="SYMBOL", help="only sync these assets")
    ap.add_argument("--since", help="download prices from this date (YYYY-MM-DD) instead of incrementally")
    ap.add_argument("--options", nargs="+", default=[], metavar="SYMBOL", help="snapshot these option chains")
    ap.add_argument("--max-expiries", type=int, help="only the nearest N expiries of each chain")
    args = ap.parse_args(argv)

    with connect() as conn:
        if args.add:
            added = register(conn, args.add)
            print(f"Registered {len(added)} new assets" + (f": {', '.join(added)}" if added else ""))
        enrich(conn)
        added = ensure_reference_assets(conn)
        if added:
            print(f"Registered for valuations: {', '.join(added)}")
        conn.commit()
        n = sync_prices(conn, args.symbols, args.since)
        print(f"Stored {n} daily bars")
        for underlying in args.options:
            sync_options(conn, underlying, args.max_expiries)


if __name__ == "__main__":
    main()
