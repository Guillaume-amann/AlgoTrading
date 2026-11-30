"""Publish the Demo account's real track record as the Inicio fund on the website.

    python3 AlgoTrading/PortfolioOptimisation/src/app/publish_track_record.py [--client EMAIL] [--dry-run]

From all of the client's trades and prices converted to EUR at each day's rate, it
replaces:

  fund_nav             the time-weighted NAV, base 100 on the first day invested, and
                       the benchmark (EUNL.DE, MSCI World in EUR) on the same base
  client_transactions  the Demo account's: the money its trades put in and out, as
                       subscriptions and redemptions at that NAV, plus EUR 10,000 at
                       inception and 5,000 a year ago (track_record.DEMO_SUBSCRIPTIONS)
  fund_holdings        today's positions, by value
flags that account as the Demo account (profiles.is_demo, what the public preview
shows), and gives every other client units at the new NAV (subscriptions dated before
the first NAV move to that day). The account defaults to DEMO_CLIENT_EMAIL.

Run it after sync_market_data.py; the Market data workflow does both every weekday.
It prints NAV levels and counts only: no money amounts end up in public CI logs.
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
from AlgoTrading.PortfolioOptimisation.src.core.positions import daily_holdings
from AlgoTrading.PortfolioOptimisation.src.core.track_record import current_weights, demo_subscriptions, rebase, unitise


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--client", help="email of the Demo account (default: DEMO_CLIENT_EMAIL)")
    ap.add_argument("--dry-run", action="store_true", help="compute and print, write nothing")
    args = ap.parse_args(argv)
    client = args.client or demo_client()
    eur = store.BASE_CURRENCY

    with connect() as conn:
        trades = store.load_trades(conn, client, currency=eur)
        if trades.empty:
            raise SystemExit("No trades for this client: run import_legacy.py first.")
        start = trades["trade_date"].min()
        symbols = sorted(trades["symbol"].unique())
        prices = store.load_prices(conn, symbols, start=start, field="adj_close", currency=eur)
        benchmark = store.load_prices(conn, [store.BENCHMARK], start=start, field="adj_close", currency=eur)
        missing = sorted(set(symbols) - set(prices.columns))
        if missing:
            print(f"No prices for {', '.join(missing)}: their trades are left out (sync_market_data.py).")

        prices = prices.sort_index().ffill().bfill()
        holdings = daily_holdings(trades, prices)
        nav, transactions = unitise(holdings, prices)
        dates = pd.DatetimeIndex(nav["date"])
        nav["benchmark"] = (rebase(benchmark[store.BENCHMARK], dates).to_numpy()
                            if store.BENCHMARK in benchmark else None)
        weights = current_weights(holdings, prices)
        transactions = (pd.concat([transactions, demo_subscriptions(nav)], ignore_index=True)
                        .sort_values("trade_date", kind="stable").reset_index(drop=True))

        first, last = nav.iloc[0], nav.iloc[-1]
        print(f"NAV {first['date']:%Y-%m-%d} {first['nav']:.2f} -> {last['date']:%Y-%m-%d} {last['nav']:.2f}"
              + (f"  (benchmark {last['benchmark']:.2f})" if pd.notna(last["benchmark"]) else "  (no benchmark prices)"))
        print(f"{len(nav)} NAV days, {len(transactions)} subscriptions/redemptions, {len(weights)} positions")
        if args.dry_run:
            conn.rollback()
            return

        store.publish_fund_nav(conn, nav)
        store.replace_client_transactions(conn, client, transactions)
        store.mark_demo_account(conn, client)
        moved, repriced = store.reprice_client_transactions(conn, except_client=client)
        store.publish_holdings(conn, weights, min_weight=1e-6)
    print(f"Published. Other clients: {repriced} transactions repriced at the new NAV, {moved} moved to its first day.")


if __name__ == "__main__":
    main()
