import sys
import numpy as np
import pandas as pd
import datetime as dt
import yfinance as yf
import matplotlib.pyplot as plt
from pathlib import Path

root_dir = str(Path(__file__).resolve().parents[2])  # Adjust the number of parents as needed
if root_dir not in sys.path:
    sys.path.append(root_dir)

from scripts.DataFetching.getStockPrice import load_prices
from scripts.PortfolioOptimisation.portfolio_optimiser import optimise_portfolio


TX_DIR = Path("scripts/Database/tmp_tx")            # transactions CSVs (PEA, QBTS, TradeClassic)
RESULTS_DIR = Path("scripts/Database/results")      # where initial_state saved CSVs
OUTPUT_DIR = Path("scripts/Database/strategy_out").mkdir(exist_ok=True)
PRICE_CACHE = Path("scripts/cache/prices.csv")
PRICE_VOL_CACHE = Path("scripts/Database/cache/prices_vol.csv")
METADATA_CSV = Path("scripts/Database/stock_metadata.csv")
START_DATE = "2025-01-01"
UNIVERSE = [
    "PST.MI","APC.F","INN1.DE","FVJ.MU","CMC.F","P5P.F","AAYA.F","0S1.F","OWQ.F","PHM7.F","ITB.F",
    "BMTA.F","BRYN.DE","19H.F","ENI.MI","SFW.F","RIOA.F","DP4B.F","LTP.MU","C6G.SG","STMPA.PA","E3B.F",
    "9A2.F","LGI.DE","8TC.F","FS5A.F","AIR.PA","RHM.DE","CSF.F","DAU0.F","TL0.F","WB2.F","CHQ1.MU",
    "HRS.F","MRE.F","TSFA.F","TTE.PA","3V6.F","PGR.F","LIN.F","EL.PA"
]
RISK_FREE = 0.0425       # annual RF for Sharpe calculation
CVaR_LIMIT = 0.18        # 18% CVaR90 constraint (fraction)
SINGLE_ASSET_MAX = 0.07  # 7% cap per stock
REGIONAL_TARGET = {"NA": 0.40, "EU": 0.40, "RoW": 0.20}
ALPHA_CVAR = 0.10        # CVaR at 90% level (alpha=10%)
MC_PORTFOLIOS = 5000
MIN_TRADE_FREE_WEEKLY = 40  # €40 free buys per week
FLAT_FEE_PER_ORDER = 1.0  # €1 per buy/sell except free allowance rule for buys


# ------------------------------------------------------------------------------
# region ===== Functions =====
# ------------------------------------------------------------------------------

def build_holdings_from_tx(tx_df: pd.DataFrame, prices: pd.DataFrame):          # holdings builder: compute number of shares per ticker 
    tickers = prices.columns.tolist()                                           # at last price from transactions
    holdings = pd.Series(0.0, index=tickers)
    trading_days = prices.index
    for _, r in tx_df.iterrows():
        t = r.get("ticker")
        if pd.isna(t):
            continue
        t = str(t)
        if t not in tickers:
            prices[t] = np.nan
            prices[t] = prices[t].ffill().bfill()
            holdings = holdings.reindex(prices.columns, fill_value=0.0)
        date = pd.to_datetime(r["date"], dayfirst=True)
        # effective price date
        possible = trading_days[trading_days >= date]
        if len(possible) == 0:
            continue
        eff = possible[0]
        if pd.notna(r.get("quantity")) and not np.isnan(r.get("quantity")):
            holdings[t] += float(r["quantity"])
        elif pd.notna(r.get("amount")) and not np.isnan(r.get("amount")):
            price = prices.loc[eff, t]
            if price > 0 and not np.isnan(price):
                holdings[t] += float(r["amount"]) / float(price)
    return holdings

def visualize_selected_stocks(vol_annual, ret_annual, keep_tickers):
    # Create DataFrame with just the two features
    df = pd.DataFrame({
        "volatility": vol_annual,
        "returns": ret_annual
    })

    # Mark selected tickers
    df["selected"] = df.index.isin(keep_tickers)

    # Plot
    plt.figure(figsize=(10, 6))
    plt.scatter(df.loc[~df["selected"], "volatility"],
                df.loc[~df["selected"], "returns"],
                c="gray", alpha=0.5, label="Universe")
    plt.scatter(df.loc[df["selected"], "volatility"],
                df.loc[df["selected"], "returns"],
                c="red", alpha=0.8, label="Selected", edgecolors="black")

    # Annotate tickers
    for ticker, row in df.iterrows():
        plt.text(row["volatility"], row["returns"], ticker, fontsize=8, alpha=0.7)

    plt.xlabel("Volatility")
    plt.ylabel("Returns")
    plt.title("Stock Selection Visualization")
    plt.legend()
    plt.grid(True)
    plt.tight_layout()
    plt.show()

def plot_region_comparison(current_weights, res_weights, regions_map):

    def compute_region_weights(weights):
        region_w = {}
        for ticker, w in weights.items():
            if pd.isna(w) or w == 0:
                continue
            region = regions_map.get(ticker, "RoW")
            region_w[region] = region_w.get(region, 0) + float(w)
        total = sum(region_w.values())
        for r in region_w:
            region_w[r] /= total
        return region_w

    cur_region = compute_region_weights(current_weights)
    opt_region = compute_region_weights(res_weights)

    # Ensure same set of regions
    all_regions = sorted(set(cur_region.keys()).union(opt_region.keys()))
    cur_vals = [cur_region.get(r, 0) for r in all_regions]
    opt_vals = [opt_region.get(r, 0) for r in all_regions]

    # --- Plot side by side bar chart ---
    x = np.arange(len(all_regions))
    width = 0.35

    plt.figure(figsize=(10, 6))
    plt.bar(x - width/2, cur_vals, width, label='Current')
    plt.bar(x + width/2, opt_vals, width, label='Optimized')
    plt.xticks(x, all_regions)
    plt.ylabel("Weight")
    plt.title("Portfolio Regional Allocation: Current vs Optimized")
    plt.legend()
    plt.grid(axis='y')
    plt.tight_layout()
    plt.show()


# ------------------------------------------------------------------------------
# region ======= Main =======
# ------------------------------------------------------------------------------

def main():
    # load transactions: Trade Classic only
    tx_list = {}
    for name, p in [("TradeClassic", TX_DIR / "trade_classic_dca.csv")]:
        if p.exists():
            tx_list[name] = pd.read_csv(p)
        else:
            print(f"No transaction history found for {name} at {p}")
            raise SystemExit("Exiting script due to missing transaction file.")

    # load prices for return: prefer cache if exists
    if PRICE_CACHE.exists():
        prices = pd.read_csv(PRICE_CACHE, index_col=0, parse_dates=True)
    else:
        raw = yf.download(UNIVERSE, start=START_DATE, end=dt.datetime.now().strftime("%Y-%m-%d"), auto_adjust=True)
        prices = raw["Close"] if "Close" in raw else raw
        prices = prices.sort_index().ffill().bfill()
        prices.to_csv(PRICE_CACHE)

    prices = prices.sort_index().ffill().bfill()                                # UNIVERSE + PEA + Quantum

    # load prices for vol: prefer cache if exists
    if PRICE_VOL_CACHE.exists():
        prices_vol = pd.read_csv(PRICE_VOL_CACHE, index_col=0, parse_dates=True)
    else:
        raw_vol = yf.download(UNIVERSE, start=START_DATE, end=dt.datetime.now().strftime("%Y-%m-%d"), auto_adjust=False)
        prices_vol = raw_vol["Close"] if "Close" in raw_vol else raw_vol
        prices_vol = prices_vol.sort_index().ffill().bfill()
        prices_vol.to_csv(PRICE_VOL_CACHE)

    prices_vol = prices_vol.sort_index().ffill().bfill()                        # UNIVERSE + PEA + Quantum

    # --- Initial state reconstruction ---  
    print("\n================== Initial portfolio ====================\n")######  
    holdings_total = sum(
        (build_holdings_from_tx(df, prices) for df in tx_list.values() if not df.empty),
        pd.Series(0.0, index=prices.columns)
    )
    val = holdings_total * prices_vol.iloc[-1]
    total_value = val.sum()

    current_weights = val / total_value

    print(f"Total portfolio value: €{total_value:,.2f}")

    # compute portfolio returns from holdings (price-driven)
    prices = prices.loc[:, prices.columns.intersection(UNIVERSE)]
    prices_vol = prices_vol.loc[:, prices_vol.columns.intersection(UNIVERSE)]   # trimm down to the exact set of UNIVERS
    # This approach removes “artificial jumps” from contributions, which is good if you want time-weighted return (TWR).
    # Money-weighted return (MWR, i.e. IRR), you’d need to explicitly account for deposits/withdrawals.

    returns_df = prices.pct_change(fill_method=None).dropna(how='all')       
    returns_vol = prices_vol.pct_change(fill_method=None).dropna(how='all')

    # compute per-asset annual mean returns and covariance (using daily returns -> annualize by 252)
    ret_annual = (1 + returns_df.mean()) ** 252 - 1
    vol_annual = returns_vol.std() * np.sqrt(252)


############################ Portfolio Optimisation ############################

    # --- Compute weighted region exposure ---
    meta = pd.read_csv(METADATA_CSV)
    meta = meta.set_index("ticker")
    regions_map = {t: meta.loc[t, "region"] if t in meta.index else "RoW" for t in prices.columns}
    region_weights = {}
    for ticker, weight in current_weights.items():
        if pd.isna(weight) or weight == 0:                                      # skip NaN or empty positions
            continue
        region = regions_map.get(ticker, "RoW")
        region_weights[region] = region_weights.get(region, 0) + float(weight)

    total = sum(region_weights.values())
    if total == 0:
        print("⚠️ Portfolio has no value, cannot plot region weights.")
    else:
        for r in region_weights:
            region_weights[r] /= total

        labels = list(region_weights.keys())
        sizes = list(region_weights.values())

        plt.figure(figsize=(8, 6))
        plt.pie(sizes, labels=labels, autopct='%1.1f%%', startangle=140)
        plt.title("Portfolio Weight by Region")
        plt.axis("equal")
        plt.show()

    # --- Z-scores clustering to exclude outliers  ---
    z_vol = (vol_annual - vol_annual.mean()) / vol_annual.std()
    z_ret = (ret_annual - ret_annual.mean()) / ret_annual.std()
    outlier_mask = (z_vol.abs() > 2) | (z_ret.abs() > 0.7)
    keep_tickers = [boolean for boolean, outlier in zip(prices.columns, outlier_mask) if not outlier]

    visualize_selected_stocks(vol_annual, ret_annual, keep_tickers)


    # --- Monte Carlo for constrained max sharp portfolio optimisation ---  
    print("\n================= Optimisation results ==================\n")######           
    print(f"{len(prices.columns) - len(keep_tickers)} outliers excluded after clustering")                       
    res = optimise_portfolio(                                                   
        keep_tickers=keep_tickers,
        current_weights=current_weights,
        total_value_eur=total_value,
        ret_annual=ret_annual,
        returns_df=returns_df,                                                  # daily returns (adjusted)
        prices_today=prices_vol.iloc[-1],                                       # use last (raw) close in EUR
        regions_map=regions_map,
        rf=RISK_FREE,
        cvar90_limit=CVaR_LIMIT
    )                                                                           # return an Object type

    print("\nOptimized weights:")
    print(res.weights.round(4))
    print("\n\nExpected annual return:", f"{res.expected_annual_ret:.2%}")
    print("Expected excess (EUR):", f"€{res.expected_excess_eur:,.2f}")
    print("Total rebalance cost:", f"€{res.total_rebalance_cost:,.2f}")
    print("Net expected gain:", f"€{res.net_expected_gain:,.2f}")
    print("\n\nOrders:")
    for o in res.orders:
        print(f"{o.ticker:8} {o.action:4} qty={o.quantity:.6f} val=€{o.value_eur:,.0f} fee=€{o.fee_eur:.0f}")

    plot_region_comparison(current_weights, res.weights, regions_map)

    print(len(current_weights), "   ",len(res.weights))

if __name__ == "__main__":
    main()