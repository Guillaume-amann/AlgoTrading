"""Positions rebuilt from a list of trades, and the performance of the portfolio they form.

Prices and trade amounts must be in one currency: load them with currency="EUR"
(Database.store.load_prices / load_trades) to mix EUR, USD and GBX lines precisely.
"""
from __future__ import annotations

import pandas as pd


def daily_holdings(trades: pd.DataFrame, prices: pd.DataFrame) -> pd.DataFrame:
    """Units held at the close of each day of `prices`, one column per symbol of `prices`.

    trades: symbol, trade_date, quantity, amount (as Database.store.load_trades returns).
    A trade counts from the first day of `prices` on or after its date. `quantity` is
    in units (negative = sell); when it is empty, `amount` (cash, negative = sale) is
    turned into units at that day's price. Symbols without a price column are skipped.
    """
    days = prices.index
    holdings = pd.DataFrame(0.0, index=days, columns=prices.columns)
    for t in trades.sort_values("trade_date", kind="stable").itertuples(index=False):
        if t.symbol not in holdings.columns:
            continue
        i = days.searchsorted(pd.Timestamp(t.trade_date))
        if i >= len(days):
            continue   # after the last price
        if pd.notna(t.quantity):
            units = float(t.quantity)
        elif pd.notna(t.amount):
            price = prices.iat[i, prices.columns.get_loc(t.symbol)]
            if not price > 0:
                continue
            units = float(t.amount) / price
        else:
            continue
        holdings.iloc[i:, holdings.columns.get_loc(t.symbol)] += units
    return holdings


def portfolio_value(holdings: pd.DataFrame, prices: pd.DataFrame) -> pd.Series:
    """Market value each day."""
    return (holdings * prices).sum(axis=1)


def external_flows(holdings: pd.DataFrame, prices: pd.DataFrame) -> pd.Series:
    """Money put in (+) or taken out (-) each day: the change in units, at that day's prices.
    A purchase paid from the portfolio's own cash nets to zero (asset +, cash -)."""
    return ((holdings - holdings.shift().fillna(0.0)) * prices).sum(axis=1)


def time_weighted_returns(holdings: pd.DataFrame, prices: pd.DataFrame) -> pd.Series:
    """Daily return of yesterday's holdings at today's prices, so money added or withdrawn
    is not counted as performance. NaN while the portfolio is empty."""
    held = holdings.shift()
    start_value = (held * prices.shift()).sum(axis=1)
    gain = (held * (prices - prices.shift())).sum(axis=1)
    return (gain / start_value.where(start_value > 0)).iloc[1:]
