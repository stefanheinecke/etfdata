"""Railway cron example: refresh fund-size snapshots for iShares ETFs."""

from datetime import date, datetime, timezone
import importlib.util
import json
import math
from pathlib import Path
import sys

from app.schemas import ETFFund, FundSizeSnapshot
from app.services.etf_history import (
    aggregate_complete_funds,
    create_or_get_etf_version,
    ensure_share_class,
    list_etf_versions,
    upsert_fund_size,
    upsert_share_class_snapshot,
)


def fetch_ishares_fund_size(isin: str) -> dict:
    """Load the local iShares provider adapter from the repository/deployment."""
    for parent in Path(__file__).resolve().parents:
        provider_dir = parent / "astra"
        module_path = provider_dir / "smi_reconstruction.py"
        if module_path.is_file():
            module_name = "smi_reconstruction"
            loaded = sys.modules.get(module_name)
            if loaded is not None and Path(getattr(loaded, "__file__", "")).resolve() == module_path.resolve():
                return loaded.fetch_ishares_fund_size(isin)
            spec = importlib.util.spec_from_file_location(module_name, module_path)
            if spec is None or spec.loader is None:
                raise RuntimeError(f"Could not load iShares adapter at {module_path}")
            module = importlib.util.module_from_spec(spec)
            sys.modules[module_name] = module
            try:
                spec.loader.exec_module(module)
            except Exception:
                sys.modules.pop(module_name, None)
                raise
            return module.fetch_ishares_fund_size(isin)
    raise RuntimeError("astra/smi_reconstruction.py was not found")


def load_fund_size_snapshots(db, as_of: date | None = None, fetcher=None, progress=None) -> dict:
    """Fetch and upsert iShares fund-level Net Assets for current iShares ETFs.

    The saved valid_date is the date reported by iShares, not the import date.
    Non-iShares ETFs are intentionally excluded because this source cannot
    authoritatively report their assets.
    """
    as_of = as_of or datetime.now(timezone.utc).date()
    fetcher = fetcher or fetch_ishares_fund_size
    etfs = list_etf_versions(db, as_of, provider_contains="ishares")
    if progress:
        progress(f"Found {len(etfs)} current iShares ETFs to process.")
    created = 0
    updated = 0
    errors = []

    for index, etf in enumerate(etfs, start=1):
        if progress:
            progress(f"[{index}/{len(etfs)}] Fetching fund size for {etf.isin}.")
        try:
            source = fetcher(etf.isin)
            source_date = date.fromisoformat(source["as_of"])
            fund_size = source["fund_size"]
            source_currency = source["currency"].strip().upper()
            fund_currency = (source.get("fund_currency") or source_currency).strip().upper()
            class_currency = (source.get("share_class_currency") or etf.currency or source_currency).strip().upper()
            class_assets = source.get("share_class_assets")
            shares_outstanding = source.get("shares_outstanding")
            nav = source.get("nav")
            if not isinstance(fund_size, int) or isinstance(fund_size, bool) or fund_size <= 0:
                raise ValueError("source returned an invalid fund size")
            if not source_currency:
                raise ValueError("source returned no currency")
            if class_assets is not None:
                class_assets = float(class_assets)
                if not math.isfinite(class_assets) or class_assets <= 0:
                    class_assets = None
            if shares_outstanding is not None and (
                not isinstance(shares_outstanding, int)
                or isinstance(shares_outstanding, bool)
                or shares_outstanding <= 0
            ):
                raise ValueError("source returned invalid shares outstanding")
            if nav is not None:
                nav = float(nav)
                if not math.isfinite(nav) or nav <= 0:
                    raise ValueError("source returned an invalid NAV")
        except Exception as exc:
            errors.append(f"{etf.isin}: {exc}")
            if progress:
                progress(f"[{index}/{len(etfs)}] Failed {etf.isin}: {exc}")
            continue

        share_class = ensure_share_class(
            db, etf.identity_id, source_date, fund_currency=fund_currency
        )
        exists = db.query(FundSizeSnapshot.id).filter_by(
            fund_id=share_class.fund_id,
            valid_date=source_date,
        ).first() is not None
        version_values = {
            "name": source.get("share_class_name") or etf.name,
            "fund_name": source.get("fund_name") or etf.fund_name or etf.name,
            "provider": source.get("provider") or etf.provider or "iShares",
            "fund_currency": fund_currency,
            "currency": class_currency,
            "dividend_policy": source.get("dividend_policy") or etf.dividend_policy,
            "hedged": source.get("hedged") if source.get("hedged") is not None else etf.hedged,
        }
        create_or_get_etf_version(db, etf.isin, source_date, version_values)
        share_class_snapshot = upsert_share_class_snapshot(
            db,
            etf.identity_id,
            source_date,
            class_currency,
            shares_outstanding,
            nav,
            class_assets,
        )
        fund = db.query(ETFFund).filter_by(id=share_class.fund_id).first()
        if not (fund and fund.share_classes_complete):
            upsert_fund_size(db, etf.identity_id, fund_size, source_date, fund_currency)
        if exists:
            updated += 1
        else:
            created += 1
        if progress:
            progress(
                f"[{index}/{len(etfs)}] Saved {etf.isin} share-class metrics for "
                f"{share_class_snapshot.valid_date} ({class_currency}); fund AUM currency {fund_currency}."
            )

    aggregate_complete_funds(db, as_of)
    db.flush()
    return {
        "as_of": as_of.isoformat(),
        "etfs_considered": len(etfs),
        "etfs_imported": created + updated,
        "records_created": created,
        "records_updated": updated,
        "errors": errors,
    }


def main() -> int:
    from app.db.database import SessionLocal

    as_of = datetime.now(timezone.utc).date()
    print(json.dumps({"status": "starting", "as_of": as_of.isoformat()}), flush=True)
    try:
        with SessionLocal.begin() as db:
            result = load_fund_size_snapshots(
                db,
                as_of,
                progress=lambda message: print(message, flush=True),
            )
    except Exception as exc:
        print(json.dumps({"status": "error", "message": str(exc)}), flush=True)
        return 1

    print(json.dumps({"status": "ok", **result}), flush=True)
    return 1 if result["errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())