"""Railway cron example: refresh fund-size snapshots for iShares ETFs."""

from datetime import date, datetime, timezone
import importlib.util
import json
from pathlib import Path
import sys

from app.schemas import ETF, FundSize
from app.services.etf_history import latest_etf_query, upsert_fund_size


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
    etfs = latest_etf_query(db, as_of).filter(
        ETF.provider.ilike("%ishares%")
    ).order_by(ETF.isin).all()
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
            if not isinstance(fund_size, int) or isinstance(fund_size, bool) or fund_size <= 0:
                raise ValueError("source returned an invalid fund size")
            if not source_currency:
                raise ValueError("source returned no currency")
            etf_currency = (etf.currency or "").strip().upper()
            if etf_currency and etf_currency != source_currency:
                raise ValueError(
                    f"source currency {source_currency} does not match ETF currency {etf_currency}"
                )
        except Exception as exc:
            errors.append(f"{etf.isin}: {exc}")
            if progress:
                progress(f"[{index}/{len(etfs)}] Failed {etf.isin}: {exc}")
            continue

        exists = db.query(FundSize.id).filter_by(
            etf_id=etf.identity_id,
            valid_date=source_date,
        ).first() is not None
        upsert_fund_size(db, etf.identity_id, fund_size, source_date)
        if exists:
            updated += 1
        else:
            created += 1
        if progress:
            progress(f"[{index}/{len(etfs)}] Saved {etf.isin} AUM for {source_date} ({source_currency}).")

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