"""Helpers for dated ETF metadata and fund-size snapshots."""
from datetime import date
from typing import Optional
from uuid import UUID

from sqlalchemy import func
from sqlalchemy.orm import Query, Session

from app.schemas import ETF, ETFIdentity, ETFFund, ETFShareClass, FundSize, ShareClassSnapshot

ETF_METADATA_FIELDS = (
    "name", "provider", "domicile", "ter", "benchmark", "currency",
    "dividend_policy", "hedged", "replication_method", "asset_class",
    "sfdr_classification", "inception_date", "wkn", "num_constituents",
    "data_source", "listings",
)


def as_of_date(value: Optional[date] = None) -> date:
    return value or date.today()


def latest_etf_query(db: Session, valid_date: Optional[date] = None) -> Query:
    """Return one ETF metadata version per identity, valid on the requested date."""
    effective_date = as_of_date(valid_date)
    latest_dates = (
        db.query(
            ETF.identity_id.label("identity_id"),
            func.max(ETF.valid_date).label("valid_date"),
        )
        .filter(ETF.valid_date <= effective_date)
        .group_by(ETF.identity_id)
        .subquery()
    )
    return db.query(ETF).join(
        latest_dates,
        (ETF.identity_id == latest_dates.c.identity_id)
        & (ETF.valid_date == latest_dates.c.valid_date),
    )


def get_etf_version(db: Session, identity_id: UUID, valid_date: Optional[date] = None) -> Optional[ETF]:
    return latest_etf_query(db, valid_date).filter(ETF.identity_id == identity_id).first()


def resolve_identity_id(db: Session, etf_ref: str) -> Optional[UUID]:
    """Resolve a stable ETF UUID, a legacy version UUID, or an ISIN."""
    try:
        requested_id = UUID(str(etf_ref))
    except (ValueError, TypeError, AttributeError):
        identity = db.query(ETFIdentity).filter(
            func.upper(ETFIdentity.isin) == str(etf_ref).strip().upper()
        ).first()
        return identity.id if identity else None

    identity = db.query(ETFIdentity).filter(ETFIdentity.id == requested_id).first()
    if identity:
        return identity.id

    version = db.query(ETF).filter(ETF.id == requested_id).first()
    return version.identity_id if version else None


def get_etf(db: Session, etf_ref: str, valid_date: Optional[date] = None) -> Optional[ETF]:
    identity_id = resolve_identity_id(db, etf_ref)
    if identity_id is None:
        return None
    return get_etf_version(db, identity_id, valid_date)


def create_or_get_etf_version(
    db: Session,
    isin: str,
    valid_date: Optional[date] = None,
    values: Optional[dict] = None,
) -> tuple[ETF, bool]:
    """Create one dated version, copying the nearest known metadata as a base."""
    isin = isin.strip().upper()
    effective_date = as_of_date(valid_date)
    identity = db.query(ETFIdentity).filter(func.upper(ETFIdentity.isin) == isin).first()

    if identity:
        existing = db.query(ETF).filter(
            ETF.identity_id == identity.id,
            ETF.valid_date == effective_date,
        ).first()
        if existing:
            return existing, False

        base = get_etf_version(db, identity.id, effective_date)
        if base is None:
            base = db.query(ETF).filter(ETF.identity_id == identity.id).order_by(ETF.valid_date.asc()).first()
        defaults = {field: getattr(base, field) for field in ETF_METADATA_FIELDS} if base else {}
    else:
        identity = ETFIdentity(isin=isin)
        db.add(identity)
        db.flush()
        defaults = {"name": isin}

    defaults.update(values or {})
    version = ETF(
        identity_id=identity.id,
        isin=isin,
        valid_date=effective_date,
        **defaults,
    )
    db.add(version)
    db.flush()
    ensure_share_class(db, identity.id, effective_date)
    return version, True


def ensure_share_class(
    db: Session,
    identity_id: UUID,
    valid_date: Optional[date] = None,
    *,
    fund_currency: Optional[str] = None,
) -> ETFShareClass:
    """Ensure an ISIN has a fund and share-class row, defaulting to its own fund."""
    share_class = db.query(ETFShareClass).filter_by(identity_id=identity_id).first()
    metadata = get_etf_version(db, identity_id, valid_date)
    metadata_currency = (metadata.currency or "").strip().upper()[:3] if metadata else None
    share_currency = metadata_currency or None
    if share_class is None:
        fund = ETFFund(
            name=(metadata.name if metadata else str(identity_id))[:255],
            provider=metadata.provider if metadata else None,
            base_currency=(fund_currency or share_currency or "USD").strip().upper()[:3],
        )
        db.add(fund)
        db.flush()
        share_class = ETFShareClass(
            identity_id=identity_id,
            fund_id=fund.id,
            currency=share_currency,
            dividend_policy=metadata.dividend_policy if metadata else None,
            hedged=metadata.hedged if metadata else None,
        )
        db.add(share_class)
        db.flush()
    else:
        if share_currency:
            share_class.currency = share_currency
        if metadata:
            share_class.dividend_policy = metadata.dividend_policy
            share_class.hedged = metadata.hedged
        if fund_currency:
            fund = db.query(ETFFund).filter_by(id=share_class.fund_id).first()
            if fund and not fund.share_classes_complete:
                fund.base_currency = fund_currency.strip().upper()[:3]
    return share_class


def assign_share_class_to_fund(
    db: Session,
    identity_id: UUID,
    fund_id: UUID,
    *,
    currency: Optional[str] = None,
    dividend_policy: Optional[str] = None,
    hedged: Optional[bool] = None,
) -> ETFShareClass:
    share_class = ensure_share_class(db, identity_id)
    fund = db.query(ETFFund).filter_by(id=fund_id).first()
    if fund is None:
        raise ValueError(f"Fund {fund_id} does not exist")
    share_class.fund_id = fund_id
    if currency is not None:
        share_class.currency = currency.strip().upper()[:3] or None
    if dividend_policy is not None:
        share_class.dividend_policy = dividend_policy
    if hedged is not None:
        share_class.hedged = hedged
    db.flush()
    return share_class


def get_share_class_snapshot(
    db: Session, identity_id: UUID, valid_date: Optional[date] = None
) -> Optional[ShareClassSnapshot]:
    return (
        db.query(ShareClassSnapshot)
        .filter(
            ShareClassSnapshot.share_class_id == identity_id,
            ShareClassSnapshot.valid_date <= as_of_date(valid_date),
        )
        .order_by(ShareClassSnapshot.valid_date.desc())
        .first()
    )


def upsert_share_class_snapshot(
    db: Session,
    identity_id: UUID,
    valid_date: date,
    currency: str,
    shares_outstanding: Optional[int],
    nav: Optional[float],
    net_assets: Optional[float],
) -> ShareClassSnapshot:
    ensure_share_class(db, identity_id, valid_date)
    effective_date = as_of_date(valid_date)
    row = db.query(ShareClassSnapshot).filter_by(
        share_class_id=identity_id,
        valid_date=effective_date,
    ).first()
    values = {
        "currency": currency.strip().upper()[:3],
        "shares_outstanding": shares_outstanding,
        "nav": nav,
        "net_assets": net_assets,
    }
    if row is None:
        row = ShareClassSnapshot(
            share_class_id=identity_id,
            valid_date=effective_date,
            **values,
        )
        db.add(row)
    else:
        for field, value in values.items():
            setattr(row, field, value)
    return row


def get_fund_size_snapshot(
    db: Session, identity_id: UUID, valid_date: Optional[date] = None
) -> Optional[FundSize]:
    share_class = db.query(ETFShareClass).filter_by(identity_id=identity_id).first()
    if share_class is None:
        return (
            db.query(FundSize)
            .filter(FundSize.etf_id == identity_id, FundSize.valid_date <= as_of_date(valid_date))
            .order_by(FundSize.valid_date.desc())
            .first()
        )
    return (
        db.query(FundSize)
        .filter(FundSize.fund_id == share_class.fund_id, FundSize.valid_date <= as_of_date(valid_date))
        .order_by(FundSize.valid_date.desc())
        .first()
    )


def get_fund_size(db: Session, identity_id: UUID, valid_date: Optional[date] = None) -> Optional[int]:
    row = get_fund_size_snapshot(db, identity_id, valid_date)
    return row.fund_size if row else None


def upsert_fund_size(
    db: Session,
    identity_id: UUID,
    fund_size: Optional[int],
    valid_date: Optional[date] = None,
    currency: Optional[str] = None,
) -> Optional[FundSize]:
    if fund_size is None:
        return None
    effective_date = as_of_date(valid_date)
    share_class = ensure_share_class(db, identity_id, effective_date, fund_currency=currency)
    return upsert_fund_size_for_fund(
        db, share_class.fund_id, fund_size, effective_date, currency or share_class.currency
    )


def upsert_fund_size_for_fund(
    db: Session,
    fund_id: UUID,
    fund_size: Optional[int],
    valid_date: Optional[date] = None,
    currency: Optional[str] = None,
) -> Optional[FundSize]:
    if fund_size is None:
        return None
    effective_date = as_of_date(valid_date)
    normalized_currency = (currency or "").strip().upper()[:3] or None
    row = db.query(FundSize).filter(
        FundSize.fund_id == fund_id,
        FundSize.valid_date == effective_date,
    ).first()
    if row is None:
        row = FundSize(
            fund_id=fund_id,
            valid_date=effective_date,
            fund_size=fund_size,
            currency=normalized_currency,
        )
        db.add(row)
    else:
        row.fund_size = fund_size
        if normalized_currency is not None:
            row.currency = normalized_currency
    return row


def aggregate_complete_funds(db: Session, as_of: Optional[date] = None) -> list[UUID]:
    """Aggregate all current share-class assets for funds marked complete."""
    from datetime import timedelta
    from app.services.fx_service import get_rate_on_or_before

    effective_date = as_of_date(as_of)
    updated_funds = []
    funds = db.query(ETFFund).filter(ETFFund.share_classes_complete.is_(True)).all()
    for fund in funds:
        classes = db.query(ETFShareClass).filter_by(fund_id=fund.id).all()
        if not classes or not fund.base_currency:
            continue
        snapshots = []
        valid = True
        for share_class in classes:
            snapshot = get_share_class_snapshot(db, share_class.identity_id, effective_date)
            if snapshot is None or (effective_date - snapshot.valid_date) > timedelta(days=7):
                valid = False
                break
            assets = snapshot.net_assets
            if assets is None and snapshot.shares_outstanding and snapshot.nav:
                assets = snapshot.shares_outstanding * float(snapshot.nav)
            if assets is None or assets <= 0:
                valid = False
                break
            rate = get_rate_on_or_before(db, snapshot.currency, fund.base_currency, snapshot.valid_date)
            if rate is None:
                valid = False
                break
            snapshots.append((snapshot.valid_date, float(assets) * rate))
        if not valid or not snapshots:
            continue
        aggregate_date = max(snapshot_date for snapshot_date, _ in snapshots)
        total_assets = round(sum(value for _, value in snapshots))
        upsert_fund_size_for_fund(db, fund.id, total_assets, aggregate_date, fund.base_currency)
        updated_funds.append(fund.id)
    return updated_funds
