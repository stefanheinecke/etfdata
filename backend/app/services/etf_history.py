"""Helpers for dated ETF metadata and fund-size snapshots."""
from datetime import date
from typing import Optional
from uuid import UUID

from sqlalchemy import func
from sqlalchemy.orm import Query, Session

from app.schemas import ETF, ETFIdentity, FundSize

ETF_METADATA_FIELDS = (
    "name", "provider", "domicile", "ter", "benchmark", "currency",
    "dividend_policy", "replication_method", "asset_class",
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
    return version, True


def get_fund_size_snapshot(
    db: Session, identity_id: UUID, valid_date: Optional[date] = None
) -> Optional[FundSize]:
    return (
        db.query(FundSize)
        .filter(FundSize.etf_id == identity_id, FundSize.valid_date <= as_of_date(valid_date))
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
    normalized_currency = (currency or "").strip().upper()[:3] or None
    if normalized_currency is None:
        metadata = get_etf_version(db, identity_id, effective_date)
        if metadata and metadata.currency:
            normalized_currency = metadata.currency.strip().upper()[:3] or None
    row = db.query(FundSize).filter(
        FundSize.etf_id == identity_id,
        FundSize.valid_date == effective_date,
    ).first()
    if row is None:
        row = FundSize(
            etf_id=identity_id,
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
