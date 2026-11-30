"""The demo client's real portfolio, accounted for like a fund: a NAV per unit, and the money
put in or taken out as subscriptions and redemptions of units at that NAV.

With units bought at each day's NAV, units x NAV equals the portfolio's market value every
day, so the website's dashboard (which values a client as units x fund NAV) shows the real
portfolio without knowing anything about its trades.
"""
from __future__ import annotations

import pandas as pd

from AlgoTrading.PortfolioOptimisation.src.core.positions import (
    external_flows, portfolio_value, time_weighted_returns)

BASE_NAV = 100.0
# On top of the money its trades put in, the Demo account subscribed EUR 10,000 at inception
# and EUR 5,000 a year before the latest NAV (the subscriptions the demo has always shown).
DEMO_SUBSCRIPTIONS = (("inception", 10_000.0), ("a year ago", 5_000.0))


def unitise(holdings: pd.DataFrame, prices: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """NAV and cash flows of a portfolio, from its daily holdings and prices (one currency).

    Returns
      nav           date, nav (BASE_NAV the first day it holds anything, then time-weighted), value
      transactions  trade_date, type ('subscription'/'redemption'), amount (> 0), units (> 0):
                    each day's net money in or out, in units at that day's NAV
    """
    value = portfolio_value(holdings, prices)
    invested_days = value[value > 0].index
    if invested_days.empty:
        raise ValueError("The portfolio never holds anything priced.")
    start = invested_days[0]
    h, p = holdings.loc[start:], prices.loc[start:]
    growth = (1 + time_weighted_returns(h, p).fillna(0.0)).cumprod()     # NaN while emptied out: flat
    nav = pd.concat([pd.Series([BASE_NAV], index=[start]), BASE_NAV * growth])
    flows = external_flows(h, p)                                          # first day: its whole value
    flows = flows[flows.abs() >= 0.005]
    transactions = pd.DataFrame({
        "trade_date": flows.index,
        "type": ["subscription" if f > 0 else "redemption" for f in flows],
        "amount": flows.abs().to_numpy(),
        "units": (flows.abs() / nav.reindex(flows.index)).to_numpy(),
    })
    return pd.DataFrame({"date": nav.index, "nav": nav.to_numpy(), "value": value.loc[start:].to_numpy()}), transactions


def demo_subscriptions(nav: pd.DataFrame) -> pd.DataFrame:
    """DEMO_SUBSCRIPTIONS as transactions at the NAV: inception = the first NAV day, a year
    ago = the first NAV day at most 365 days before the latest one."""
    dates = pd.DatetimeIndex(nav["date"])
    navs = pd.Series(nav["nav"].to_numpy(), index=dates)
    year_ago = dates[dates >= dates[-1] - pd.Timedelta(days=365)][0]
    when = {"inception": dates[0], "a year ago": year_ago}
    rows = [(when[w], "subscription", amount, amount / navs[when[w]]) for w, amount in DEMO_SUBSCRIPTIONS]
    return pd.DataFrame(rows, columns=["trade_date", "type", "amount", "units"])


def rebase(series: pd.Series, dates: pd.Index, base: float = BASE_NAV) -> pd.Series:
    """`series` on `dates` (carrying the last value over gaps), scaled to `base` on the first date."""
    s = series.reindex(series.index.union(dates)).sort_index().ffill().reindex(dates)
    first = s.dropna()
    return s * (base / first.iloc[0]) if not first.empty else s


def current_weights(holdings: pd.DataFrame, prices: pd.DataFrame) -> pd.Series:
    """Today's positions as fractions of the portfolio's value (long positions only)."""
    values = holdings.iloc[-1] * prices.iloc[-1]
    values = values[values > 0]
    return (values / values.sum()).sort_values(ascending=False)
