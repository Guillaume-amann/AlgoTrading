import pandas as pd
import datetime as dt
import numpy as np
import matplotlib.pyplot as plt
import yfinance as yf
from pathlib import Path
from scipy.stats import norm
from scripts.DataFetching.getStockPrice import load_prices


TX_CSVS = {"PEA": "scripts/Database/tmp_tx/pea_tx.csv", 
           "QBTS": "scripts/Database/tmp_tx/qbts_tx.csv",
           "TradeClassic": "scripts/Database/tmp_tx/trade_classic_dca.csv"}
PRICE_CACHE = Path("../Database/cache/prices.csv")
START_DATE = "2025-01-01"
UNIVERSE = [
    "PST.MI","APC.F","INN1.DE","FVJ.MU","CMC.F","P5P.F","AAYA.F","0S1.F","OWQ.F","PHM7.F","ITB.F",
    "BMTA.F","BRYN.DE","19H.F","ENI.MI","SFW.F","RIOA.F","DP4B.F","LTP.MU","C6G.SG","STMPA.PA","E3B.F",
    "9A2.F","LGI.DE","8TC.F","FS5A.F","AIR.PA","RHM.DE","CSF.F","DAU0.F","TL0.F","WB2.F","CHQ1.MU",
    "HRS.F","MRE.F","TSFA.F","TTE.PA","3V6.F","PGR.F","LIN.F"
]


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

def read_tx(csv):
    df = pd.read_csv(csv)
    # ISO YYYY-MM-DD
    df['date'] = pd.to_datetime(df['date'], errors='coerce', dayfirst=True)
    if 'quantity' not in df.columns:
        df['quantity'] = np.nan
    if 'amount' not in df.columns:
        df['amount'] = np.nan
    df = df.dropna(subset=['date'])
    return df.sort_values('date').reset_index(drop=True)

def build_portfolio(tx_df, prices):
    trading_days = prices.index
    tickers = prices.columns.tolist()
    holdings = pd.DataFrame(0.0, index=trading_days, columns=tickers)
    position = pd.Series(0.0, index=tickers)

    for _, row in tx_df.iterrows():
        t = row['ticker']
        date = row['date']

        if t not in tickers:
            prices[t] = np.nan
            prices[t] = prices[t].ffill().bfill()
            holdings[t] = 0.0
            position[t] = 0.0

        future_days = trading_days[trading_days >= date]
        if len(future_days) == 0:
            # Transaction is after last price, skip it
            continue
        eff_date = future_days[0]

        if pd.notna(row['quantity']):
            position[t] += row['quantity']
        elif pd.notna(row['amount']):
            price = prices.loc[eff_date, t]
            if price > 0:
                position[t] += row['amount'] / price

        holdings.loc[eff_date:] = position.values

    portfolio_value = (holdings * prices).sum(axis=1)
    return portfolio_value

def compute_clean_returns(tx_df, prices):
    """
    Compute daily portfolio returns that exclude artificial jumps
    from new investments. Only price-driven changes are captured.
    """
    trading_days = prices.index
    tickers = prices.columns.tolist()

    # Step 1: build daily holdings (same as build_portfolio, but track shares only)
    holdings = pd.DataFrame(0.0, index=trading_days, columns=tickers)
    position = pd.Series(0.0, index=tickers)

    for _, row in tx_df.iterrows():
        t = row['ticker']
        date = row['date']

        if t not in tickers:
            continue

        future_days = trading_days[trading_days >= date]
        if len(future_days) == 0:
            continue
        eff_date = future_days[0]

        # Update only number of shares (no artificial jump from "amount" injection)
        if pd.notna(row['quantity']):
            position[t] += row['quantity']
        elif pd.notna(row['amount']):
            price = prices.loc[eff_date, t]
            if price > 0:
                position[t] += row['amount'] / price

        holdings.loc[eff_date:] = position.values

    # Step 2: daily portfolio returns from holdings × price changes
    prices_filled = prices.ffill().bfill()
    asset_returns = prices_filled.pct_change(fill_method=None)
    clean_returns = (holdings.shift() * asset_returns).sum(axis=1) / (holdings.shift() * prices.shift()).sum(axis=1)

    return clean_returns.dropna()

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
    tx_list = {name: read_tx(csv) for name, csv in TX_CSVS.items()}
    tickers = [
        "PST.MI","APC.F","INN1.DE","FVJ.MU","CMC.F","P5P.F","AAYA.F","0S1.F","OWQ.F","PHM7.F","ITB.F",
        "BMTA.F","BRYN.DE","19H.F","ENI.MI","SFW.F","RIOA.F","DP4B.F","LTP.MU","C6G.SG","STMPA.PA","E3B.F",
        "9A2.F","LGI.DE","8TC.F","FS5A.F","AIR.PA","RHM.DE","CSF.F","DAU0.F","TL0.F","WB2.F","CHQ1.MU",
        "HRS.F","MRE.F","TSFA.F","TTE.PA","3V6.F","PGR.F","LIN.F","RQ0.F","ACA.PA","AMUN.PA","34Q0.F"
    ]
    tickers = sorted(tickers)

    start = START_DATE
    end = dt.datetime.now().strftime("%Y-%m-%d")
    prices = load_prices(tickers, start=start, end=end, force_reload=True)
    prices_vol = load_prices(tickers, start=start, end=end, force_reload=True)

    # --- Portfolios
    portfolios = {name: build_portfolio(df, prices) for name, df in tx_list.items()}
    total = pd.concat(portfolios.values(), axis=1).sum(axis=1)
    portfolios["Total"] = total
    portfolios_return = {name: compute_clean_returns(df, prices) for name, df in tx_list.items()}
    portfolios_vol = {name: compute_clean_returns(df, prices_vol) for name, df in tx_list.items()}
    tx_total = pd.concat(tx_list.values(), ignore_index=True)
    portfolios_return['Total'] = compute_clean_returns(tx_total, prices)
    portfolios_vol['Total'] = compute_clean_returns(tx_total, prices_vol)

    # --- VaR
    print("\n========== Historical and Parametric VaR (90%) ==========\n")######
    for name in portfolios_vol.keys():  # note: use returns dict
        returns = portfolios_vol[name].dropna()
        last_value = portfolios[name].iloc[-1]

        # VaR
        hist_var_pct = var_hist_percent(returns)
        hist_var_d = var_hist_dollar(returns, last_value)
        par_var_pct = var_parametric_percent(returns)
        par_var_d = var_parametric_dollar(returns, last_value)

        # CVaR
        hist_cvar_pct = cvar_hist_percent(returns)
        hist_cvar_d = cvar_hist_dollar(returns, last_value)
        par_cvar_pct = cvar_parametric_percent(returns)
        par_cvar_d = cvar_parametric_dollar(returns, last_value)

        print(f"{name}:")
        print(f"  HIST VaR90  = €{hist_var_d:,.2f} ({hist_var_pct:.2%}) | "
            f"PARAM VaR90  = €{par_var_d:,.2f} ({par_var_pct:.2%})")
        print(f"  HIST CVaR90 = €{hist_cvar_d:,.2f} ({hist_cvar_pct:.2%}) | "
            f"PARAM CVaR90 = €{par_cvar_d:,.2f} ({par_cvar_pct:.2%})")
    

    # --- Monthly max drawdowns ---
    print("\n================= Monthly max drawdown ==================\n")######
    monthly_dd = {name: monthly_max_drawdown(series) for name, series in portfolios_return.items()}
    print(monthly_dd['Total'].astype(str) + '%')


    # --- Plot Total Portfolio + Drawdown in the same frame ---
    print("\n=========================================================\n")######
    fig, ax1 = plt.subplots(figsize=(12,6))

    # Total portfolio line
    ax1.plot(portfolios['Total'].index, portfolios['Total'].values,
             color='purple', label='Total Portfolio', linewidth=2)
    ax1.plot(portfolios['Total'].index, portfolios['PEA'].values,
             color='lightblue', label='PEA', linewidth=2)
    ax1.plot(portfolios['Total'].index, portfolios['QBTS'].values,
             color='gray', label='Quatum', linewidth=2)
    ax1.plot(portfolios['Total'].index, portfolios['TradeClassic'].values,
             color='lightgray', label='TradeDCA', linewidth=2)
    ax1.plot(portfolios['Total'].index, portfolios['QBTS'].values+portfolios['TradeClassic'].values,
             color='black', label='Total Portfolio', linewidth=2)
    ax1.set_xlabel("Date")
    ax1.set_ylabel("Portfolio Value", color='black')
    ax1.tick_params(axis='y', labelcolor='black')
    ax1.grid(True)

    # Twin axis for monthly drawdown starting April
    ax2 = ax1.twinx()
    monthly_dd_total = monthly_dd['Total']

    # Filter for April 2025 onwards
    monthly_dd_total = monthly_dd_total[monthly_dd_total.index >= pd.Period("2025-04")]

    ax2.bar(monthly_dd_total.index.to_timestamp(), monthly_dd_total.values,
            width=20, alpha=0.3, color='red', label='Monthly Max Drawdown')
    ax2.set_ylabel("Max Drawdown", color='red')
    ax2.tick_params(axis='y', labelcolor='red')

    # Combine legends
    lines1, labels1 = ax1.get_legend_handles_labels()
    lines2, labels2 = ax2.get_legend_handles_labels()
    ax1.legend(lines1 + lines2, labels1 + labels2, loc='upper left')

    plt.title("Total Portfolio Value and Monthly Max Drawdown")
    plt.tight_layout()
    plt.show()

    # --- Compute clean returns for each portfolio ---
    clean_returns = {name: compute_clean_returns(df, prices) for name, df in tx_list.items()}
    cumulative = {name: cumulative_return(ret) for name, ret in clean_returns.items()}

    # --- Plot cumulative returns ---
    plt.figure(figsize=(12,6))
    for name, series in cumulative.items():
        plt.plot(series.index, series.values, label=name)

    plt.title("Portfolio Cumulative Returns (Price-driven only)")
    plt.xlabel("Date")
    plt.ylabel("Cumulative Return (Base 100)")
    plt.legend()
    plt.grid(True)
    plt.tight_layout()
    plt.show()

    output_dir = Path("scripts/Database/results")
    output_dir.mkdir(exist_ok=True)

    # Save portfolio values
    portfolios_df = pd.concat(portfolios, axis=1)
    portfolios_df.to_csv(output_dir / "portfolio_values.csv")

    # Save clean returns
    returns_df = pd.concat(portfolios_return, axis=1)
    returns_df.to_csv(output_dir / "portfolio_returns.csv")

    # Save cumulative returns
    cumulative_df = pd.concat(cumulative, axis=1)
    cumulative_df.to_csv(output_dir / "portfolio_cumulative.csv")

    # Save monthly max drawdowns
    monthly_dd_df = pd.concat(monthly_dd, axis=1)
    monthly_dd_df.to_csv(output_dir / "monthly_max_drawdown.csv")

if __name__ == "__main__":
    main()