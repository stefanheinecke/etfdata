from datetime import date as date_type, timedelta
from typing import Optional, List
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session
from sqlalchemy import and_, func

from app.db.database import get_db
from app.core.auth import verify_api_key
from app.schemas import APIKey, ETFIdentity, ETFShareClass, FundSizeSnapshot, Holding, ShareClassSnapshot
from app.models import ETFCreate, ETFResponse
from app.api.utils import resolve_etf
from app.services.fx_service import get_latest_rates_map, get_latest_rate

router = APIRouter(prefix="/etfs", tags=["etfs"])

@router.get("/count")
async def get_etf_count(
    valid_date: Optional[date_type] = None,
    db: Session = Depends(get_db),
    api_key: APIKey = Depends(verify_api_key)
):
    """Number of tracked ETFs as of a date (today by default)."""
    from app.services.etf_history import list_etf_versions
    return {"total": len(list_etf_versions(db, valid_date))}


@router.get("", response_model=List[ETFResponse])
async def list_etfs(
    skip: int = 0,
    limit: int = 50,
    provider: Optional[str] = None,
    valid_date: Optional[date_type] = None,
    db: Session = Depends(get_db),
    api_key: APIKey = Depends(verify_api_key)
):
    from app.services.etf_history import (
        as_of_date,
        list_etf_versions,
    )
    etfs = list_etf_versions(db, valid_date, provider=provider, limit=limit, offset=skip)
    effective_date = as_of_date(valid_date)

    holdings_counts = {}
    if etfs:
        latest = (
            db.query(Holding.etf_id, func.max(Holding.date).label("date"))
            .filter(Holding.etf_id.in_([e.identity_id for e in etfs]))
            .group_by(Holding.etf_id).subquery()
        )
        holdings_counts = dict(
            db.query(Holding.etf_id, func.count(Holding.id))
            .join(latest, (Holding.etf_id == latest.c.etf_id) & (Holding.date == latest.c.date))
            .group_by(Holding.etf_id).all()
        )

    fund_sizes = {}
    class_snapshots = {}
    if etfs:
        fund_ids = {e.fund_id for e in etfs if e.fund_id is not None}
        class_ids = {e.identity_id for e in etfs}

        if fund_ids:
            latest_fund_dates = (
                db.query(
                    FundSizeSnapshot.fund_id.label("fund_id"),
                    func.max(FundSizeSnapshot.valid_date).label("valid_date"),
                )
                .filter(
                    FundSizeSnapshot.fund_id.in_(fund_ids),
                    FundSizeSnapshot.valid_date <= effective_date,
                )
                .group_by(FundSizeSnapshot.fund_id)
                .subquery()
            )
            fund_sizes = {
                snapshot.fund_id: snapshot
                for snapshot in db.query(FundSizeSnapshot)
                .join(
                    latest_fund_dates,
                    and_(
                        FundSizeSnapshot.fund_id == latest_fund_dates.c.fund_id,
                        FundSizeSnapshot.valid_date == latest_fund_dates.c.valid_date,
                    ),
                )
                .all()
            }

        latest_class_dates = (
            db.query(
                ShareClassSnapshot.share_class_id.label("share_class_id"),
                func.max(ShareClassSnapshot.valid_date).label("valid_date"),
            )
            .filter(
                ShareClassSnapshot.share_class_id.in_(class_ids),
                ShareClassSnapshot.valid_date <= effective_date,
            )
            .group_by(ShareClassSnapshot.share_class_id)
            .subquery()
        )
        class_snapshots = {
            snapshot.share_class_id: snapshot
            for snapshot in db.query(ShareClassSnapshot)
            .join(
                latest_class_dates,
                and_(
                    ShareClassSnapshot.share_class_id == latest_class_dates.c.share_class_id,
                    ShareClassSnapshot.valid_date == latest_class_dates.c.valid_date,
                ),
            )
            .all()
        }

    rates = get_latest_rates_map(db, {
        (e.currency or "").strip().upper()[:3]
        for e in etfs
        if e.currency
    } | {
        (snapshot.currency or "").strip().upper()[:3]
        for snapshot in fund_sizes.values()
        if snapshot and snapshot.currency
    })
    results = []
    for e in etfs:
        resp = ETFResponse.model_validate(e)
        snapshot = fund_sizes.get(e.fund_id)
        resp.fund_size = snapshot.fund_size if snapshot else None
        resp.fund_size_currency = (snapshot.currency or e.fund_currency or e.currency) if snapshot else None
        class_snapshot = class_snapshots.get(e.identity_id)
        resp.shares_outstanding = class_snapshot.shares_outstanding if class_snapshot else None
        resp.nav = float(class_snapshot.nav) if class_snapshot and class_snapshot.nav is not None else None
        resp.holdings_count = holdings_counts.get(e.identity_id, 0)
        rate = rates.get((resp.fund_size_currency or "").strip().upper()[:3])
        resp.fund_size_usd = round(resp.fund_size * rate) if (resp.fund_size and rate) else None
        results.append(resp)
    return results

@router.get("/risk-metrics")
async def get_etf_risk_metrics(
    isins: Optional[str] = None,
    rf_rate: float = 0.04,
    valid_date: Optional[date_type] = None,
    db: Session = Depends(get_db),
    api_key: APIKey = Depends(verify_api_key)
):
    """Return risk metrics for one or more ETFs. isins = comma-separated ISINs or UUIDs."""
    from app.services.analytics_service import AnalyticsService
    from uuid import UUID
    etf_ids = None
    if isins:
        isin_list = [t.strip() for t in isins.split(",") if t.strip()]
        resolved = [resolve_etf(db, t, valid_date) for t in isin_list]
        etf_ids = [etf.identity_id for etf in resolved]
    return AnalyticsService.calculate_risk_metrics(db, rf_rate, etf_ids=etf_ids, valid_date=valid_date)

@router.get("/{etf_id}", response_model=ETFResponse)
async def get_etf(
    etf_id: str,
    valid_date: Optional[date_type] = None,
    db: Session = Depends(get_db),
    api_key: APIKey = Depends(verify_api_key)
):
    from app.services.etf_history import get_fund_size_snapshot, get_share_class_snapshot
    etf = resolve_etf(db, etf_id, valid_date)
    resp = ETFResponse.model_validate(etf)
    snapshot = get_fund_size_snapshot(db, etf.identity_id, valid_date)
    resp.fund_size = snapshot.fund_size if snapshot else None
    resp.fund_size_currency = (snapshot.currency or etf.fund_currency or etf.currency) if snapshot else None
    class_snapshot = get_share_class_snapshot(db, etf.identity_id, valid_date)
    resp.shares_outstanding = class_snapshot.shares_outstanding if class_snapshot else None
    resp.nav = float(class_snapshot.nav) if class_snapshot and class_snapshot.nav is not None else None
    rate = get_latest_rate(db, resp.fund_size_currency)
    resp.fund_size_usd = round(resp.fund_size * rate) if (resp.fund_size and rate) else None
    return resp


@router.get("/{etf_id}/share-classes")
async def get_etf_share_classes(
    etf_id: str,
    valid_date: Optional[date_type] = None,
    db: Session = Depends(get_db),
    api_key: APIKey = Depends(verify_api_key),
):
    from app.schemas import ETFFund, ETFIdentity, ETFShareClass
    from app.services.etf_history import (
        get_fund_version,
        get_identifier,
        get_share_class_snapshot,
        get_share_class_version,
    )

    etf = resolve_etf(db, etf_id, valid_date)
    current_class = db.query(ETFShareClass).filter_by(identity_id=etf.identity_id).first()
    if current_class is None:
        return {"fund_id": None, "share_classes_complete": False, "share_classes": []}
    fund = db.query(ETFFund).filter_by(id=current_class.fund_id).first()
    fund_version = get_fund_version(db, current_class.fund_id, valid_date)
    classes = db.query(ETFShareClass).filter_by(fund_id=current_class.fund_id).all()
    identity_ids = [item.identity_id for item in classes]
    identities = {
        item.id: item for item in db.query(ETFIdentity).filter(ETFIdentity.id.in_(identity_ids)).all()
    }
    result = []
    for item in classes:
        identity = identities[item.identity_id]
        identifier = get_identifier(db, item.identity_id, valid_date)
        metadata = get_share_class_version(db, item.identity_id, valid_date)
        snapshot = get_share_class_snapshot(db, item.identity_id, valid_date)
        result.append({
            "isin": identifier.identifier_value if identifier else str(identity.id),
            "name": metadata.name if metadata else None,
            "currency": metadata.currency if metadata else None,
            "dividend_policy": metadata.dividend_policy if metadata else None,
            "hedged": metadata.hedged if metadata else None,
            "shares_outstanding": snapshot.shares_outstanding if snapshot else None,
            "nav": float(snapshot.nav) if snapshot and snapshot.nav is not None else None,
            "net_assets": float(snapshot.net_assets) if snapshot and snapshot.net_assets is not None else None,
            "snapshot_date": snapshot.valid_date.isoformat() if snapshot else None,
        })
    return {
        "fund_id": str(fund.id) if fund else None,
        "fund_name": fund_version.name if fund_version else None,
        "fund_currency": fund_version.base_currency if fund_version else None,
        "share_classes_complete": fund.share_classes_complete if fund else False,
        "share_classes": result,
    }

@router.get("/{etf_id}/holdings")
async def get_holdings(
    etf_id: str,
    date: Optional[date_type] = None,
    db: Session = Depends(get_db),
    api_key: APIKey = Depends(verify_api_key)
):
    from app.schemas import Holding

    etf = resolve_etf(db, etf_id, date)

    query = db.query(Holding).filter(Holding.etf_id == etf.identity_id)

    if date:
        query = query.filter(Holding.date == date)
    else:
        latest_date = db.query(func.max(Holding.date)).filter(
            Holding.etf_id == etf.identity_id
        ).scalar()
        if latest_date:
            query = query.filter(Holding.date == latest_date)

    holdings = query.all()
    return [h for h in holdings]

@router.get("/{etf_id}/allocations")
async def get_allocations(
    etf_id: str,
    type: Optional[str] = None,
    date: Optional[date_type] = None,
    db: Session = Depends(get_db),
    api_key: APIKey = Depends(verify_api_key)
):
    from app.schemas import Allocation
    from app.services.analytics_service import _allocation_snapshot

    etf = resolve_etf(db, etf_id, date)

    query = db.query(Allocation).filter(Allocation.etf_id == etf.identity_id)

    if type:
        query = query.filter(Allocation.type == type)

    if date:
        query = query.filter(Allocation.date == date)
    else:
        latest_date = db.query(func.max(Allocation.date)).filter(
            Allocation.etf_id == etf.identity_id
        ).scalar()
        if latest_date:
            query = query.filter(Allocation.date == latest_date)

    allocations = query.all()
    if allocations:
        return allocations

    # No explicit Allocation rows for this ETF (e.g. its holdings were imported
    # via the iShares CSV path, which only writes Holding rows — see
    # holdings_db_import.py). Derive the same country/sector/currency
    # breakdown from holdings, reusing the fallback analytics/scoring already
    # rely on via _allocation_snapshot, instead of showing an empty tab.
    derived = []
    for alloc_type in ([type] if type else ["country", "sector", "currency"]):
        snapshot = _allocation_snapshot(db, etf.identity_id, alloc_type, date)
        if snapshot["status"] != "available":
            continue
        for bucket, weight in snapshot["weights"].items():
            derived.append({"type": alloc_type, "bucket": bucket, "weight": round(weight, 4),
                            "date": snapshot["as_of"], "etf_id": str(etf.identity_id)})
    return derived

@router.get("/{etf_id}/performance")
async def get_etf_performance(
    etf_id: str,
    from_date: Optional[date_type] = None,
    to_date: Optional[date_type] = None,
    db: Session = Depends(get_db),
    api_key: APIKey = Depends(verify_api_key)
):
    from app.schemas import Performance
    etf = resolve_etf(db, etf_id, to_date)

    has_any = db.query(Performance.id).filter(Performance.etf_id == etf.identity_id).first() is not None
    if not has_any and (etf.provider or "").strip().lower() == "ishares":
        # First-ever view of this ETF's Performance tab: fetch its full NAV
        # history from the issuer's own product page once, then every later
        # request is served straight from the DB. Best-effort — a scrape
        # failure must not break the page, just leave Performance empty.
        try:
            from app.services.price_fetcher_ishares import fetch_prices_ishares
            fetch_prices_ishares(etf.identity_id, etf.isin, db)
        except Exception:
            pass

    query = db.query(Performance).filter(Performance.etf_id == etf.identity_id)
    if from_date:
        query = query.filter(Performance.date >= from_date)
    if to_date:
        query = query.filter(Performance.date <= to_date)
    rows = query.order_by(Performance.date.desc()).all()
    return [{"date": str(r.date), "close_price": r.close_price, "nav": r.nav, "currency": r.currency, "dividend": r.dividend} for r in rows]


@router.get("/{etf_id}/flows")
async def get_etf_flows(
    etf_id: str,
    months: int = Query(36, ge=1, le=120),
    share_class_only: bool = False,
    db: Session = Depends(get_db),
    api_key: APIKey = Depends(verify_api_key),
):
    from app.schemas import ETFFund, ETFShareClass, FundSizeSnapshot, Performance, ShareClassSnapshot
    from app.services.performance_calculator import calculate_monthly_flows, calculate_monthly_fund_flows
    from app.services.fx_service import get_rate_on_or_before
    from app.services.etf_history import get_fund_version, get_share_class_version

    etf = resolve_etf(db, etf_id)
    if share_class_only:
        from app.schemas import ETFFund, ETFShareClass, FundSizeSnapshot, Performance, ShareClassSnapshot
        from app.services.performance_calculator import calculate_monthly_flows
        from app.services.etf_history import get_fund_version

        share_class = db.query(ETFShareClass).filter_by(identity_id=etf.identity_id).first()
        fund = db.query(ETFFund).filter_by(id=share_class.fund_id).first() if share_class else None
        fund_version = get_fund_version(db, fund.id) if fund else None

        latest_price_date = db.query(func.max(Performance.date)).filter(
            Performance.etf_id == etf.identity_id
        ).scalar()
        if (etf.provider or "").strip().lower() == "ishares" and (
            latest_price_date is None or latest_price_date < date_type.today() - timedelta(days=7)
        ):
            try:
                from app.services.price_fetcher_ishares import fetch_prices_ishares
                fetch_prices_ishares(etf.identity_id, etf.isin, db)
            except Exception:
                pass

        snapshots = db.query(
            ShareClassSnapshot.valid_date,
            ShareClassSnapshot.shares_outstanding,
            ShareClassSnapshot.nav,
            ShareClassSnapshot.net_assets,
        ).filter_by(share_class_id=etf.identity_id).order_by(ShareClassSnapshot.valid_date).all()
        class_assets = []
        snapshot_prices = []
        for row in snapshots:
            nav = float(row.nav) if row.nav is not None else None
            assets = row.net_assets
            if assets is None and row.shares_outstanding is not None and nav is not None:
                assets = row.shares_outstanding * nav
            if assets is not None:
                class_assets.append({"date": row.valid_date, "fund_size": float(assets)})
            if nav is not None:
                snapshot_prices.append({"date": row.valid_date, "nav": nav})

        performance = db.query(Performance.date, Performance.close_price, Performance.nav).filter(
            Performance.etf_id == etf.identity_id
        ).order_by(Performance.date).all()
        prices = [
            {"date": row.date, "close_price": row.close_price, "nav": row.nav}
            for row in performance
        ]
        performance_dates = {row.date for row in performance}
        prices.extend(row for row in snapshot_prices if row["date"] not in performance_dates)
        points = calculate_monthly_flows(class_assets, prices, months=months)
        scope = "share_class"
        message = None

        if not points and fund:
            fund_sizes = db.query(
                FundSizeSnapshot.valid_date,
                FundSizeSnapshot.fund_size,
                FundSizeSnapshot.currency,
            ).filter(
                FundSizeSnapshot.fund_id == fund.id
            ).order_by(FundSizeSnapshot.valid_date).all()
            target_currency = (fund_version.base_currency if fund_version else etf.currency) or ""
            normalized_fund_sizes = []
            for row in fund_sizes:
                source_currency = (row.currency or target_currency).strip().upper()
                if source_currency and target_currency and source_currency != target_currency:
                    rate = get_rate_on_or_before(db, source_currency, target_currency, row.valid_date)
                    if rate is None:
                        continue
                    amount = row.fund_size * rate if row.fund_size is not None else None
                else:
                    amount = row.fund_size
                normalized_fund_sizes.append({"date": row.valid_date, "fund_size": amount})

            points = calculate_monthly_flows(normalized_fund_sizes, prices, months=months)
            if points:
                scope = "fund_proxy"
                message = (
                    "Fund-level AUM is shown because historical assets for this share class are unavailable; "
                    "the selected class's NAV/price history is used as a return proxy."
                )

        if not points and message is None:
            message = (
                f"Insufficient history for {etf.isin}: found {len(class_assets)} share-class asset snapshots "
                f"and {len(prices)} NAV/price observations. At least two dated asset values and matching "
                "price observations are needed."
            )
        return {
            "etf_id": str(etf.identity_id),
            "fund_id": str(fund.id) if fund else None,
            "currency": (fund_version.base_currency if scope == "fund_proxy" and fund_version else etf.currency),
            "scope": scope,
            "message": message,
            "points": points,
        }

    share_class = db.query(ETFShareClass).filter_by(identity_id=etf.identity_id).first()
    fund = db.query(ETFFund).filter_by(id=share_class.fund_id).first() if share_class else None
    fund_version = get_fund_version(db, fund.id) if fund else None
    share_classes = db.query(ETFShareClass).filter_by(fund_id=fund.id).all() if fund else []
    latest_price_date = db.query(func.max(Performance.date)).filter(
        Performance.etf_id == etf.identity_id
    ).scalar()
    if not (fund and fund.share_classes_complete) and (etf.provider or "").strip().lower() == "ishares" and (
        latest_price_date is None or latest_price_date < date_type.today() - timedelta(days=7)
    ):
        try:
            from app.services.price_fetcher_ishares import fetch_prices_ishares
            fetch_prices_ishares(etf.identity_id, etf.isin, db)
        except Exception:
            pass

    if fund and fund.share_classes_complete:
        fund_sizes = db.query(FundSizeSnapshot.valid_date, FundSizeSnapshot.fund_size).filter(
            FundSizeSnapshot.fund_id == fund.id
        ).order_by(FundSizeSnapshot.valid_date).all()
        class_series = []
        for item in share_classes:
            snapshots = db.query(
                ShareClassSnapshot.valid_date,
                ShareClassSnapshot.currency,
                ShareClassSnapshot.shares_outstanding,
                ShareClassSnapshot.nav,
                ShareClassSnapshot.net_assets,
            ).filter_by(share_class_id=item.identity_id).order_by(ShareClassSnapshot.valid_date).all()
            class_version = get_share_class_version(db, item.identity_id)
            class_series.append({
                "currency": class_version.currency if class_version else None,
                "snapshots": [{
                    "date": row.valid_date,
                    "currency": row.currency,
                    "shares_outstanding": row.shares_outstanding,
                    "nav": float(row.nav) if row.nav is not None else None,
                    "net_assets": float(row.net_assets) if row.net_assets is not None else None,
                } for row in snapshots],
            })
        points = calculate_monthly_fund_flows(
            [{"date": row.valid_date, "fund_size": row.fund_size} for row in fund_sizes],
            class_series,
            lambda currency, day: get_rate_on_or_before(
                db, currency, fund_version.base_currency if fund_version else None, day
            ),
            months=months,
        )
    elif fund is None or len(share_classes) <= 1:
        sizes_query = db.query(FundSizeSnapshot.valid_date, FundSizeSnapshot.fund_size, FundSizeSnapshot.currency)
        if fund:
            sizes_query = sizes_query.filter(FundSizeSnapshot.fund_id == fund.id)
        else:
            sizes_query = sizes_query.filter(FundSizeSnapshot.fund_id == share_class.fund_id)
        sizes = sizes_query.order_by(FundSizeSnapshot.valid_date).all()
        prices = db.query(Performance.date, Performance.close_price, Performance.nav).filter(
            Performance.etf_id == etf.identity_id
        ).order_by(Performance.date).all()
        target_currency = (fund_version.base_currency if fund_version else etf.currency) or ""
        normalized_sizes = []
        for row in sizes:
            source_currency = (row.currency or target_currency).strip().upper()
            if source_currency and target_currency and source_currency != target_currency:
                rate = get_rate_on_or_before(db, source_currency, target_currency, row.valid_date)
                if rate is None:
                    continue
                normalized_size = row.fund_size * rate if row.fund_size is not None else None
            else:
                normalized_size = row.fund_size
            normalized_sizes.append({"date": row.valid_date, "fund_size": normalized_size})
        points = calculate_monthly_flows(
            normalized_sizes,
            [{"date": row.date, "close_price": row.close_price, "nav": row.nav} for row in prices],
            months=months,
        )
    else:
        points = []
    return {
        "etf_id": str(etf.identity_id),
        "fund_id": str(fund.id) if fund else None,
        "currency": fund_version.base_currency if fund_version else etf.currency,
        "share_classes_complete": fund.share_classes_complete if fund else False,
        "share_class_count": len(share_classes),
        "points": points,
    }


@router.get("/{etf_id}/explain")
async def get_etf_explanation(
    etf_id: str,
    db: Session = Depends(get_db),
    api_key: APIKey = Depends(verify_api_key)
):
    """
    AI-generated plain-English explanation of this ETF, grounded strictly in
    its own holdings/allocation/score data already in the database (no
    external knowledge about the fund or issuer is used). Cached per ETF and
    never regenerated once created. Generating it for the first time (cache
    miss) triggers a paid LLM call, so it requires a personal API key — the
    public demo key can only read explanations that are already cached.
    """
    from app.services.etf_explainer import generate_etf_explanation, _load_cached
    is_demo = getattr(api_key, "name", None) == "__demo__"
    etf = resolve_etf(db, etf_id)
    if is_demo:
        cached = _load_cached(db, etf.identity_id)
        if cached is None:
            raise HTTPException(status_code=403, detail="No cached explanation yet for this ETF — generating a new one requires a personal API key")
        return {"text": cached.text, "model": cached.model, "generated_at": cached.generated_at.isoformat(), "cached": True}
    try:
        return generate_etf_explanation(db, etf)
    except RuntimeError as e:
        raise HTTPException(status_code=503, detail=str(e))
