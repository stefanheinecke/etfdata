"""
performance_calculator.py — Calculate ETF performance metrics from price history.

Metrics calculated:
- Total return (from first to last price)
- YTD return (year-to-date)
- 1-year return (if available)
- 3-year annualized return (if available)
- Volatility (annualized)
- Sharpe ratio (assuming risk-free rate)
- Maximum drawdown
"""

import calendar
from bisect import bisect_right
from datetime import date, datetime, timedelta
from decimal import Decimal
import math


def _months_before(value: date, months: int) -> date:
    month_index = value.year * 12 + value.month - 1 - months
    year, month = divmod(month_index, 12)
    month += 1
    day = min(value.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def calculate_monthly_flows(
    fund_sizes: list[dict],
    prices: list[dict],
    months: int = 36,
    as_of: date | None = None,
) -> list[dict]:
    """Estimate net flows between dated AUM snapshots, in percent."""
    today = as_of or date.today()
    cutoff = _months_before(today, months)

    sizes = sorted(
        (row["date"], float(row["fund_size"]))
        for row in fund_sizes
        if row.get("fund_size") is not None and float(row["fund_size"]) > 0
    )
    size_dates = [row[0] for row in sizes]
    monthly_sizes = {}
    for row in sizes:
        if cutoff <= row[0] <= today:
            monthly_sizes[(row[0].year, row[0].month)] = row

    valid_prices = []
    for row in prices:
        raw_price = row.get("close_price")
        if raw_price is None:
            raw_price = row.get("nav")
        try:
            price = float(raw_price)
        except (TypeError, ValueError, OverflowError):
            continue
        if math.isfinite(price) and price > 0:
            valid_prices.append((row["date"], price))
    valid_prices.sort(key=lambda row: row[0])
    price_dates = [row[0] for row in valid_prices]

    def price_on_or_before(target: date):
        index = bisect_right(price_dates, target) - 1
        if index < 0 or (target - price_dates[index]).days > 7:
            return None
        return valid_prices[index][1]

    observations = []
    for current_date, current_size in monthly_sizes.values():
        prior_index = bisect_right(size_dates, current_date) - 2
        if prior_index < 0:
            continue
        prior_date, prior_size = sizes[prior_index]

        prior_price = price_on_or_before(prior_date)
        current_price = price_on_or_before(current_date)
        if prior_price is None or current_price is None:
            continue

        aum_growth = (current_size / prior_size - 1) * 100
        price_return = (current_price / prior_price - 1) * 100
        net_flow = aum_growth - price_return
        observations.append({
            "date": current_date.isoformat(),
            "period_start": prior_date.isoformat(),
            "period_days": (current_date - prior_date).days,
            "flow_pct": round(net_flow, 2),
            "aum_growth_pct": round(aum_growth, 2),
            "price_return_pct": round(price_return, 2),
            "direction": "outflow" if net_flow < 0 else "inflow",
        })

    return observations


def calculate_monthly_fund_flows(
    fund_sizes: list[dict],
    share_classes: list[dict],
    rate_on_or_before,
    months: int = 36,
    as_of: date | None = None,
) -> list[dict]:
    """Estimate fund net flows from complete, FX-normalized share-class data."""
    today = as_of or date.today()
    cutoff = _months_before(today, months)
    sizes = sorted(row["date"] for row in fund_sizes if row.get("date") is not None)
    monthly_dates = {}
    for snapshot_date in sizes:
        if cutoff <= snapshot_date <= today:
            monthly_dates[(snapshot_date.year, snapshot_date.month)] = snapshot_date

    def snapshot_on_or_before(series: list[dict], target: date):
        candidates = [row for row in series if row.get("date") is not None and row["date"] <= target]
        if not candidates:
            return None
        row = max(candidates, key=lambda item: item["date"])
        if (target - row["date"]).days > 7:
            return None
        return row

    observations = []
    for current_date in monthly_dates.values():
        prior_dates = [snapshot_date for snapshot_date in sizes if snapshot_date < current_date]
        if not prior_dates:
            continue
        prior_date = max(prior_dates)
        prior_assets_total = 0.0
        current_assets_total = 0.0
        expected_price_gain = 0.0
        included_classes = 0

        for share_class in share_classes:
            prior = snapshot_on_or_before(share_class.get("snapshots", []), prior_date)
            current = snapshot_on_or_before(share_class.get("snapshots", []), current_date)
            if not prior or not current:
                continue
            prior_nav = prior.get("nav")
            current_nav = current.get("nav")
            try:
                prior_nav = float(prior_nav)
                current_nav = float(current_nav)
            except (TypeError, ValueError, OverflowError):
                continue
            if not math.isfinite(prior_nav) or not math.isfinite(current_nav) or prior_nav <= 0 or current_nav <= 0:
                continue

            prior_assets = prior.get("net_assets")
            current_assets = current.get("net_assets")
            if prior_assets is None and prior.get("shares_outstanding") is not None:
                prior_assets = prior["shares_outstanding"] * prior_nav
            if current_assets is None and current.get("shares_outstanding") is not None:
                current_assets = current["shares_outstanding"] * current_nav
            try:
                prior_assets = float(prior_assets)
                current_assets = float(current_assets)
            except (TypeError, ValueError, OverflowError):
                continue
            if not math.isfinite(prior_assets) or not math.isfinite(current_assets) or prior_assets <= 0 or current_assets <= 0:
                continue

            prior_currency = prior.get("currency") or share_class.get("currency")
            current_currency = current.get("currency") or share_class.get("currency")
            prior_rate = rate_on_or_before(prior_currency, prior["date"])
            current_rate = rate_on_or_before(current_currency, current["date"])
            if prior_rate is None or current_rate is None:
                continue
            prior_assets_base = prior_assets * prior_rate
            current_assets_base = current_assets * current_rate
            prior_assets_total += prior_assets_base
            current_assets_total += current_assets_base
            expected_price_gain += prior_assets_base * (current_nav / prior_nav - 1)
            included_classes += 1

        if included_classes != len(share_classes) or prior_assets_total <= 0:
            continue
        aum_growth = (current_assets_total / prior_assets_total - 1) * 100
        price_return = expected_price_gain / prior_assets_total * 100
        net_flow = aum_growth - price_return
        observations.append({
            "date": current_date.isoformat(),
            "period_start": prior_date.isoformat(),
            "period_days": (current_date - prior_date).days,
            "flow_pct": round(net_flow, 2),
            "aum_growth_pct": round(aum_growth, 2),
            "price_return_pct": round(price_return, 2),
            "direction": "outflow" if net_flow < 0 else "inflow",
            "share_classes_used": included_classes,
        })

    return observations


def calculate_metrics(prices: list[dict], risk_free_rate: float = 0.025) -> dict:
    """
    Calculate performance metrics from a list of price records.
    
    Args:
        prices: List of dicts with keys: date (str YYYY-MM-DD), close_price (float)
        risk_free_rate: Annual risk-free rate for Sharpe calculation (default 2.5%)
    
    Returns:
        Dict with metrics: {
            'total_return': float,         # % from first to last price
            'ytd_return': float,           # % year-to-date
            'return_1y': float | None,     # % 1-year return (if available)
            'return_3y': float | None,     # % 3-year annualized return (if available)
            'volatility_annual': float,    # % annualized volatility
            'sharpe_ratio': float,         # Sharpe ratio
            'max_drawdown': float,         # % maximum drawdown
            'price_count': int,            # Number of price points
            'date_range': str,             # "YYYY-MM-DD to YYYY-MM-DD"
        }
    """
    if not prices or len(prices) < 2:
        return {
            'total_return': None,
            'ytd_return': None,
            'return_1y': None,
            'return_3y': None,
            'volatility_annual': None,
            'sharpe_ratio': None,
            'max_drawdown': None,
            'price_count': len(prices),
            'date_range': '',
        }
    
    # Sort by date ascending
    prices = sorted(prices, key=lambda p: p['date'])
    
    # Extract prices and dates
    price_list = [float(p['close_price']) for p in prices]
    date_list = [p['date'] for p in prices]
    
    # Parse dates
    try:
        if isinstance(date_list[0], str):
            dates = [datetime.fromisoformat(d).date() for d in date_list]
        else:
            dates = date_list
    except (ValueError, AttributeError):
        dates = date_list
    
    today = datetime.now().date()
    first_date = dates[0]
    last_date = dates[-1]
    
    # ─── Total Return ─────────────────────────────────────────
    first_price = price_list[0]
    last_price = price_list[-1]
    total_return = ((last_price - first_price) / first_price) * 100
    
    # ─── YTD Return ───────────────────────────────────────────
    year_start = datetime(today.year, 1, 1).date()
    ytd_price = None
    for i, d in enumerate(dates):
        if d >= year_start:
            ytd_price = price_list[i]
            break
    
    ytd_return = None
    if ytd_price is not None and ytd_price != 0:
        ytd_return = ((last_price - ytd_price) / ytd_price) * 100
    
    # ─── 1-Year Return ───────────────────────────────────────
    one_year_ago = today - timedelta(days=365)
    one_year_price = None
    for i, d in enumerate(dates):
        if d >= one_year_ago:
            one_year_price = price_list[i]
            break
    
    return_1y = None
    if one_year_price is not None and one_year_price != 0:
        # Only calculate if we have at least 200 days of data in this period
        days_in_period = (last_date - max(dates[0], one_year_ago)).days
        if days_in_period >= 200:
            return_1y = ((last_price - one_year_price) / one_year_price) * 100
    
    # ─── 3-Year Annualized Return ────────────────────────────
    three_years_ago = today - timedelta(days=365 * 3)
    three_year_price = None
    for i, d in enumerate(dates):
        if d >= three_years_ago:
            three_year_price = price_list[i]
            break
    
    return_3y = None
    if three_year_price is not None and three_year_price != 0:
        # Only calculate if we have at least 700 days of data in this period
        days_in_period = (last_date - max(dates[0], three_years_ago)).days
        if days_in_period >= 700:
            total_return_3y = ((last_price - three_year_price) / three_year_price)
            years = days_in_period / 365.25
            if years > 0:
                return_3y = ((total_return_3y + 1) ** (1 / years) - 1) * 100
    
    # ─── Daily Returns & Volatility ────────────────────────────
    daily_returns = []
    for i in range(1, len(price_list)):
        ret = (price_list[i] - price_list[i-1]) / price_list[i-1]
        daily_returns.append(ret)
    
    if daily_returns:
        mean_return = sum(daily_returns) / len(daily_returns)
        variance = sum((r - mean_return) ** 2 for r in daily_returns) / len(daily_returns)
        daily_volatility = math.sqrt(variance) if variance > 0 else 0
        volatility_annual = daily_volatility * math.sqrt(252) * 100  # 252 trading days
    else:
        volatility_annual = 0
    
    # ─── Sharpe Ratio ─────────────────────────────────────────
    excess_return = total_return - (risk_free_rate * 100)
    sharpe_ratio = 0
    if volatility_annual > 0:
        sharpe_ratio = excess_return / volatility_annual
    
    # ─── Maximum Drawdown ─────────────────────────────────────
    max_drawdown = 0
    running_max = price_list[0]
    for price in price_list[1:]:
        if price > running_max:
            running_max = price
        drawdown = (price - running_max) / running_max
        if drawdown < max_drawdown:
            max_drawdown = drawdown
    max_drawdown = max_drawdown * 100  # Convert to percentage
    
    return {
        'total_return': round(total_return, 2),
        'ytd_return': round(ytd_return, 2) if ytd_return is not None else None,
        'return_1y': round(return_1y, 2) if return_1y is not None else None,
        'return_3y': round(return_3y, 2) if return_3y is not None else None,
        'volatility_annual': round(volatility_annual, 2),
        'sharpe_ratio': round(sharpe_ratio, 2),
        'max_drawdown': round(max_drawdown, 2),
        'price_count': len(price_list),
        'date_range': f"{first_date.isoformat()} to {last_date.isoformat()}",
    }


def get_price_points_for_chart(prices: list[dict], max_points: int = 250) -> list[dict]:
    """
    Reduce price data to a manageable number of points for charting.
    Takes every Nth point to fit within max_points.
    
    Args:
        prices: List of price dicts with 'date' and 'close_price'
        max_points: Maximum number of points to return
    
    Returns:
        Filtered list of price dicts
    """
    if len(prices) <= max_points:
        return prices
    
    step = len(prices) // max_points
    return prices[::step] + [prices[-1]]  # Always include last point
