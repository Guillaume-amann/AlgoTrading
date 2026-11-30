"""Track record of the demo client's portfolio, from Supabase.

    python3 AlgoTrading/PortfolioOptimisation/src/app/initial_state.py [--client EMAIL]

Reads portfolio_trades and asset_prices (run sync_market_data.py first), values
everything in EUR at each day's rate, prints VaR / CVaR and monthly drawdowns, and
plots the value and the cumulative return. That return is the one
publish_track_record.py publishes as the fund's NAV (same functions, same start).
The client defaults to DEMO_CLIENT_EMAIL.
"""
import argparse
import sys
from pathlib import Path

root_dir = str(Path(__file__).resolve().parents[4])  # folder containing AlgoTrading/
if root_dir not in sys.path:
    sys.path.append(root_dir)

import pandas as pd
import numpy as np
import matplotlib.pyplot as plt
from scipy.stats import norm
from AlgoTrading.Database.src.core import store
from AlgoTrading.Database.src.core.connection import connect, demo_client
from AlgoTrading.PortfolioOptimisation.src.core.positions import daily_holdings, portfolio_value, time_weighted_returns


# ------------------------------------------------------------------------------
# region ===== Functions =====
# ------------------------------------------------------------------------------

def is_investment_day(date: pd.Timestamp) -> bool:
    date = pd.Timestamp(date)
    year, month = date.year, date.month
    month_range = pd.date_range(
        start=f"{year}-{month:02d}-01",
        end=f"{year}-{month:02d}-{pd.Period(f'{year}-{month:02d}').days_in_month}"
    )
    trading_days = month_range[month_range.weekday < 5]
    weekday_counts = trading_days.weekday.value_counts().sort_index()
    eligible_weekdays = [wd for wd, cnt in weekday_counts.items() if cnt >= 4]
    if not eligible_weekdays:
        return False
    chosen_weekday = eligible_weekdays[0]
    investment_days = trading_days[trading_days.weekday == chosen_weekday]
    return date in investment_days

def load_inputs(client):
    """The client's trades and the adjusted prices of everything traded, in EUR, from the first trade."""
    with connect() as conn:
        trades = store.load_trades(conn, client, currency=store.BASE_CURRENCY)
        if trades.empty:
            raise SystemExit("No trades for this client in portfolio_trades: run Database/src/app/import_legacy.py first.")
        symbols = sorted(trades['symbol'].unique())
        prices = store.load_prices(conn, symbols, start=trades['trade_date'].min(), field='adj_close',
                                   currency=store.BASE_CURRENCY)
    missing = sorted(set(symbols) - set(prices.columns))
    if missing:
        print(f"No prices for {', '.join(missing)}: their trades are left out (sync_market_data.py).")
    return trades, prices.sort_index().ffill().bfill()

def build_portfolio(tx_df, prices):
    return portfolio_value(daily_holdings(tx_df, prices), prices)

def compute_clean_returns(tx_df, prices):
    """
    Compute daily portfolio returns that exclude artificial jumps
    from new investments. Only price-driven changes are captured
    (time-weighted; the same function computes the fund's published NAV).
    """
    return time_weighted_returns(daily_holdings(tx_df, prices), prices).dropna()

def cumulative_return(returns):
    """Turn a return series into a normalized performance curve (starting at 100)."""
    return (1 + returns).cumprod() * 100

def var_hist_percent(returns, alpha=10):
    """Historical VaR in %."""
    return -np.percentile(returns.dropna(), alpha)

def var_hist_dollar(returns, last_value, alpha=10):
    """Historical VaR in €."""
    return var_hist_percent(returns, alpha) * last_value

def var_parametric_percent(returns, alpha=10):
    """Parametric (Gaussian) VaR in %."""
    mu = returns.mean()
    sigma = returns.std()
    z = norm.ppf(alpha/100)
    return -(mu + z * sigma)

def var_parametric_dollar(returns, last_value, alpha=10):
    """Parametric VaR in €."""
    return var_parametric_percent(returns, alpha) * last_value

def cvar_hist_percent(returns, alpha=10):
    """Historical CVaR in % (average of worst alpha% returns)"""
    threshold = np.percentile(returns.dropna(), alpha)
    tail_losses = returns[returns <= threshold]
    return -tail_losses.mean()

def cvar_hist_dollar(returns, last_value, alpha=10):
    """Historical CVaR in €"""
    return cvar_hist_percent(returns, alpha) * last_value

def cvar_parametric_percent(returns, alpha=10):
    """Parametric (Gaussian) CVaR in %"""
    mu = returns.mean()
    sigma = returns.std()
    z = norm.ppf(alpha / 100)
    # Parametric CVaR formula for normal distribution
    cvar = -(mu - sigma * norm.pdf(z) / (alpha / 100))
    return cvar

def cvar_parametric_dollar(returns, last_value, alpha=10):
    """Parametric CVaR in €"""
    return cvar_parametric_percent(returns, alpha) * last_value

def monthly_max_drawdown(returns):
    """
    Compute monthly max drawdown (%) from a daily return series.
    Expects returns already cleaned of inflows.
    """
    perf_curve = cumulative_return(returns)  # base 100
    df = perf_curve.to_frame(name='value')
    df['month'] = df.index.to_period('M')
    
    monthly_dd = df.groupby('month')['value'].apply(lambda x: ((x - x.cummax()) / x.cummax()).min())
    return (monthly_dd * 100).round(2)


# ------------------------------------------------------------------------------
# region ======= Main =======
# ------------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--client", help="email of the account whose trades to analyse (default: DEMO_CLIENT_EMAIL)")
    args = ap.parse_args()

    trades, prices = load_inputs(args.client or demo_client())
    value = build_portfolio(trades, prices)
    returns = compute_clean_returns(trades, prices)
    last_value = value.iloc[-1]

    # --- VaR
    print("\n========== Historical and Parametric VaR (90%) ==========\n")######
    hist_var_pct, par_var_pct = var_hist_percent(returns), var_parametric_percent(returns)
    hist_cvar_pct, par_cvar_pct = cvar_hist_percent(returns), cvar_parametric_percent(returns)
    print(f"  HIST VaR90  = €{hist_var_pct * last_value:,.2f} ({hist_var_pct:.2%}) | "
          f"PARAM VaR90  = €{par_var_pct * last_value:,.2f} ({par_var_pct:.2%})")
    print(f"  HIST CVaR90 = €{hist_cvar_pct * last_value:,.2f} ({hist_cvar_pct:.2%}) | "
          f"PARAM CVaR90 = €{par_cvar_pct * last_value:,.2f} ({par_cvar_pct:.2%})")

    # --- Monthly max drawdowns ---
    print("\n================= Monthly max drawdown ==================\n")######
    monthly_dd = monthly_max_drawdown(returns)
    print(monthly_dd.astype(str) + '%')

    # --- Plot portfolio value + monthly drawdown in the same frame ---
    print("\n=========================================================\n")######
    fig, ax1 = plt.subplots(figsize=(12,6))
    ax1.plot(value.index, value.values, color='purple', label='Portfolio value (EUR)', linewidth=2)
    ax1.set_xlabel("Date")
    ax1.set_ylabel("Portfolio Value", color='black')
    ax1.tick_params(axis='y', labelcolor='black')
    ax1.grid(True)

    ax2 = ax1.twinx()
    ax2.bar(monthly_dd.index.to_timestamp(), monthly_dd.values,
            width=20, alpha=0.3, color='red', label='Monthly Max Drawdown')
    ax2.set_ylabel("Max Drawdown", color='red')
    ax2.tick_params(axis='y', labelcolor='red')

    lines1, labels1 = ax1.get_legend_handles_labels()
    lines2, labels2 = ax2.get_legend_handles_labels()
    ax1.legend(lines1 + lines2, labels1 + labels2, loc='upper left')

    plt.title("Portfolio Value and Monthly Max Drawdown")
    plt.tight_layout()
    plt.show()

    # --- Plot cumulative return (base 100): the fund's published NAV ---
    cumulative = cumulative_return(returns)
    plt.figure(figsize=(12,6))
    plt.plot(cumulative.index, cumulative.values, label='Portfolio')
    plt.title("Portfolio Cumulative Return (Price-driven only)")
    plt.xlabel("Date")
    plt.ylabel("Cumulative Return (Base 100)")
    plt.legend()
    plt.grid(True)
    plt.tight_layout()
    plt.show()

if __name__ == "__main__":
    main()