"""Railway cron example: upsert a test fund-size snapshot for every ETF."""

from datetime import date, datetime, timezone
import json

from app.schemas import FundSize
from app.services.etf_history import latest_etf_query, upsert_fund_size

TEST_FUND_SIZE = 1_000_000


def load_fund_size_snapshots(db, valid_date: date) -> dict:
    """Upsert the test fund size for every ETF version current on ``valid_date``."""
    etfs = latest_etf_query(db, valid_date).order_by("isin").all()
    created = 0
    updated = 0

    for etf in etfs:
        exists = db.query(FundSize.id).filter_by(
            etf_id=etf.identity_id,
            valid_date=valid_date,
        ).first() is not None
        upsert_fund_size(db, etf.identity_id, TEST_FUND_SIZE, valid_date)
        if exists:
            updated += 1
        else:
            created += 1

    db.flush()
    return {
        "valid_date": valid_date.isoformat(),
        "fund_size": TEST_FUND_SIZE,
        "etfs_processed": len(etfs),
        "records_created": created,
        "records_updated": updated,
    }


def main() -> int:
    from app.db.database import SessionLocal

    try:
        valid_date = datetime.now(timezone.utc).date()
        with SessionLocal.begin() as db:
            result = load_fund_size_snapshots(db, valid_date)
    except Exception as exc:
        print(json.dumps({"status": "error", "message": str(exc)}))
        return 1

    print(json.dumps({"status": "ok", **result}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())