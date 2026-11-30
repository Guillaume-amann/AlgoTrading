import numpy as np
import pandas as pd

class Order:
    def __init__(self, ticker: str, action: str, quantity: float, price: float, value_eur: float, fee_eur: float):
        self.ticker = ticker
        self.action = action
        self.quantity = quantity
        self.price = price
        self.value_eur = value_eur
        self.fee_eur = fee_eur

    def __repr__(self):
        return (
            f"Order(ticker={self.ticker!r}, action={self.action!r}, "
            f"quantity={self.quantity}, price={self.price}, "
            f"value_eur={self.value_eur}, fee_eur={self.fee_eur})"
        )

class OptimResult:
    def __init__(
        self,
        weights: pd.Series,
        expected_annual_ret: float,
        expected_excess_eur: float,
        total_rebalance_cost: float,
        net_expected_gain: float,
        orders: list[Order],
        sharpe: float,
        cvar90: float,
        vol_annual: float,
        diagnostics: dict[str, object],
        region_weights: dict[str, float]
    ):
        self.weights = weights
        self.expected_annual_ret = expected_annual_ret
        self.expected_excess_eur = expected_excess_eur
        self.total_rebalance_cost = total_rebalance_cost
        self.net_expected_gain = net_expected_gain
        self.orders = orders
        self.sharpe = sharpe
        self.cvar90 = cvar90
        self.vol_annual = vol_annual
        self.diagnostics = diagnostics
        self.region_weights = region_weights

    def __repr__(self):
        return (
            f"OptimResult(weights={self.weights}, expected_annual_ret={self.expected_annual_ret}, "
            f"expected_excess_eur={self.expected_excess_eur}, total_rebalance_cost={self.total_rebalance_cost}, "
            f"net_expected_gain={self.net_expected_gain}, orders={self.orders}, sharpe={self.sharpe}, "
            f"cvar90={self.cvar90}, vol_annual={self.vol_annual}, diagnostics={self.diagnostics}, "
            f"region_weights={self.region_weights})"
        )

def optimise_portfolio(
    keep_tickers: list[str],
    current_weights: pd.Series,
    total_value_eur: float,
    ret_annual: pd.Series,
    returns_df: pd.DataFrame,
    prices_today: pd.Series,
    regions_map: dict[str, str],
    rf: float = 0.0425,
    n_draws: int = 50000,
    per_asset_cap: float = 0.15,
    region_cap: float = 0.5,
    cvar90_limit: float = 1,
    slippage_rate: float = 0.001,
    free_buy_allowance_eur: float = 40.0,
    fee_per_order: float = 1.0
) -> OptimResult:

    rng = np.random.default_rng(123)
    tickers = sorted([t for t in keep_tickers])
    ret_annual = ret_annual.reindex(tickers).ffill().bfill()
    prices_today = prices_today.reindex(tickers).ffill().bfill()
    current_weights = current_weights.reindex(tickers).ffill().bfill()
    returns_df = returns_df.loc[:, returns_df.columns.intersection(tickers)].dropna(how="all")
    cov_annual = returns_df.cov().reindex(index=tickers, columns=tickers).ffill().bfill() * 252

    # Helper: evaluate weights for sharpe, vol, expected return, CVaR
    def evaluate_weights(w: np.ndarray):
        mu = float(np.dot(w, ret_annual.values))
        vol = float(np.sqrt(w @ cov_annual.values @ w))
        sharpe = (mu - rf) / vol if vol > 0 else -999.0
        port_daily = returns_df.ffill().bfill().dot(w)
        q = np.quantile(port_daily, 0.10)
        tail_mean = port_daily[port_daily <= q].mean() if len(port_daily) > 0 else 0.0
        cvar90 = -float(tail_mean)
        region_weights = {}
        for i, ticker in enumerate(tickers):
            region = regions_map.get(ticker, "RoW")
            region_weights[region] = region_weights.get(region, 0) + w[i]
        total_region_weight = sum(region_weights.values())
        if total_region_weight > 0:
            for region in region_weights:
                region_weights[region] /= total_region_weight
        return sharpe, vol, mu, cvar90, region_weights

    # --- Monte Carlo search ---
    best_candidates = []
    draws = 0
    feasible = 0
    max_kept = 2000  # Keep top 2000 candidates by Sharpe ratio

    # Precompute tickers by region for later use
    tickers_by_region = {}
    for t in tickers:
        r = regions_map.get(t, "RoW")
        tickers_by_region.setdefault(r, []).append(t)

    while draws < n_draws and len(best_candidates) < max_kept:
        draws += 1
        w = rng.dirichlet(np.ones(len(tickers)))
        w = np.clip(w, 0.0, None)
        s = w.sum()
        if s <= 0:
            continue
        w /= s

        sharpe, vol, mu, cvar90, region_weights = evaluate_weights(w)

        # Check constraints
        if (w > per_asset_cap).any() or cvar90 > cvar90_limit or any(v > region_cap for v in region_weights.values()):
            continue

        # Store candidate
        best_candidates.append({"w": w.copy(), "sharpe": sharpe, "vol": vol, "mu": mu, "cvar90": cvar90, "reg": region_weights})
    best_candidates = sorted(best_candidates, key=lambda d: d["sharpe"], reverse=True)[:max_kept]
    top_k = best_candidates[:50]                                                # Use top 10 for further analysis








                                                                                # region you are here
    # --- Estimate actual performance gain ---
    def compute_orders_and_costs(w_target: np.ndarray):
        target_values = np.round(w_target * total_value_eur)
        current_values = np.round(current_weights.values * total_value_eur)
        delta_values = target_values - current_values
        print(len(delta_values))
        orders, buys = [], []
        total_fees = total_slippage = total_buy_value = 0.0
        cash_available = 0.0

        # --- First collect sells ---
        for i, t in enumerate(tickers):
            dv = delta_values[i]
            p = float(prices_today[t])
            if abs(dv) < 1: 
                continue
            qty = dv / p
            if qty < 0:  # sell
                val = -dv
                fee = fee_per_order
                slippage = val * slippage_rate
                total_fees += fee
                total_slippage += slippage
                cash_available += val - (fee + slippage)   # add proceeds net of costs
                orders.append(Order(ticker=t, action="sell", quantity=-qty, price=p, value_eur=val, fee_eur=fee))
            else:
                buys.append((t, qty, p, dv))

        # --- Then process buys (with allowance logic) ---
        buys_sorted = sorted(buys, key=lambda x: x[3], reverse=True)
        remaining_allowance = round(float(free_buy_allowance_eur))
        for t, qty, p, val in buys_sorted:
            if cash_available < val:
                # not enough cash -> either break or partial fill
                continue  
            v_rounded = round(val)
            if remaining_allowance > 0 and v_rounded <= remaining_allowance:
                fee = 0.0
                remaining_allowance -= v_rounded
            else:
                fee = fee_per_order
            slippage = val * slippage_rate
            total_fees += fee
            total_slippage += slippage
            cash_available -= (val + fee + slippage)
            total_buy_value += val
            orders.append(Order(ticker=t, action="buy", quantity=qty, price=p, value_eur=val, fee_eur=fee))

        return orders, total_fees + total_slippage, total_buy_value














    # evaluate top candidates
    results = []
    for candidate in top_k:
        expected_excess = (candidate["mu"] - float(np.dot(current_weights.values, ret_annual.values))) * total_value_eur
        orders, total_costs, total_buy_value = compute_orders_and_costs(candidate["w"])
        net_expected = expected_excess - total_costs
        results.append({"w": candidate["w"], "sharpe": candidate["sharpe"], "mu": candidate["mu"], 
                        "vol": candidate["vol"], "cvar90": candidate["cvar90"], "region_balance": candidate["reg"],
                        "expected_excess_eur": expected_excess, "total_costs": total_costs,
                        "net_expected": net_expected, "orders": orders,
                        "total_buy_value": total_buy_value})

    best_by_net = sorted(results, key=lambda r: r["net_expected"], reverse=True)[0]

    res = OptimResult(
        weights=pd.Series(best_by_net["w"], index=tickers),
        expected_annual_ret=best_by_net["mu"],
        expected_excess_eur=best_by_net["expected_excess_eur"],
        total_rebalance_cost=best_by_net["total_costs"],
        net_expected_gain=best_by_net["net_expected"],
        orders=best_by_net["orders"],
        sharpe=best_by_net["sharpe"],
        cvar90=best_by_net["cvar90"],
        region_weights=best_by_net["region_balance"],
        vol_annual=best_by_net["vol"],
        diagnostics={"n_draws": draws, "n_feasible_kept": feasible,
                     "top_candidates_sharpe": [c["sharpe"] for c in best_candidates[:10]]}
    )

    return res