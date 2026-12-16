from uuid import UUID
from sqlalchemy.orm import Session
from fastapi import HTTPException
from datetime import date
from app.services.etf_history import get_etf


def resolve_etf(db: Session, etf_ref: str, valid_date: date | None = None):
    """Resolve the ETF version valid on the requested date (today by default).

    UUIDs may identify the stable ETF identity or any historical version.
    Raises HTTP 404 if not found.
    """
    etf = get_etf(db, etf_ref, valid_date)
    if etf is None:
        raise HTTPException(status_code=404, detail=f"ETF '{etf_ref}' not found")
    return etf
