"""
TrueETF Scoring Service
Computes individual ETF TrueETF Scores (1–10) and Portfolio TrueETF Scores.

Individual score = equally weighted absolute quality score across 6 structural
metrics: Holdings HHI, Country Diversity, Sector Diversity, Currency Diversity,
Fund Size, and Number of Holdings. Price-history based metrics are intentionally
excluded for now.

Scores are cached per ETF in the etf_scores table (see compute_trueetf_scores)
so repeat requests don't recompute holdings/allocation snapshots every time.

Portfolio score = weighted avg base − overlap penalty + allocation bonus
"""
import math
from datetime import datetime
from typing import List, Optional, Dict
from uuid import UUID
from sqlalchemy.orm import Session
from app.schemas import ETF, ETFScore
from app.services.asset_classes import equity_analytics_supported, normalize_asset_class
from app.services.analytics_service import _holdings_snapshot, _allocation_snapshot, allocation_diversity
from app.services.fx_service import get_latest_rate
from app.services.etf_history import get_etf_version, get_fund_size_snapshot, latest_etf_query

# ---------------------------------------------------------------------------
# Scoring configuration
# ---------------------------------------------------------------------------
SCORE_COMPONENTS = (
    "hhi",
    "geo_div",
    "sector_div",
    "currency_div",
    "fund_size_log10",
    "num_holdings",
)

# Absolute reference ranges (worst, best) for each metric.
# Score = clamp((value − worst) / (best − worst), 0, 1)
# For "lower is better" metrics worst > best, so the formula naturally inverts.
SCORE_RANGES = {
    "hhi":              (5000,   50),   # lower is better; worst = 5000, best = 50
    "geo_div":          ( 0.0, 0.80),   # fraction; worst = 0, best = 0.80
    "sector_div":       ( 0.0, 0.80),   # fraction; worst = 0, best = 0.80
    "currency_div":     ( 0.0, 0.80),   # fraction; worst = 0, best = 0.80
    "fund_size_log10":  ( 7.0, 10.0),   # log10(USD); worst = $10M, best = $10B
    "num_holdings":     (   5,  300),   # count; worst = 5 holdings, best = 300
}


# ---------------------------------------------------------------------------
# Raw metric computation for a single ETF
# ---------------------------------------------------------------------------
def _compute_raw_metrics(db: Session, etf: ETF, valid_date=None) -> Optional[Dict]:
    """
    Compute the 6 TrueETF Quality Score metrics from existing DB tables.
    Returns None if the asset class doesn't support equity-style holdings analytics.
    """
    if not equity_analytics_supported(etf.asset_class):
        return None

    # ── Holdings: HHI ────────────────────────────────────────────────────────
    snapshot = _holdings_snapshot(db, etf.identity_id, valid_date)
    hhi = None
    num_holdings = None
    if snapshot["status"] == "available":
        num_holdings = len(snapshot["weights"])
        hhi = sum(w * w for w in snapshot["weights"].values())

    # ── Allocations: country, sector, and currency diversification ─────────
    country = _allocation_snapshot(db, etf.identity_id, "country", valid_date)
    sector = _allocation_snapshot(db, etf.identity_id, "sector", valid_date)
    currency = _allocation_snapshot(db, etf.identity_id, "currency", valid_date)
    geo_div, sector_div, currency_div = (
        allocation_diversity(country), allocation_diversity(sector), allocation_diversity(currency),
    )

    # ── Fund size: convert to USD for a currency-neutral comparison ────────
    fund_size_usd = None
    fund_size_log10 = None
    fund_size_snapshot = get_fund_size_snapshot(db, etf.identity_id, valid_date)
    fund_size_currency = (
        fund_size_snapshot.currency if fund_size_snapshot and fund_size_snapshot.currency
        else etf.currency
    )
    if fund_size_snapshot and fund_size_snapshot.fund_size and fund_size_currency:
        rate = get_latest_rate(db, fund_size_currency)
        if rate:
            fund_size_usd = fund_size_snapshot.fund_size * rate
            if fund_size_usd > 0:
                fund_size_log10 = math.log10(fund_size_usd)

    return {
        "hhi": round(hhi, 1) if hhi is not None else None,
        "geo_div": round(geo_div, 4) if geo_div is not None else None,
        "sector_div": round(sector_div, 4) if sector_div is not None else None,
        "currency_div": round(currency_div, 4) if currency_div is not None else None,
        "fund_size_log10": round(fund_size_log10, 4) if fund_size_log10 is not None else None,
        "num_holdings": num_holdings,
        # Extra display fields
        "fund_size_usd": round(fund_size_usd) if fund_size_usd is not None else None,
        "country_coverage": country["coverage"],
        "sector_coverage": sector["coverage"],
        "currency_coverage": currency["coverage"],
    }


# ---------------------------------------------------------------------------
# Absolute metric scorer
# ---------------------------------------------------------------------------
def _absolute_score(metric: str, value: float) -> float:
    """
    Map a raw metric value to a 0–1 quality score using fixed reference ranges.
    0 = worst realistic value, 1 = best realistic value.
    Works for both higher-is-better and lower-is-better metrics because
    SCORE_RANGES encodes direction via (worst, best) ordering.
    """
    worst, best = SCORE_RANGES[metric]
    if best == worst:
        return 0.5
    return max(0.0, min(1.0, (value - worst) / (best - worst)))


# ---------------------------------------------------------------------------
# Score a single ETF (no caching — always recomputes from raw data)
# ---------------------------------------------------------------------------
def _score_one_etf(db: Session, etf: ETF, valid_date=None) -> Dict:
    raw = _compute_raw_metrics(db, etf, valid_date)
    if raw is None:
        return {
            "trueetf_score": None, "insufficient_data": True, "status": "unavailable",
            "reason": "Unsupported asset class for equity scoring",
        }

    available_components = [c for c in SCORE_COMPONENTS if raw.get(c) is not None]
    missing_components = [c for c in SCORE_COMPONENTS if c not in available_components]
    metric_scores = {c: _absolute_score(c, raw[c]) for c in available_components}

    if len(metric_scores) != len(SCORE_COMPONENTS):
        return {
            "trueetf_score": None, "insufficient_data": True, "status": "unavailable",
            "reason": "Missing or unreliable score components: " + ", ".join(missing_components),
            **raw,
            "available_components": available_components,
            "missing_components": missing_components,
        }

    raw_score = sum(metric_scores.values()) / len(SCORE_COMPONENTS)
    return {
        "trueetf_score": round(1.0 + raw_score * 9.0, 1),
        "status": "available", "reason": None, "insufficient_data": False,
        **raw,
        "metric_scores": {m: round(v, 3) for m, v in metric_scores.items()},
        "available_components": available_components,
        "missing_components": missing_components,
    }


def _store_score(db: Session, etf_id: UUID, payload: Dict) -> datetime:
    """Upsert the cached score row for one ETF. Returns the stored timestamp."""
    now = datetime.utcnow()
    row = db.query(ETFScore).filter(ETFScore.etf_id == etf_id).first()
    if row is None:
        row = ETFScore(etf_id=etf_id)
        db.add(row)
    row.trueetf_score = payload.get("trueetf_score")
    row.status = payload["status"]
    row.data = payload
    row.calculated_at = now
    db.commit()
    return now


# ---------------------------------------------------------------------------
# Public API: compute_trueetf_scores
# ---------------------------------------------------------------------------
def compute_trueetf_scores(
    db: Session,
    etf_ids: Optional[List[UUID]] = None,
    force_recalculate: bool = False,
    valid_date=None,
) -> List[Dict]:
    """
    Compute TrueETF Score for all ETFs (or a UUID-filtered subset).
    Cached results are reused unless force_recalculate=True (used by the admin
    "Recalculate All Scores" action) or no cache entry exists yet for an ETF.
    Returns list sorted by score descending (None scores last).
    """
    query = latest_etf_query(db, valid_date)
    if etf_ids is not None:
        query = query.filter(ETF.identity_id.in_(etf_ids))
    etfs = query.order_by(ETF.isin).all()

    cached_by_id = {}
    if not force_recalculate and etfs:
        cached_rows = db.query(ETFScore).filter(ETFScore.etf_id.in_([e.identity_id for e in etfs])).all()
        cached_by_id = {row.etf_id: row for row in cached_rows}

    results = []
    for etf in etfs:
        supported = equity_analytics_supported(etf.asset_class)
        identity_id = etf.identity_id
        cached = cached_by_id.get(identity_id)
        expected_valid_date = etf.valid_date.isoformat()
        if cached is not None and cached.data.get("valid_date") != expected_valid_date:
            cached = None
        if cached is not None:
            payload = dict(cached.data)
            calculated_at = cached.calculated_at
        else:
            payload = _score_one_etf(db, etf, valid_date)
            payload["valid_date"] = expected_valid_date
            calculated_at = _store_score(db, identity_id, payload)

        results.append({
            "etf_id": str(identity_id),
            "isin": etf.isin,
            "name": etf.name,
            "asset_class": normalize_asset_class(etf.asset_class),
            "equity_analytics_supported": supported,
            "calculated_at": calculated_at.isoformat() if calculated_at else None,
            **payload,
        })

    results.sort(key=lambda x: x.get("trueetf_score") or 0, reverse=True)
    return results


# ---------------------------------------------------------------------------
# Public API: compute_portfolio_score
# ---------------------------------------------------------------------------
def compute_portfolio_score(
    db: Session,
    portfolio: List[Dict],   # [{"etf_id": str(UUID), "weight": float}, ...]
) -> Dict:
    """
    TrueETF Portfolio Score.
      base          = Σ w_i * trueetf_score_i
      overlap_penalty = weighted avg pairwise weight_overlap * 2  (max 2 pts)
      allocation_bonus= max(0, portfolio_geo_div − avg_individual_geo_div)  (0–1 pt)
      final         = clamp(base − penalty + bonus, 1, 10)
    """
    from app.services.analytics_service import AnalyticsService

    active = [{**p, "etf_id": str(p["etf_id"])} for p in portfolio if p.get("weight", 0) > 0 and p.get("etf_id")]
    if not active:
        return {"error": "No valid ETFs in portfolio"}

    total_w = sum(p["weight"] for p in active)

    # Individual ETF scores used to calculate the portfolio base score.
    all_scores = compute_trueetf_scores(db)
    score_map = {s["etf_id"]: s.get("trueetf_score") for s in all_scores}
    geo_map = {s["etf_id"]: s.get("geo_div") for s in all_scores}
    isin_map = {s["etf_id"]: s["isin"] for s in all_scores}


    # 1. Base score
    missing_scores = any(score_map.get(p["etf_id"]) is None for p in active)
    base = None if missing_scores else sum((p["weight"] / total_w) * score_map[p["etf_id"]] for p in active)

    # 2. Pairwise weight overlaps
    etf_uuids = [UUID(str(p["etf_id"])) for p in active]
    weights_norm = [p["weight"] / total_w for p in active]
    pairwise_overlaps = []

    for i in range(len(etf_uuids)):
        for j in range(i + 1, len(etf_uuids)):
            ov_result = AnalyticsService.calculate_overlap(db, [etf_uuids[i], etf_uuids[j]])
            pair = next(iter(ov_result.get("matrix", {}).values()), {})
            weight_ov = pair.get("weight_overlap") if pair.get("status") == "available" else None
            combined_w = (weights_norm[i] + weights_norm[j]) / 2
            pairwise_overlaps.append(
                {
                    "etf_a_id": str(etf_uuids[i]),
                    "etf_b_id": str(etf_uuids[j]),
                    "etf_a_isin": isin_map.get(str(etf_uuids[i]), active[i]["etf_id"]),
                    "etf_b_isin": isin_map.get(str(etf_uuids[j]), active[j]["etf_id"]),
                    "weight_overlap_pct": round(float(weight_ov), 1) if weight_ov is not None else None,
                    "status": pair.get("status", "unavailable"), "reason": pair.get("reason"),
                    "as_of_a": pair.get("as_of_a"), "as_of_b": pair.get("as_of_b"),
                    "combined_weight_pct": round(combined_w * 100, 1),
                }
            )

    active_ids = {p["etf_id"] for p in active}
    individual_scores = [
        {**s, "ticker": s["isin"], "weight_pct": round(sum(p["weight"] for p in active if p["etf_id"] == s["etf_id"]) / total_w * 100, 1)}
        for s in all_scores if s["etf_id"] in active_ids
    ]
    if missing_scores or any(p["weight_overlap_pct"] is None for p in pairwise_overlaps):
        return {"portfolio_score": None, "base_score": base, "overlap_penalty": None,
                "allocation_bonus": None, "avg_overlap_pct": None, "portfolio_geo_div": None,
                "status": "unavailable", "reason": "One or more ETF scores or pairwise overlaps are unavailable",
                "pairwise_overlaps": pairwise_overlaps, "individual_scores": individual_scores}

    if pairwise_overlaps:
        total_cw = sum(ov["combined_weight_pct"] for ov in pairwise_overlaps)
        avg_overlap_pct = (
            sum(ov["weight_overlap_pct"] * ov["combined_weight_pct"] for ov in pairwise_overlaps) / total_cw
            if total_cw > 0
            else 0.0
        )
    else:
        avg_overlap_pct = 0.0

    overlap_penalty = (avg_overlap_pct / 100) * 2.0  # max 2 points

    # 3. Allocation spread bonus (portfolio country geo-div vs individual avg)
    norm_portfolio = [
        {"etf_id": UUID(p["etf_id"]), "weight": p["weight"] / total_w * 100}
        for p in active
    ]
    # calculate_portfolio_exposure expects etf_id as UUID in item dict
    exposure = AnalyticsService.calculate_portfolio_exposure(db, norm_portfolio)
    country_vals = list(exposure.get("countries", {}).values())
    allocation_bonus = 0.0
    portfolio_geo_div = None

    if country_vals:
        total_c = sum(country_vals)
        if total_c > 0:
            # Same conservative treatment of unresolved classification as individual scores.
            country_vals[country_vals.index(max(country_vals))] += max(0, 100 - total_c)
            norm_c = [v / max(100, total_c) for v in country_vals]
            port_country_hhi = sum(x * x for x in norm_c) * 10_000
            portfolio_geo_div = round(1.0 - port_country_hhi / 10_000, 3)
            avg_ind_geo = sum(
                (p["weight"] / total_w) * geo_map[p["etf_id"]] for p in active
            )
            allocation_bonus = max(0.0, portfolio_geo_div - avg_ind_geo)

    final_score = max(1.0, min(10.0, base - overlap_penalty + allocation_bonus))

    return {
        "status": "available", "reason": None,
        "portfolio_score": round(final_score, 1),
        "base_score": round(base, 1),
        "overlap_penalty": round(overlap_penalty, 2),
        "allocation_bonus": round(allocation_bonus, 2),
        "avg_overlap_pct": round(avg_overlap_pct, 1),
        "portfolio_geo_div": portfolio_geo_div,
        "pairwise_overlaps": pairwise_overlaps,
        "individual_scores": individual_scores,
    }
