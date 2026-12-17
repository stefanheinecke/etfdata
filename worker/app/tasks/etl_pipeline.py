import logging
import os
import requests
import time
from datetime import datetime
from sqlalchemy.orm import Session
from app.schemas import ETLJob

logger = logging.getLogger(__name__)

BACKEND_URL = os.getenv("BACKEND_URL", "http://backend:8000")
ADMIN_SECRET = os.getenv("ADMIN_SECRET", "")

class ETLPipeline:
    def __init__(self, db: Session):
        self.db = db

    def run_etl_job(self, job_name: str):
        job = ETLJob(
            job_name=job_name,
            status="running",
            started_at=datetime.utcnow()
        )
        self.db.add(job)
        self.db.commit()

        try:
            logger.info(f"Starting ETL job: {job_name}")

            if job_name == "daily_etf_import":
                records = self._import_etf_data()
            elif job_name == "daily_holdings_import":
                records = self._import_holdings_data()
            elif job_name == "daily_allocations_import":
                records = self._import_allocations_data()
            else:
                records = 0

            job.status = "completed"
            job.completed_at = datetime.utcnow()
            job.records_processed = records

            logger.info(f"ETL job {job_name} completed with {records} records")

        except Exception as e:
            job.status = "failed"
            job.completed_at = datetime.utcnow()
            job.error_message = str(e)
            logger.error(f"ETL job {job_name} failed: {str(e)}")

        self.db.commit()
        return job

    def _import_etf_data(self) -> int:
        """Import available iShares NAV history through the backend bulk job."""
        resp = requests.post(
            f"{BACKEND_URL}/admin/import-prices-ishares/bulk",
            headers={"x-admin-secret": ADMIN_SECRET},
            timeout=30,
        )
        resp.raise_for_status()
        job_id = resp.json()["job_id"]
        deadline = time.monotonic() + 3600
        while time.monotonic() < deadline:
            status = requests.get(
                f"{BACKEND_URL}/admin/import-prices-ishares/bulk/status/{job_id}",
                headers={"x-admin-secret": ADMIN_SECRET},
                timeout=30,
            )
            status.raise_for_status()
            data = status.json()
            if data.get("status") in {"done", "error"}:
                break
            time.sleep(2)
        else:
            raise TimeoutError("iShares NAV-history import did not finish within one hour")

        if data.get("status") == "error":
            raise RuntimeError("; ".join(data.get("errors", [])) or "iShares import failed")

        rows = data.get("total_rows_upserted", 0)
        errors = data.get("errors", [])
        if errors:
            logger.warning("iShares NAV import reported errors: %s", errors)
        logger.info("iShares NAV import: %d rows upserted across %d ETFs",
                    rows, len(data.get("etfs", [])))
        return rows

    def _import_holdings_data(self) -> int:
        # Holdings change monthly — not implemented for daily refresh
        return 0

    def _import_allocations_data(self) -> int:
        # Allocations change monthly — not implemented for daily refresh
        return 0
