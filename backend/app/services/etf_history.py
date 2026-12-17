"""Temporal accessors for fund, share-class, identifier, and snapshot data."""
from dataclasses import dataclass
from datetime import date, datetime
from typing import Optional
from uuid import UUID

from sqlalchemy import and_, func, or_
from sqlalchemy.orm import Session

from app.schemas import (
    ETFFundVersion,
    ETFIdentity,
    ETFIdentifier,
    ETFFund,
    ETFShareClass,
    ETFShareClassVersion,
    FundSizeSnapshot,
    ShareClassSnapshot,
)

FUND_VERSION_FIELDS = (
    "name", "provider", "base_currency", "domicile", "benchmark",
    "replication_method", "asset_class", "sfdr_classification",
    "inception_date", "num_constituents",
)
SHARE_CLASS_VERSION_FIELDS = (
    "name", "currency", "dividend_policy", "hedged", "ter", "wkn",
    "data_source", "listings",
)


@dataclass
class ETFMetadataRecord:
    id: UUID
    identity_id: UUID
    fund_id: Optional[UUID]
    valid_date: date
    isin: str
    name: str
    provider: Optional[str] = None
    domicile: Optional[str] = None
    ter: object = None
    benchmark: Optional[str] = None
    currency: Optional[str] = None
    dividend_policy: Optional[str] = None
    hedged: Optional[bool] = None
    replication_method: Optional[str] = None
    asset_class: Optional[str] = None
    sfdr_classification: Optional[str] = None
    inception_date: Optional[date] = None
    wkn: Optional[str] = None
    num_constituents: Optional[int] = None
    data_source: Optional[str] = None
    listings: Optional[dict] = None
    fund_name: Optional[str] = None
    fund_currency: Optional[str] = None
    share_classes_complete: Optional[bool] = None
    fund_size: Optional[int] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


def as_of_date(value: Optional[date] = None) -> date:
    return value or date.today()


def _active_on(model, effective_date: date):
    return and_(
        model.valid_from <= effective_date,
        or_(model.valid_to.is_(None), model.valid_to > effective_date),
    )


def get_identifier(
    db: Session, identity_id: UUID, valid_date: Optional[date] = None,
    identifier_type: str = "ISIN",
) -> Optional[ETFIdentifier]:
    effective_date = as_of_date(valid_date)
    return (
        db.query(ETFIdentifier)
        .filter(
            ETFIdentifier.identity_id == identity_id,
            ETFIdentifier.identifier_type == identifier_type.upper(),
            _active_on(ETFIdentifier, effective_date),
        )
        .order_by(ETFIdentifier.valid_from.desc())
        .first()
    )


def get_fund_version(
    db: Session, fund_id: UUID, valid_date: Optional[date] = None
) -> Optional[ETFFundVersion]:
    effective_date = as_of_date(valid_date)
    return (
        db.query(ETFFundVersion)
        .filter(ETFFundVersion.fund_id == fund_id, _active_on(ETFFundVersion, effective_date))
        .order_by(ETFFundVersion.valid_from.desc())
        .first()
    )


def get_share_class_version(
    db: Session, identity_id: UUID, valid_date: Optional[date] = None
) -> Optional[ETFShareClassVersion]:
    effective_date = as_of_date(valid_date)
    return (
        db.query(ETFShareClassVersion)
        .filter(
            ETFShareClassVersion.share_class_id == identity_id,
            _active_on(ETFShareClassVersion, effective_date),
        )
        .order_by(ETFShareClassVersion.valid_from.desc())
        .first()
    )


def _record_from_rows(identity, identifier, share_class, class_version, fund_version, fund):
    isin = identifier.identifier_value if identifier else str(identity.id)
    class_name = class_version.name if class_version else None
    fund_name = fund_version.name if fund_version else None
    valid_dates = [
        row.valid_from for row in (class_version, fund_version) if row is not None
    ]
    created_dates = [
        row.created_at for row in (class_version, fund_version) if row and row.created_at
    ]
    return ETFMetadataRecord(
        id=identity.id,
        identity_id=identity.id,
        fund_id=fund.id if fund else None,
        valid_date=max(valid_dates) if valid_dates else date.today(),
        isin=isin,
        name=class_name or fund_name or isin,
        provider=fund_version.provider if fund_version else None,
        domicile=fund_version.domicile if fund_version else None,
        ter=class_version.ter if class_version else None,
        benchmark=fund_version.benchmark if fund_version else None,
        currency=class_version.currency if class_version else None,
        dividend_policy=class_version.dividend_policy if class_version else None,
        hedged=class_version.hedged if class_version else None,
        replication_method=fund_version.replication_method if fund_version else None,
        asset_class=fund_version.asset_class if fund_version else None,
        sfdr_classification=fund_version.sfdr_classification if fund_version else None,
        inception_date=fund_version.inception_date if fund_version else None,
        wkn=class_version.wkn if class_version else None,
        num_constituents=fund_version.num_constituents if fund_version else None,
        data_source=class_version.data_source if class_version else None,
        listings=class_version.listings if class_version else None,
        fund_name=fund_version.name if fund_version else None,
        fund_currency=fund_version.base_currency if fund_version else None,
        share_classes_complete=fund.share_classes_complete if fund else False,
        created_at=min(created_dates) if created_dates else identity.created_at,
        updated_at=max(created_dates) if created_dates else identity.created_at,
    )


def get_etf_version(
    db: Session, identity_id: UUID, valid_date: Optional[date] = None
) -> Optional[ETFMetadataRecord]:
    identity = db.query(ETFIdentity).filter_by(id=identity_id).first()
    share_class = db.query(ETFShareClass).filter_by(identity_id=identity_id).first()
    if identity is None or share_class is None:
        return None
    identifier = get_identifier(db, identity_id, valid_date)
    class_version = get_share_class_version(db, identity_id, valid_date)
    fund_version = get_fund_version(db, share_class.fund_id, valid_date)
    fund = db.query(ETFFund).filter_by(id=share_class.fund_id).first()
    if class_version is None and fund_version is None:
        return None
    return _record_from_rows(identity, identifier, share_class, class_version, fund_version, fund)


def list_etf_versions(
    db: Session,
    valid_date: Optional[date] = None,
    *,
    provider: Optional[str] = None,
    provider_contains: Optional[str] = None,
    isins: Optional[list[str]] = None,
    identity_ids: Optional[list[UUID]] = None,
    exclude_identity_ids: Optional[list[UUID]] = None,
    limit: Optional[int] = None,
    offset: int = 0,
) -> list[ETFMetadataRecord]:
    effective_date = as_of_date(valid_date)
    query = (
        db.query(ETFIdentity, ETFIdentifier, ETFShareClass, ETFShareClassVersion, ETFFundVersion, ETFFund)
        .join(ETFIdentifier, ETFIdentifier.identity_id == ETFIdentity.id)
        .join(ETFShareClass, ETFShareClass.identity_id == ETFIdentity.id)
        .join(ETFFund, ETFFund.id == ETFShareClass.fund_id)
        .outerjoin(
            ETFShareClassVersion,
            and_(ETFShareClassVersion.share_class_id == ETFIdentity.id,
                 _active_on(ETFShareClassVersion, effective_date)),
        )
        .outerjoin(
            ETFFundVersion,
            and_(ETFFundVersion.fund_id == ETFShareClass.fund_id,
                 _active_on(ETFFundVersion, effective_date)),
        )
        .filter(
            ETFIdentifier.identifier_type == "ISIN",
            _active_on(ETFIdentifier, effective_date),
        )
    )
    if provider:
        query = query.filter(ETFFundVersion.provider == provider)
    if provider_contains:
        query = query.filter(ETFFundVersion.provider.ilike(f"%{provider_contains}%"))
    if isins is not None:
        query = query.filter(ETFIdentifier.identifier_value.in_([value.upper() for value in isins]))
    if identity_ids is not None:
        query = query.filter(ETFIdentity.id.in_(identity_ids))
    if exclude_identity_ids:
        query = query.filter(~ETFIdentity.id.in_(exclude_identity_ids))
    query = query.order_by(ETFIdentifier.identifier_value)
    if offset:
        query = query.offset(offset)
    if limit is not None:
        query = query.limit(limit)
    return [
        _record_from_rows(identity, identifier, share_class, class_version, fund_version, fund)
        for identity, identifier, share_class, class_version, fund_version, fund in query.all()
    ]


def resolve_identity_id(
    db: Session, etf_ref: str, valid_date: Optional[date] = None
) -> Optional[UUID]:
    """Resolve a stable share-class identity UUID or an ISIN valid on the date."""
    try:
        requested_id = UUID(str(etf_ref))
    except (ValueError, TypeError, AttributeError):
        identifier = (
            db.query(ETFIdentifier)
            .filter(
                ETFIdentifier.identifier_type == "ISIN",
                func.upper(ETFIdentifier.identifier_value) == str(etf_ref).strip().upper(),
                _active_on(ETFIdentifier, as_of_date(valid_date)),
            )
            .first()
        )
        if identifier:
            return identifier.identity_id
        return None

    identity = db.query(ETFIdentity).filter(ETFIdentity.id == requested_id).first()
    if identity:
        return identity.id

    return None


def get_etf(db: Session, etf_ref: str, valid_date: Optional[date] = None) -> Optional[ETFMetadataRecord]:
    identity_id = resolve_identity_id(db, etf_ref, valid_date)
    if identity_id is None:
        return None
    return get_etf_version(db, identity_id, valid_date)


def create_or_get_etf_version(
    db: Session,
    isin: str,
    valid_date: Optional[date] = None,
    values: Optional[dict] = None,
) -> tuple[ETFMetadataRecord, bool]:
    """Create or update normalized fund/class versions for one ISIN and date."""
    isin = isin.strip().upper()
    effective_date = as_of_date(valid_date)
    identifier = (
        db.query(ETFIdentifier)
        .filter(
            ETFIdentifier.identifier_type == "ISIN",
            func.upper(ETFIdentifier.identifier_value) == isin,
            _active_on(ETFIdentifier, effective_date),
        )
        .first()
    )
    identity = None
    if identifier is not None:
        identity = db.query(ETFIdentity).filter_by(id=identifier.identity_id).first()
    created = identity is None
    if identity is None:
        identity = ETFIdentity()
        db.add(identity)
        db.flush()
        db.add(ETFIdentifier(
            identity_id=identity.id,
            identifier_type="ISIN",
            identifier_value=isin,
            valid_from=effective_date,
        ))
        db.flush()
    elif identifier is None:
        db.add(ETFIdentifier(
            identity_id=identity.id,
            identifier_type="ISIN",
            identifier_value=isin,
            valid_from=effective_date,
        ))
        db.flush()

    share_class = ensure_share_class(db, identity.id, effective_date)
    current = get_etf_version(db, identity.id, effective_date)
    current_fund = get_fund_version(db, share_class.fund_id, effective_date)
    current_class = get_share_class_version(db, identity.id, effective_date)
    incoming = dict(values or {})
    if "isin" in incoming and incoming["isin"]:
        update_identifier(db, identity.id, incoming.pop("isin"), effective_date)
    defaults = {
        "name": current.name if current else isin,
        "provider": current.provider if current else None,
        "domicile": current.domicile if current else None,
        "ter": current.ter if current else None,
        "benchmark": current.benchmark if current else None,
        "currency": current.currency if current else None,
        "dividend_policy": current.dividend_policy if current else None,
        "hedged": current.hedged if current else None,
        "replication_method": current.replication_method if current else None,
        "asset_class": current.asset_class if current else None,
        "sfdr_classification": current.sfdr_classification if current else None,
        "inception_date": current.inception_date if current else None,
        "wkn": current.wkn if current else None,
        "num_constituents": current.num_constituents if current else None,
        "data_source": current.data_source if current else None,
        "listings": current.listings if current else None,
    }
    defaults.update(incoming)
    has_explicit_name = "name" in incoming
    name = defaults.pop("name")
    fund_values = {field: getattr(current_fund, field, None) for field in FUND_VERSION_FIELDS}
    class_values = {field: getattr(current_class, field, None) for field in SHARE_CLASS_VERSION_FIELDS}
    fund_values["name"] = defaults.get(
        "fund_name", name if has_explicit_name or current_fund is None else current_fund.name
    )
    class_values["name"] = defaults.get(
        "share_class_name", name if has_explicit_name or current_class is None else current_class.name
    )
    for field in FUND_VERSION_FIELDS:
        if field in defaults:
            fund_values[field] = defaults[field]
    for field in SHARE_CLASS_VERSION_FIELDS:
        if field in defaults:
            class_values[field] = defaults[field]
    if "fund_currency" in defaults:
        fund_values["base_currency"] = defaults["fund_currency"]
    elif "base_currency" in defaults:
        fund_values["base_currency"] = defaults["base_currency"]
    elif fund_values.get("base_currency") is None and not current_fund:
        fund_values["base_currency"] = defaults.get("currency")
    _upsert_temporal_version(
        db, ETFFundVersion, "fund_id", share_class.fund_id, effective_date, fund_values
    )
    _upsert_temporal_version(
        db, ETFShareClassVersion, "share_class_id", identity.id, effective_date, class_values
    )
    db.flush()
    return get_etf_version(db, identity.id, effective_date), created


def update_identifier(db: Session, identity_id: UUID, new_isin: str, valid_from: date) -> ETFIdentifier:
    new_isin = new_isin.strip().upper()
    current = get_identifier(db, identity_id, valid_from)
    if current and current.identifier_value == new_isin:
        return current
    conflicting = (
        db.query(ETFIdentifier)
        .filter(
            ETFIdentifier.identifier_type == "ISIN",
            func.upper(ETFIdentifier.identifier_value) == new_isin,
            _active_on(ETFIdentifier, valid_from),
            ETFIdentifier.identity_id != identity_id,
        )
        .first()
    )
    if conflicting:
        raise ValueError(f"ISIN {new_isin} is already assigned to another share class")
    if current:
        if current.valid_from >= valid_from:
            db.delete(current)
        else:
            current.valid_to = valid_from
    row = ETFIdentifier(
        identity_id=identity_id,
        identifier_type="ISIN",
        identifier_value=new_isin,
        valid_from=valid_from,
    )
    db.add(row)
    db.flush()
    return row


def _upsert_temporal_version(db, model, key_name, key_value, valid_from, values):
    query = db.query(model).filter(
        getattr(model, key_name) == key_value,
        model.valid_from == valid_from,
    )
    row = query.first()
    next_row = (
        db.query(model)
        .filter(getattr(model, key_name) == key_value, model.valid_from > valid_from)
        .order_by(model.valid_from)
        .first()
    )
    if row is None:
        previous = (
            db.query(model)
            .filter(getattr(model, key_name) == key_value, model.valid_from < valid_from)
            .order_by(model.valid_from.desc())
            .first()
        )
        if previous and (previous.valid_to is None or previous.valid_to > valid_from):
            previous.valid_to = valid_from
        row = model(
            **{key_name: key_value},
            valid_from=valid_from,
            valid_to=next_row.valid_from if next_row else None,
            **values,
        )
        db.add(row)
    else:
        for field, value in values.items():
            setattr(row, field, value)
        row.valid_to = next_row.valid_from if next_row else None
    return row


def upsert_fund_version(
    db: Session, fund_id: UUID, valid_from: date, values: dict
) -> ETFFundVersion:
    current = get_fund_version(db, fund_id, valid_from)
    resolved = {field: getattr(current, field, None) for field in FUND_VERSION_FIELDS}
    resolved.update({field: value for field, value in values.items() if field in FUND_VERSION_FIELDS})
    if not resolved.get("name"):
        resolved["name"] = str(fund_id)
    return _upsert_temporal_version(
        db, ETFFundVersion, "fund_id", fund_id, valid_from, resolved
    )


def ensure_share_class(
    db: Session,
    identity_id: UUID,
    valid_date: Optional[date] = None,
    *,
    fund_currency: Optional[str] = None,
) -> ETFShareClass:
    """Ensure stable fund and share-class rows exist for an identity."""
    share_class = db.query(ETFShareClass).filter_by(identity_id=identity_id).first()
    if share_class is None:
        fund = ETFFund()
        db.add(fund)
        db.flush()
        share_class = ETFShareClass(
            identity_id=identity_id,
            fund_id=fund.id,
        )
        db.add(share_class)
        db.flush()
    if fund_currency:
        fund = db.query(ETFFund).filter_by(id=share_class.fund_id).first()
        current = get_fund_version(db, share_class.fund_id, valid_date)
        if fund and not fund.share_classes_complete:
            fund_values = {field: getattr(current, field, None) for field in FUND_VERSION_FIELDS}
            fund_values["base_currency"] = fund_currency.strip().upper()[:3]
            if not fund_values.get("name"):
                identifier = get_identifier(db, identity_id, valid_date)
                fund_values["name"] = identifier.identifier_value if identifier else str(identity_id)
            _upsert_temporal_version(
                db, ETFFundVersion, "fund_id", share_class.fund_id,
                as_of_date(valid_date), fund_values,
            )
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
    current = get_share_class_version(db, identity_id)
    class_values = {field: getattr(current, field, None) for field in SHARE_CLASS_VERSION_FIELDS}
    if currency is not None:
        class_values["currency"] = currency.strip().upper()[:3] or None
    if dividend_policy is not None:
        class_values["dividend_policy"] = dividend_policy
    if hedged is not None:
        class_values["hedged"] = hedged
    if any(value is not None for value in (currency, dividend_policy, hedged)):
        _upsert_temporal_version(
            db, ETFShareClassVersion, "share_class_id", identity_id,
            date.today(), class_values,
        )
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
) -> Optional[FundSizeSnapshot]:
    share_class = db.query(ETFShareClass).filter_by(identity_id=identity_id).first()
    if share_class is None:
        return None
    return (
        db.query(FundSizeSnapshot)
        .filter(FundSizeSnapshot.fund_id == share_class.fund_id,
                FundSizeSnapshot.valid_date <= as_of_date(valid_date))
        .order_by(FundSizeSnapshot.valid_date.desc())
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
) -> Optional[FundSizeSnapshot]:
    if fund_size is None:
        return None
    effective_date = as_of_date(valid_date)
    share_class = ensure_share_class(db, identity_id, effective_date, fund_currency=currency)
    fund_version = get_fund_version(db, share_class.fund_id, effective_date)
    class_version = get_share_class_version(db, identity_id, effective_date)
    return upsert_fund_size_for_fund(
        db,
        share_class.fund_id,
        fund_size,
        effective_date,
        currency or (fund_version.base_currency if fund_version else None)
        or (class_version.currency if class_version else None)
        or "USD",
    )


def upsert_fund_size_for_fund(
    db: Session,
    fund_id: UUID,
    fund_size: Optional[int],
    valid_date: Optional[date] = None,
    currency: Optional[str] = None,
) -> Optional[FundSizeSnapshot]:
    if fund_size is None:
        return None
    effective_date = as_of_date(valid_date)
    normalized_currency = (currency or "").strip().upper()[:3] or None
    row = db.query(FundSizeSnapshot).filter(
        FundSizeSnapshot.fund_id == fund_id,
        FundSizeSnapshot.valid_date == effective_date,
    ).first()
    if row is None:
        row = FundSizeSnapshot(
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
        fund_version = get_fund_version(db, fund.id, effective_date)
        base_currency = fund_version.base_currency if fund_version else None
        classes = db.query(ETFShareClass).filter_by(fund_id=fund.id).all()
        if not classes or not base_currency:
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
            rate = get_rate_on_or_before(db, snapshot.currency, base_currency, snapshot.valid_date)
            if rate is None:
                valid = False
                break
            snapshots.append((snapshot.valid_date, float(assets) * rate))
        if not valid or not snapshots:
            continue
        aggregate_date = max(snapshot_date for snapshot_date, _ in snapshots)
        total_assets = round(sum(value for _, value in snapshots))
        upsert_fund_size_for_fund(db, fund.id, total_assets, aggregate_date, base_currency)
        updated_funds.append(fund.id)
    return updated_funds
