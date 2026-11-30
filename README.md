# Financial Library for Position Management and Analysis

This C++ project provides a financial library designed for managing and analysing financial positions, specifically focused on bonds, derivatives, and other financial instruments. The library includes a `Position` class to manage and track position attributes, calculate returns, and monitor portfolio performance.

## Features

- **Position Management**:
  - Track essential attributes like ticker, price bought, volume, and returns for each position.
  - Positions are rebuilt each day from the trade history stored in Supabase, valued in EUR.
  
- **Return Calculations**:
  - The `checkPosition` method calculates the position’s length and return, offering a straightforward overview of performance.
  
- **Data Storage**:
  - Assets, prices, option chains, trades and the fund's holdings live in Supabase (see
    [Data: Supabase](#data-supabase)).

## Project Structure

Each module is self-contained and follows the same layout as `Quantum/`, creating only the
folders it needs:

```
<Module>/
├── src/
│   ├── core/   library code: headers, importable Python, OCaml libraries
│   └── app/    entry points: programs with a main(), runnable scripts
└── bin/        compiled executables
```

| Module | core | app | bin |
|---|---|---|---|
| `Instruments` (C++) | `Bonds.h` `Options.h` `Stocks.h` | `bondPricer` `IVcalculator` `optionPricer` `stockAnalysis` | yes |
| `Models` (C++) | `BlackScholesMerton.h` `Heston.h` | | |
| `Numeric` (C++) | `Derivative.h` `Distributions.h` | | |
| `Regressors` (C++) | `Volatility.h` | | |
| `Database` (Python) | `connection.py` `store.py` | `import_legacy.py` `export_cache.py` | |
| `DataFetching` (Python) | `yahoo.py` | `sync_market_data.py` | |
| `PortfolioOptimisation` (Python) | `portfolio_optimiser.py` `positions.py` `track_record.py` | `initial_state.py` `optimise_portfolio.py` `publish_track_record.py` | |
| `StatTests` (OCaml, dune) | `isnormal.ml` | `test.ml` | |
| `Quantum` (C++, own repo) | see `Quantum/README.md` | | |

Not modules: `Roadmap/` (exploratory notebooks) and `.github/` (the scheduled data sync).
`Overview.pptx` sketches the architecture.

**Includes and imports.** C++ headers include each other relative to the file, through the
module's `src/core/`: `#include "../../../Models/src/core/Heston.h"` from another module's
`src/core/`, `#include "../core/Options.h"` from the same module's `src/app/`. Python imports go
through the package path, with the folder that contains `AlgoTrading/` on `sys.path`:
`from AlgoTrading.Database.src.core import store`. Every Python app also runs by path
(`python3 AlgoTrading/<Module>/src/app/<app>.py`): it puts that folder on `sys.path` itself.

**Building and running.**

```sh
# C++ (from the module folder), e.g. Instruments
cd Instruments && clang++ -std=c++17 src/app/stockAnalysis.cpp -o bin/stockAnalysis

# OCaml
cd StatTests && dune build && dune exec ./src/app/test.exe

# Python (from the folder that contains AlgoTrading/)
python3 -m AlgoTrading.PortfolioOptimisation.src.app.initial_state
python3 AlgoTrading/PortfolioOptimisation/src/app/optimise_portfolio.py
```

## Data: Supabase

All data lives in the Inicio Financial Supabase database (schema in the site repository,
`supabase/migrations/`). Nothing reads or writes CSVs any more except the C++ tools, which get
an export.

```
Yahoo Finance ──DataFetching/sync_market_data──▶ Supabase ──▶ initial_state, optimise_portfolio (read)
                                                     │  ◀── publish_track_record (fund_nav, fund_holdings, the Demo account)
                                                     └──Database/export_cache──▶ Database/cache/*.csv ──▶ Instruments (C++)
```

| Table | Holds | Written by |
|---|---|---|
| `assets` | every instrument and its currency: equities, ETFs, the fund (`INICIO`), cash (`EUR`, `USD`), exchange rates (`EURUSD=X`), options (underlying, strike, expiry), bonds (coupon, maturity) | `sync_market_data.py`, `import_legacy.py` |
| `asset_prices` | daily open/high/low/close, adjusted close, volume, in the asset's currency | `sync_market_data.py` |
| `option_quotes` | option-chain snapshots: last, bid/ask, volume, open interest, IV | `sync_market_data.py --options` |
| `portfolio_trades` | each client's trades, one portfolio per client, with the currency of their amount. The Demo account owns the AlgoTrading history | `import_legacy.py`, `record_trade()` in SQL |
| `fund_nav`, `fund_holdings`, the Demo account's `client_transactions`, `profiles.is_demo` | the fund on the website: the Demo account's real track record | `publish_track_record.py` |

**The Demo account is the fund.** `publish_track_record.py` values all of the Demo account's
trades in EUR and publishes its portfolio as the Inicio fund: a time-weighted NAV (base 100 on
the first trade, 2 Sept 2024) next to the MSCI World (`EUNL.DE`), today's positions as the
holdings, and the money its trades put in as its subscriptions, plus €10,000 at inception and
€5,000 a year ago (`core/track_record.DEMO_SUBSCRIPTIONS`), so units × NAV is its value. It
flags that account `profiles.is_demo`: the public preview (`dashboard.html?preview=1`, where it
appears as "Guest") shows exactly that account. Accounts people register start empty. Other clients' units are recomputed at that NAV. `initial_state.py` uses
the same functions (`core/positions.py`) from the same first trade, so its returns, VaR and
drawdowns describe the same track record.

**Currencies.** Prices stay in each asset's currency (GBX = pence, as Yahoo quotes London);
`store.load_prices(..., currency="EUR")` and `store.load_trades(..., currency="EUR")` convert at
each day's rate. `sync_market_data.py` registers and updates the `EUR<CCY>=X` pair of every
currency in use. A trade's amount may be in another currency than the asset's (`p_currency`).
Cash is an asset per currency; a purchase paid from the portfolio's cash is two trades (the asset
+, the cash −), and only deposits and withdrawals then count as money in or out.

**Where it runs.** [`.github/workflows/market-data.yml`](.github/workflows/market-data.yml),
every weekday at 22:30 UTC: sync, then publish. It needs three secrets in **this** repository
(secrets don't carry across repositories): `SUPABASE_PROJECT_ID` and `SUPABASE_DB_PASSWORD`
(the same values as the site repository's) and `DEMO_CLIENT_EMAIL` (the Demo account's email). Run by
hand (*Actions → Market data → Run workflow*) it can also do the one-off import, reload prices
from a date, or snapshot option chains.

To run the Python apps on your machine, copy `.env.example` to `.env` (git-ignored) and fill in
the same three settings, then `pip install -r requirements.txt`. The password connects as the
database owner: it lives in secrets and `.env`, nowhere else.

**First load.** The site's migration must be applied and the Demo account must exist (Supabase: Authentication → Users → Add user). Then
run the workflow by hand with *import_legacy* ticked: it loads `Database/legacy/` (the asset list
and the Demo account's trades, `trades.csv`), backfills prices from 2024-01-01 and publishes the track
record. The import replaces all of the Demo account's trades, so run it once, before recording new
ones; then delete `Database/legacy/`.

**Day to day** (on your machine):

```sh
python3 AlgoTrading/PortfolioOptimisation/src/app/initial_state.py          # track record, VaR, drawdowns
python3 AlgoTrading/PortfolioOptimisation/src/app/optimise_portfolio.py     # proposed rebalancing orders
python3 AlgoTrading/PortfolioOptimisation/src/app/publish_track_record.py --dry-run
python3 AlgoTrading/Database/src/app/export_cache.py   # then the C++ tools, from AlgoTrading/
```

The apps work on `DEMO_CLIENT_EMAIL`'s trades unless given `--client EMAIL`. The optimiser's
orders are a proposal: record them as trades once executed, and the next publication shows the
new holdings.

**New asset**: `sync_market_data.py --add ASML.AS` (any Yahoo symbol). **Option chain**:
`sync_market_data.py --options AAPL [--max-expiries 4]`; each snapshot adds a row per contract,
so pick the underlyings you need. **New trade** (Supabase SQL editor):
`select record_trade('<demo account email>', 'AIR.PA', '2026-12-01', p_amount => 40);`
(or `p_quantity => 3`; negative = sell; `p_currency => 'EUR'` when the amount isn't in the
asset's currency; symbol `'EUR'` for cash).

## Requirements

- C++ compiler (e.g., clang++ with C++17)
- Python 3.13 and [`requirements.txt`](requirements.txt)
- A Supabase project with the site repository's migrations applied



Vix
Gold
Spy
Eur/usd


Regime-based strategies: adjust allocations if market conditions change (volatility spikes, recession indicators, etc.).
Impulse control / stochastic control for transaction-cost-aware rebalancing. 


 then propose a list of buy sell oreders and amount of cash to deal with, rounded to the euro, based upon assumption of max 30 asset in the portfolio and 40$ to balance between each


he risk-neutral probability distribution is exactly what people mean when they say options contain a market-implied “forecast” of future prices. Below I’ll:
	1.	explain the math in plain terms,
	2.	list practical steps and pitfalls, and
	3.	give a complete, ready-to-run Python script you can use locally to extract the risk-neutral density (RND) from an option chain.

⸻

1) Intuition & math (short)
	•	Under no-arbitrage and risk-neutral pricing, the price of a European call with strike K and expiry T is:
C(K) = e^{-rT}\int_{K}^{\infty} (S_T - K)\, q(S_T)\, dS_T
where q(S_T) is the risk-neutral density of the underlying at expiry and r is the risk-free rate.
	•	Breeden & Litzenberger (1978) show:
q(K) = e^{rT}\frac{\partial^{2} C(K)}{\partial K^{2}}
(i.e., the second derivative of the call price w.r.t. strike gives the RND evaluated at K, up to the discount factor).
	•	Practically: you build a smooth function C(K) across strikes and numerically compute \partial^2 C/\partial K^2. Beware: numerical differentiation amplifies noise, so smoothing or working via an implied volatility surface is usually required.

Notes:
	•	If you only have puts or if strikes span the entire range, you can use puts (similar formula) or combine via put-call parity to align with the forward price.
	•	Use put-call parity to get the forward price F:
C(K)-P(K) = e^{-rT}(F - K)
so F can be deduced from observed option prices (choose a strike / mid of robustly priced options).


Memory management for the lib (OCaml, Assembly, C++ heap)
Reccomandation system for the lib
Content filtering (me and Antoine two filled list then only explicit a few) then apply collaborative filtering approach to approximate the elements of the recommandation matrix via by trial and errors matrix factorisation (= product of user matrix and item matrix) (with k-means? With Neural CF layers? (What are embeddings layers))
TWAV/VWAP