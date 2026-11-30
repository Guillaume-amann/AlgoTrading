"""Read and write the Supabase tables used by AlgoTrading.

Every function takes an open connection (see connection.connect) and speaks in
symbols and pandas objects; asset ids never leave this module.

    assets               upsert_assets  asset_ids  get_assets
    asset_prices         upsert_prices  load_prices  price_coverage  fx_rates
    option_quotes        upsert_option_chain  load_option_chain
    portfolio_trades     client_id  replace_trades  load_trades   (one portfolio per client, by email)
    fund_holdings        publish_holdings  load_holdings
    fund_nav,            publish_fund_nav  replace_client_transactions
    client_transactions  reprice_client_transactions
    profiles             mark_demo_account

Currencies: prices are stored in each asset's own currency (assets.currency). Pass
currency="EUR" to load_prices / load_trades to get everything converted at each
day's rate (Yahoo pairs EURUSD=X, EURGBP=X..., which sync_market_data.py keeps
current). Cash assets (symbol = currency, e.g. 'EUR', 'USD') are worth 1 unit of
their currency.

The schema is in the site repository: supabase/migrations/*_assets_and_market_data.sql.
"""
from __future__ import annotations

import datetime as dt
import warnings
from typing import Iterable

import numpy as np
import pandas as pd
from psycopg2.extras import execute_values

HOUSE_FUND = "INICIO"     # the Inicio fund's own row in assets; its price is fund_nav
BASE_CURRENCY = "EUR"     # the fund's currency
BENCHMARK = "EUNL.DE"     # iShares Core MSCI World, in EUR on Xetra: the fund's benchmark
# Yahoo quotes some markets in 1/100 of the currency: London in pence (GBp), Johannesburg in cents.
MINOR_UNITS = {"GBX": ("GBP", 100.0), "ZAC": ("ZAR", 100.0), "ILA": ("ILS", 100.0)}

# Column -> SQL type, for every asset field a caller may set besides the symbol.
ASSET_FIELDS = {
    "name": "text", "asset_class": "text", "currency": "text", "exchange": "text",
    "region": "text", "country": "text", "sector": "text", "isin": "text",
    "underlying_id": "bigint", "option_type": "text", "strike": "numeric",
    "coupon_rate": "numeric", "coupon_frequency": "smallint", "face_value": "numeric",
    "maturity_date": "date", "is_active": "boolean",
}
PRICE_FIELDS = ("open", "high", "low", "close", "adj_close", "volume")
QUOTE_FIELDS = ("underlying_price", "last_price", "bid", "ask", "volume", "open_interest", "implied_vol")


# ----------------------------------------------------------------------------- helpers

def _clean(value):
    """A value psycopg2 can send: None for NaN/NaT/NA, plain Python numbers and dates."""
    if value is None or (not isinstance(value, (str, list, tuple)) and pd.isna(value)):
        return None
    if isinstance(value, pd.Timestamp):
        return value.date()
    if isinstance(value, np.generic):
        return value.item()
    return value


def _rows(df: pd.DataFrame, columns: Iterable[str]) -> list[tuple]:
    return [tuple(_clean(v) for v in row) for row in df[list(columns)].itertuples(index=False, name=None)]


def _require(ids: dict[str, int], symbols: Iterable[str]) -> None:
    missing = sorted(set(symbols) - set(ids))
    if missing:
        raise ValueError(f"Unknown assets: {', '.join(missing)}. "
                         "Register them first (sync_market_data.py --add ...).")


def _frame(cur, columns: list[str], dates: Iterable[str] = ()) -> pd.DataFrame:
    df = pd.DataFrame(cur.fetchall(), columns=columns)
    for c in dates:
        df[c] = pd.to_datetime(df[c])
    return df


# ----------------------------------------------------------------------------- assets

def upsert_assets(conn, assets: pd.DataFrame) -> dict[str, int]:
    """Add assets by symbol, or update the fields given for those that exist.

    `assets` has a `symbol` column plus any of ASSET_FIELDS. Empty cells never
    erase a stored value. New assets default to asset_class 'equity'.
    Returns {symbol: id} for every row.
    """
    fields = [c for c in ASSET_FIELDS if c in assets.columns]
    df = assets.drop_duplicates("symbol", keep="last")
    if df.empty:
        return {}
    rows = _rows(df, ["symbol", *fields])
    template = "(" + ", ".join(["%s"] + [f"%s::{ASSET_FIELDS[c]}" for c in fields]) + ")"
    names = ", ".join(["symbol", *fields])
    with conn.cursor() as cur:
        # 1. new assets, with every field at once (an option must arrive with its terms)
        insert_values = ", ".join(
            ["v.symbol"] + [
                "coalesce(v.asset_class, 'equity')" if c == "asset_class"
                else "coalesce(v.is_active, true)" if c == "is_active"
                else f"v.{c}"
                for c in fields])
        execute_values(cur, f"""
            insert into public.assets ({names})
            select {insert_values} from (values %s) as v ({names})
            on conflict (symbol) do nothing""", rows, template=template, page_size=1000)
        # 2. existing assets: the non-empty fields replace what is stored
        if fields:
            sets = ", ".join(f"{c} = coalesce(v.{c}, a.{c})" for c in fields)
            execute_values(cur, f"""
                update public.assets as a set {sets}
                from (values %s) as v ({names})
                where a.symbol = v.symbol""", rows, template=template, page_size=1000)
    return asset_ids(conn, df["symbol"])


def asset_ids(conn, symbols: Iterable[str]) -> dict[str, int]:
    with conn.cursor() as cur:
        cur.execute("select symbol, id from public.assets where symbol = any(%s)", (list(symbols),))
        return dict(cur.fetchall())


def get_assets(conn, symbols: Iterable[str] | None = None, asset_classes: Iterable[str] | None = None,
               active_only: bool = False) -> pd.DataFrame:
    """Assets with their fields; options also get the `underlying` symbol."""
    fields = [c for c in ASSET_FIELDS if c != "underlying_id"]
    sql = (f"select a.symbol, {', '.join('a.' + c for c in fields)}, u.symbol as underlying "
           "from public.assets a left join public.assets u on u.id = a.underlying_id where true")
    params: list = []
    if symbols is not None:
        sql += " and a.symbol = any(%s)"
        params.append(list(symbols))
    if asset_classes is not None:
        sql += " and a.asset_class = any(%s)"
        params.append(list(asset_classes))
    if active_only:
        sql += " and a.is_active"
    with conn.cursor() as cur:
        cur.execute(sql + " order by a.symbol", params)
        return _frame(cur, ["symbol", *fields, "underlying"])


# ----------------------------------------------------------------------------- prices

def upsert_prices(conn, prices: pd.DataFrame) -> int:
    """Store daily bars. `prices` is long: symbol, date and any of PRICE_FIELDS (close required).
    Rows without a close are skipped; a bar already stored for that day is replaced."""
    df = prices.dropna(subset=["close"]).copy()
    if df.empty:
        return 0
    ids = asset_ids(conn, df["symbol"].unique())
    _require(ids, df["symbol"].unique())
    df["asset_id"] = df["symbol"].map(ids)
    if "volume" in df:
        df["volume"] = pd.to_numeric(df["volume"]).round().astype("Int64")
    fields = [c for c in PRICE_FIELDS if c in df.columns]
    names = ", ".join(["asset_id", "date", *fields])
    updates = ", ".join(f"{c} = excluded.{c}" for c in fields)
    with conn.cursor() as cur:
        execute_values(cur, f"""
            insert into public.asset_prices ({names}) values %s
            on conflict (asset_id, date) do update set {updates}""",
            _rows(df, ["asset_id", "date", *fields]), page_size=1000)
    return len(df)


def load_prices(conn, symbols: Iterable[str] | None = None, start=None, end=None,
                field: str = "adj_close", currency: str | None = None) -> pd.DataFrame:
    """Daily prices as a wide table: one column per symbol, indexed by date.

    field: 'adj_close' (adjusted for dividends and splits; falls back to close),
    'close' (as traded), 'open', 'high', 'low' or 'volume'. Days an asset did not
    trade are NaN; symbols without any price in the window are left out, except cash
    assets, which are worth 1 every day. currency: convert every column into it at
    each day's rate (default: each asset's own currency).
    """
    wide = _load_stored_prices(conn, symbols, start, end, field)
    if symbols is not None:
        cash = get_assets(conn, symbols, asset_classes=["cash"])["symbol"]
        for symbol in cash:
            if not wide.empty:
                wide[symbol] = 1.0
        wide = wide.reindex(sorted(wide.columns), axis=1)
    if currency is None or wide.empty or field == "volume":
        return wide
    own = get_assets(conn, wide.columns).set_index("symbol")["currency"].reindex(wide.columns)
    unknown = own[own.isna()].index.tolist()
    if unknown:
        warnings.warn(f"No currency for {', '.join(unknown)} (run sync_market_data.py): left out.")
        wide, own = wide.drop(columns=unknown), own.drop(unknown)
    rates = fx_rates(conn, set(own), wide.index.min() - pd.Timedelta(days=10), wide.index.max(), base=currency)
    rates = rates.reindex(rates.index.union(wide.index)).sort_index().ffill().bfill().reindex(wide.index)
    return wide * rates[own.tolist()].to_numpy()


def fx_pair(currency: str, base: str = BASE_CURRENCY) -> str | None:
    """Yahoo symbol quoting `currency` per `base` (EURUSD=X), or None if it is the base itself."""
    major = MINOR_UNITS.get(currency, (currency, 1.0))[0]
    return None if major == base else f"{base}{major}=X"


def fx_rates(conn, currencies: Iterable[str], start=None, end=None, base: str = BASE_CURRENCY) -> pd.DataFrame:
    """How much `base` one unit of each currency is worth, per day (one column per currency).

    Uses the Yahoo pairs <base><currency>=X (units of currency per base), handles
    minor units (GBX = pence) and raises if a pair has no stored prices.
    """
    currencies = sorted(set(currencies))
    pairs = {c: fx_pair(c, base) for c in currencies if fx_pair(c, base)}
    quotes = _load_stored_prices(conn, set(pairs.values()), start, end, "close") if pairs else pd.DataFrame()
    missing = sorted(p for p in pairs.values() if p not in quotes.columns)
    if missing:
        raise ValueError(f"No exchange rates stored for {', '.join(missing)}: run sync_market_data.py "
                         "(it registers the pairs every currency in use needs).")
    index = quotes.index if not quotes.empty else pd.DatetimeIndex([pd.Timestamp(start or dt.date.today())])
    out = pd.DataFrame(index=index)
    for c in currencies:
        divisor = MINOR_UNITS.get(c, (c, 1.0))[1]
        out[c] = (1.0 / quotes[pairs[c]] if c in pairs else 1.0) / divisor
    return out


def _load_stored_prices(conn, symbols, start, end, field) -> pd.DataFrame:
    column = {"adj_close": "coalesce(p.adj_close, p.close)", "close": "p.close", "open": "p.open",
              "high": "p.high", "low": "p.low", "volume": "p.volume"}[field]
    sql = (f"select a.symbol, p.date, {column} from public.asset_prices p "
           "join public.assets a on a.id = p.asset_id where true")
    params: list = []
    if symbols is not None:
        sql += " and a.symbol = any(%s)"
        params.append(list(symbols))
    if start is not None:
        sql += " and p.date >= %s"
        params.append(pd.Timestamp(start).date())
    if end is not None:
        sql += " and p.date <= %s"
        params.append(pd.Timestamp(end).date())
    with conn.cursor() as cur:
        cur.execute(sql, params)
        long = _frame(cur, ["symbol", "date", "value"], dates=["date"])
    wide = long.pivot(index="date", columns="symbol", values="value").astype(float)
    return wide.sort_index().reindex(sorted(wide.columns), axis=1).rename_axis(columns=None)


def price_coverage(conn) -> dict[str, tuple[dt.date, dt.date]]:
    """First and last day with a stored bar, per symbol."""
    with conn.cursor() as cur:
        cur.execute("select a.symbol, min(p.date), max(p.date) from public.asset_prices p "
                    "join public.assets a on a.id = p.asset_id group by a.symbol")
        return {symbol: (first, last) for symbol, first, last in cur.fetchall()}


# ----------------------------------------------------------------------------- options

def upsert_option_chain(conn, underlying: str, chain: pd.DataFrame) -> int:
    """Store an option-chain snapshot for an underlying already in assets.

    `chain` columns: contract, option_type ('call'/'put'), strike, expiry, quote_date,
    currency, plus any of QUOTE_FIELDS. Each contract becomes an asset of class
    'option' pointing at the underlying; quotes are keyed by contract and day.
    """
    if chain.empty:
        return 0
    ids = asset_ids(conn, [underlying])
    _require(ids, [underlying])
    contracts = pd.DataFrame({
        "symbol": chain["contract"],
        "name": [f"{underlying} {pd.Timestamp(e):%Y-%m-%d} {k:g} {t}"
                 for e, k, t in zip(chain["expiry"], chain["strike"], chain["option_type"])],
        "asset_class": "option",
        "underlying_id": ids[underlying],
        "option_type": chain["option_type"],
        "strike": chain["strike"],
        "maturity_date": pd.to_datetime(chain["expiry"]).dt.date,
        "currency": chain.get("currency"),
    })
    contract_ids = upsert_assets(conn, contracts)
    df = chain.assign(asset_id=chain["contract"].map(contract_ids))
    for c in ("volume", "open_interest"):
        if c in df:
            df[c] = pd.to_numeric(df[c]).round().astype("Int64")
    fields = [c for c in QUOTE_FIELDS if c in df.columns]
    names = ", ".join(["asset_id", "quote_date", *fields])
    updates = ", ".join(f"{c} = excluded.{c}" for c in fields)
    with conn.cursor() as cur:
        execute_values(cur, f"""
            insert into public.option_quotes ({names}) values %s
            on conflict (asset_id, quote_date) do update set {updates}""",
            _rows(df, ["asset_id", "quote_date", *fields]), page_size=1000)
    return len(df)


def load_option_chain(conn, underlying: str, quote_date=None) -> pd.DataFrame:
    """One snapshot of an underlying's chain: the latest unless quote_date is given."""
    with conn.cursor() as cur:
        cur.execute(f"""
            with chain as (
              select o.symbol as contract, o.option_type, o.strike, o.maturity_date as expiry,
                     q.quote_date, {', '.join('q.' + c for c in QUOTE_FIELDS)}
              from public.option_quotes q
              join public.assets o on o.id = q.asset_id
              join public.assets u on u.id = o.underlying_id
              where u.symbol = %(underlying)s)
            select * from chain
            where quote_date = coalesce(%(day)s, (select max(quote_date) from chain))
            order by option_type, expiry, strike""",
            {"underlying": underlying, "day": None if quote_date is None else pd.Timestamp(quote_date).date()})
        return _frame(cur, ["contract", "option_type", "strike", "expiry", "quote_date", *QUOTE_FIELDS],
                      dates=["expiry", "quote_date"])


# ----------------------------------------------------------------------------- trades

def client_id(conn, email: str) -> str:
    """The auth user id of a client account, by email."""
    with conn.cursor() as cur:
        cur.execute("select id::text from auth.users where lower(email) = lower(%s)", (email,))
        row = cur.fetchone()
    if row is None:
        raise ValueError("No client account with that email: create it first "
                         "(Supabase: Authentication -> Users -> Add user).")
    return row[0]


def replace_trades(conn, client: str, trades: pd.DataFrame) -> int:
    """Replace every trade of one client's portfolio with `trades`.

    client: the account's email. `trades` columns: symbol, trade_date, and quantity
    and/or amount (negative = sell); optional currency (of the amount), fee and note.
    The assets must exist.
    """
    user = client_id(conn, client)
    df = trades.copy()
    for c in ("quantity", "amount", "currency", "fee", "note"):
        if c not in df:
            df[c] = 0.0 if c == "fee" else None
    df["fee"] = df["fee"].fillna(0.0)
    ids = asset_ids(conn, df["symbol"].unique())
    _require(ids, df["symbol"].unique())
    df["asset_id"] = df["symbol"].map(ids)
    df["user_id"] = user
    columns = ["user_id", "asset_id", "trade_date", "quantity", "amount", "currency", "fee", "note"]
    with conn.cursor() as cur:
        cur.execute("delete from public.portfolio_trades where user_id = %s::uuid", (user,))
        execute_values(cur, f"insert into public.portfolio_trades ({', '.join(columns)}) values %s",
                       _rows(df, columns), template="(%s::uuid, %s, %s, %s, %s, %s, %s, %s)", page_size=1000)
    return len(df)


def load_trades(conn, client: str, currency: str | None = None) -> pd.DataFrame:
    """One client's trades (by email) in date order: symbol, trade_date, quantity, amount, fee, currency.

    `currency` is the trade's (the asset's when the trade doesn't say). Pass
    currency="EUR" to convert amount and fee at the trade date's rate.
    """
    with conn.cursor() as cur:
        cur.execute("""
            select a.symbol, t.trade_date, t.quantity, t.amount, t.fee, coalesce(t.currency, a.currency)
            from public.portfolio_trades t join public.assets a on a.id = t.asset_id
            where t.user_id = %s::uuid
            order by t.trade_date, t.id""", (client_id(conn, client),))
        trades = _frame(cur, ["symbol", "trade_date", "quantity", "amount", "fee", "currency"],
                        dates=["trade_date"])
    if currency is None or trades.empty:
        return trades
    if trades["currency"].isna().any():
        raise ValueError("Some traded assets have no currency yet: run sync_market_data.py first.")
    rates = fx_rates(conn, trades["currency"], trades["trade_date"].min() - pd.Timedelta(days=10),
                     trades["trade_date"].max(), base=currency).sort_index()
    days = pd.DatetimeIndex(trades["trade_date"].unique())          # unique: union keeps duplicates
    rates = rates.reindex(rates.index.union(days)).sort_index().ffill().bfill()
    factor = np.array([rates.at[d, c] for d, c in zip(trades["trade_date"], trades["currency"])], dtype=float)
    return trades.assign(amount=pd.to_numeric(trades["amount"]) * factor,   # an all-empty column has no dtype
                         fee=pd.to_numeric(trades["fee"]) * factor, currency=currency)


# ----------------------------------------------------------------------------- holdings

def publish_holdings(conn, weights: pd.Series, min_weight: float = 5e-4) -> int:
    """Replace the fund's holdings (what clients see on the dashboard).

    `weights` is indexed by symbol. Lines under min_weight are dropped and the rest
    rescaled to sum to 1.
    """
    w = weights[weights >= min_weight].astype(float)
    if w.empty:
        raise ValueError("No weight above min_weight: nothing to publish.")
    w = (w / w.sum()).round(6)
    ids = asset_ids(conn, w.index)
    _require(ids, w.index)
    with conn.cursor() as cur:
        cur.execute("delete from public.fund_holdings")
        execute_values(cur, "insert into public.fund_holdings (asset_id, weight) values %s",
                       [(ids[s], float(v)) for s, v in w.items()])
    return len(w)


def publish_fund_nav(conn, nav: pd.DataFrame) -> int:
    """Replace the fund's NAV history. `nav`: date, nav (base 100), benchmark (same base, may be empty)."""
    rows = [(pd.Timestamp(d).date(), round(float(n), 4), None if pd.isna(b) else round(float(b), 4))
            for d, n, b in nav[["date", "nav", "benchmark"]].itertuples(index=False, name=None)]
    with conn.cursor() as cur:
        cur.execute("delete from public.fund_nav")
        execute_values(cur, "insert into public.fund_nav (date, nav, benchmark) values %s", rows, page_size=1000)
    return len(rows)


def replace_client_transactions(conn, client: str, transactions: pd.DataFrame) -> int:
    """Replace one client's fund subscriptions and redemptions.
    `transactions`: trade_date, type ('subscription'/'redemption'), amount (> 0), units (> 0)."""
    user = client_id(conn, client)
    with conn.cursor() as cur:
        cur.execute("delete from public.client_transactions where user_id = %s::uuid", (user,))
        execute_values(cur, """
            insert into public.client_transactions (user_id, trade_date, type, amount, units, asset_id)
            values %s""",
            [(user, pd.Timestamp(d).date(), t, round(float(a), 2), round(float(u), 6))
             for d, t, a, u in transactions[["trade_date", "type", "amount", "units"]].itertuples(index=False)],
            template="(%s::uuid, %s, %s, %s, %s, public.fund_asset_id())", page_size=1000)
    return len(transactions)


def mark_demo_account(conn, client: str) -> None:
    """Flag `client` as the Demo account (profiles.is_demo), the one the public preview shows."""
    user = client_id(conn, client)
    with conn.cursor() as cur:
        cur.execute("update public.profiles set is_demo = false where is_demo and id <> %s::uuid", (user,))
        cur.execute("""insert into public.profiles (id, is_demo) values (%s::uuid, true)
                       on conflict (id) do update set is_demo = true""", (user,))


def reprice_client_transactions(conn, except_client: str | None = None) -> tuple[int, int]:
    """After the NAV history changed: every other client's fund transactions get units at the
    new NAV; those dated before the first NAV move to that day. Returns (moved, repriced)."""
    keep = client_id(conn, except_client) if except_client else None
    with conn.cursor() as cur:
        cur.execute("""
            update public.client_transactions
            set trade_date = (select min(date) from public.fund_nav)
            where asset_id = public.fund_asset_id() and user_id is distinct from %s::uuid
              and trade_date < (select min(date) from public.fund_nav)""", (keep,))
        moved = cur.rowcount
        cur.execute("""
            update public.client_transactions
            set units = round(amount / public.nav_on(trade_date), 6)
            where asset_id = public.fund_asset_id() and user_id is distinct from %s::uuid""", (keep,))
        return moved, cur.rowcount


def load_holdings(conn) -> pd.DataFrame:
    with conn.cursor() as cur:
        cur.execute("select a.symbol, a.name, a.region, a.asset_class, h.weight "
                    "from public.fund_holdings h join public.assets a on a.id = h.asset_id "
                    "order by h.weight desc, a.symbol")
        return _frame(cur, ["symbol", "name", "region", "asset_class", "weight"])
