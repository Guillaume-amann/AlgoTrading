"""Market data from Yahoo Finance (yfinance), as pandas tables ready for Database.store.

    fetch_prices        daily bars for many symbols at once
    fetch_metadata      name, asset class, currency, exchange, country, sector, region
    fetch_option_chain  calls and puts for every expiry of an underlying

Nothing here touches the database or the disk; DataFetching/src/app/sync_market_data.py
stores the results.
"""
from __future__ import annotations

import datetime as dt
from typing import Iterable

import pandas as pd
import yfinance as yf

PRICE_COLUMNS = ["symbol", "date", "open", "high", "low", "close", "adj_close", "volume"]
CHAIN_COLUMNS = ["contract", "option_type", "strike", "expiry", "quote_date", "currency",
                 "underlying_price", "last_price", "bid", "ask", "volume", "open_interest", "implied_vol"]

QUOTE_TYPES = {"EQUITY": "equity", "ETF": "etf", "MUTUALFUND": "fund", "INDEX": "index",
               "CURRENCY": "fx", "CRYPTOCURRENCY": "crypto", "FUTURE": "future", "OPTION": "option"}
# Yahoo's minor units (London in pence...) -> the codes Database.store converts: GBX = 1/100 GBP.
MINOR_CURRENCIES = {"GBp": "GBX", "GBX": "GBX", "ZAc": "ZAC", "ILA": "ILA"}


def currency_code(yahoo_currency: str | None) -> str | None:
    if not yahoo_currency:
        return None
    return MINOR_CURRENCIES.get(yahoo_currency, yahoo_currency.upper())

# Region of a company, from Yahoo's country (its headquarters, not where the line is listed).
REGIONS = {
    "North America": {"United States", "Canada", "Bermuda"},
    "Europe": {"Austria", "Belgium", "Denmark", "Finland", "France", "Germany", "Greece", "Ireland",
               "Italy", "Luxembourg", "Netherlands", "Norway", "Poland", "Portugal", "Spain", "Sweden",
               "Switzerland", "United Kingdom", "Jersey", "Guernsey", "Isle of Man", "Czech Republic"},
    "Asia-Pacific": {"Australia", "China", "Hong Kong", "India", "Indonesia", "Japan", "Macau", "Malaysia",
                     "New Zealand", "Philippines", "Singapore", "South Korea", "Taiwan", "Thailand"},
    "Latin America": {"Argentina", "Brazil", "Chile", "Colombia", "Mexico", "Peru", "Uruguay"},
}


def region_of(country: str | None) -> str | None:
    if not country:
        return None
    return next((region for region, countries in REGIONS.items() if country in countries), "Rest of world")


def fetch_prices(symbols: Iterable[str], start, end=None) -> pd.DataFrame:
    """Daily bars from `start` to `end` (inclusive; default today), long format (PRICE_COLUMNS).

    close is the price as traded, adj_close is adjusted for dividends and splits.
    Days a symbol did not trade, and symbols Yahoo does not know, are simply absent.
    """
    symbols = sorted(set(symbols))
    if not symbols:
        return pd.DataFrame(columns=PRICE_COLUMNS)
    end = None if end is None else pd.Timestamp(end) + pd.Timedelta(days=1)   # yfinance's end is exclusive
    raw = yf.download(symbols, start=pd.Timestamp(start), end=end, auto_adjust=False, actions=False,
                      group_by="ticker", progress=False, threads=True)
    if raw.empty:
        return pd.DataFrame(columns=PRICE_COLUMNS)
    long = (raw.stack(level=0, future_stack=True)          # columns (ticker, field) -> rows (date, ticker)
               .rename_axis(["date", "symbol"]).reset_index()
               .rename(columns={"Open": "open", "High": "high", "Low": "low", "Close": "close",
                                "Adj Close": "adj_close", "Volume": "volume"}))
    long["date"] = pd.to_datetime(long["date"]).dt.tz_localize(None).dt.normalize()
    long = long.reindex(columns=PRICE_COLUMNS).dropna(subset=["close"])
    return long.sort_values(["symbol", "date"]).reset_index(drop=True)


def fetch_metadata(symbols: Iterable[str]) -> pd.DataFrame:
    """One row per symbol Yahoo knows: symbol, name, asset_class, currency, exchange, country, sector, region."""
    rows = []
    for symbol in sorted(set(symbols)):
        try:
            info = yf.Ticker(symbol).info or {}
        except Exception as exc:   # yfinance raises a variety of errors for unknown or throttled symbols
            print(f"  {symbol}: no metadata ({exc.__class__.__name__})")
            continue
        name = info.get("longName") or (info.get("shortName") or "").strip() or None
        if not name and not info.get("quoteType"):
            print(f"  {symbol}: unknown to Yahoo")
            continue
        rows.append({
            "symbol": symbol,
            "name": name,
            "asset_class": QUOTE_TYPES.get(info.get("quoteType"), "other"),
            "currency": currency_code(info.get("currency")),
            "exchange": info.get("exchange"),
            "country": info.get("country"),
            "sector": info.get("sector"),
            "region": region_of(info.get("country")),
        })
    return pd.DataFrame(rows, columns=["symbol", "name", "asset_class", "currency", "exchange",
                                       "country", "sector", "region"])


def fetch_option_chain(symbol: str, max_expiries: int | None = None) -> pd.DataFrame:
    """Calls and puts for the next `max_expiries` expiries (all by default), CHAIN_COLUMNS.

    quote_date is the underlying's latest trading day; underlying_price its close (or
    last price, during the session).
    """
    ticker = yf.Ticker(symbol)
    expiries = list(ticker.options)[:max_expiries] if max_expiries else list(ticker.options)
    history = ticker.history(period="5d", auto_adjust=False)
    if not expiries or history.empty:
        return pd.DataFrame(columns=CHAIN_COLUMNS)
    quote_date = history.index[-1].date()
    spot = float(history["Close"].iloc[-1])
    frames = []
    for expiry in expiries:
        chain = ticker.option_chain(expiry)
        for option_type, df in (("call", chain.calls), ("put", chain.puts)):
            frames.append(pd.DataFrame({
                "contract": df["contractSymbol"],
                "option_type": option_type,
                "strike": df["strike"],
                "expiry": dt.date.fromisoformat(expiry),
                "quote_date": quote_date,
                "currency": df["currency"].map(currency_code) if "currency" in df else None,
                "underlying_price": spot,
                "last_price": df["lastPrice"],
                "bid": df["bid"],
                "ask": df["ask"],
                "volume": df["volume"],
                "open_interest": df["openInterest"],
                "implied_vol": df["impliedVolatility"],
            }))
    return pd.concat(frames, ignore_index=True)[CHAIN_COLUMNS] if frames else pd.DataFrame(columns=CHAIN_COLUMNS)
