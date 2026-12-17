import os
import hmac
import threading
from datetime import date as date_type
from pathlib import Path
from uuid import UUID, uuid4
from fastapi import APIRouter, Cookie, Depends, HTTPException, Header, UploadFile, File
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from typing import List, Optional
from app.db.database import get_db, SessionLocal
from app.core.auth import create_api_key, verify_api_key

router = APIRouter(prefix="/admin", tags=["admin"])

# Root of the backend package (parents[3] = routes -> api -> app -> backend root),
# where import_provider_metadata.py and the provider Excel exports live.
_BACKEND_ROOT = Path(__file__).resolve().parents[3]

# ---------------------------------------------------------------------------
# In-memory job store for async price refresh progress tracking
# ---------------------------------------------------------------------------
_refresh_jobs: dict[str, dict] = {}


class ETFUpdateBody(BaseModel):
    name: Optional[str] = None
    isin: Optional[str] = None
    ter: Optional[float] = None
    currency: Optional[str] = None
    benchmark: Optional[str] = None
    provider: Optional[str] = None
    domicile: Optional[str] = None
    fund_size: Optional[int] = None
    fund_size_currency: Optional[str] = None
    hedged: Optional[bool] = None
    valid_date: Optional[date_type] = None
    dividend_policy: Optional[str] = None
    replication_method: Optional[str] = None


class ETFShareClassUpdateBody(BaseModel):
    fund_id: UUID
    currency: Optional[str] = None
    dividend_policy: Optional[str] = None
    hedged: Optional[bool] = None


class ETFFundUpdateBody(BaseModel):
    name: Optional[str] = None
    base_currency: Optional[str] = None
    share_classes_complete: Optional[bool] = None


class HoldingUpdateBody(BaseModel):
    instrument_isin: Optional[str] = None
    instrument_name: Optional[str] = None
    weight: Optional[float] = None
    sector: Optional[str] = None
    country: Optional[str] = None


class HoldingCreateBody(BaseModel):
    instrument_isin: Optional[str] = None  # May not be available in all factsheets
    instrument_name: str
    weight: float
    sector: Optional[str] = None
    country: Optional[str] = None
    date: Optional[date_type] = None


async def verify_admin_access(
    x_admin_secret: str = Header(None),
    x_api_key: str = Header(None),
    web_session: str = Cookie(None),
    db: Session = Depends(get_db),
):
    admin_secret = os.getenv("ADMIN_SECRET")
    if admin_secret and x_admin_secret and hmac.compare_digest(x_admin_secret, admin_secret):
        return

    api_key = await verify_api_key(x_api_key=x_api_key, web_session=web_session, db=db)
    if not getattr(api_key, "is_admin", False):
        raise HTTPException(status_code=403, detail="Admin access required")
    return api_key


verify_admin_secret = verify_admin_access


@router.get("/verify")
async def verify_endpoint(_: None = Depends(verify_admin_access)):
    return {"status": "ok"}


def _holdings_script():
    """Load astra/smi_reconstruction.py (copied into the image on Railway, sibling folder locally)."""
    import importlib.util
    import sys

    if "smi_reconstruction" in sys.modules:
        return sys.modules["smi_reconstruction"]
    for candidate in (_BACKEND_ROOT / "astra", _BACKEND_ROOT.parent / "astra"):
        path = candidate / "smi_reconstruction.py"
        if path.exists():
            spec = importlib.util.spec_from_file_location("smi_reconstruction", path)
            module = importlib.util.module_from_spec(spec)
            sys.modules["smi_reconstruction"] = module
            spec.loader.exec_module(module)
            return module
    raise HTTPException(status_code=503, detail="smi_reconstruction.py not found on server")


@router.post("/import-holdings")
def import_holdings_endpoint(
    isin: str,
    provider: str = "ishares",
    as_of: Optional[str] = None,
    holdings_file: Optional[UploadFile] = File(None),
    db: Session = Depends(get_db),
    _: None = Depends(verify_admin_secret),
):
    """Retrieve provider holdings (iShares automatic; UBS via uploaded export) and
    replace that ETF's holdings snapshot for the source valuation date.
    The ETF must already exist; metadata, prices and other dates are untouched."""
    import tempfile
    from app.services.holdings_db_import import import_holdings

    script = _holdings_script()
    temp_path = None
    try:
        etf_isin = script.validate_isin(isin)
        if holdings_file:
            content = holdings_file.file.read(30_000_001)
            if len(content) > 30_000_000:
                raise HTTPException(status_code=413, detail="Holdings export exceeds the 30 MB limit")
            suffix = Path(holdings_file.filename or "holdings.csv").suffix or ".csv"
            with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
                tmp.write(content)
                temp_path = tmp.name
        holdings, _diagnostics = script.provider_holdings(
            etf_isin, provider=provider, holdings_file=temp_path, as_of=as_of or None)
        result = import_holdings(db, etf_isin, holdings)
        db.commit()
        return result
    except HTTPException:
        db.rollback()
        raise
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        db.rollback()
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    finally:
        if temp_path:
            os.unlink(temp_path)


@router.post("/import-prices-ishares")
def import_prices_ishares_endpoint(
    isin: str,
    db: Session = Depends(get_db),
    _: None = Depends(verify_admin_secret),
):
    """Fetch the full since-inception daily NAV history for an ETF straight from
    its iShares product page (astra/smi_reconstruction.py fetch_ishares_nav_history)
    and upsert it into the Performance table. Unlike EODHD/yfinance, this needs
    no ticker/exchange resolution — only the ISIN — and iShares embeds the
    complete history in the page, not just a recent window.
    The ETF must already exist; only its Performance rows are affected."""
    from app.schemas import ETF
    from app.services.price_fetcher_ishares import fetch_prices_ishares

    etf_isin = isin.strip().upper()
    from app.api.utils import resolve_etf
    etf = resolve_etf(db, etf_isin)
    if not etf:
        raise HTTPException(status_code=404, detail=f"ETF with ISIN {etf_isin} not found")
    result = fetch_prices_ishares(etf.identity_id, etf_isin, db)
    if not result["success"]:
        raise HTTPException(status_code=502, detail=result["error"])
    return result


@router.post("/import-prices-ishares/bulk")
def import_prices_ishares_bulk_endpoint(
    isins: Optional[str] = None,
    only_missing: bool = True,
    _: None = Depends(verify_admin_secret),
):
    """Start an async bulk NAV-history import across many ETFs (see
    /admin/import-prices-ishares for the single-ISIN version). Returns a
    job_id immediately; poll GET /admin/refresh-prices/status/{job_id} (same
    job store/shape as the yfinance/EODHD refresh job) for live progress.

    Defaults to every ETF whose provider is iShares — this only works for
    iShares-branded products. Pass isins= (comma-separated) to restrict to a
    specific subset instead. only_missing=true (default) skips ETFs that
    already have at least one Performance row, so re-running the job is cheap;
    pass only_missing=false to force a full re-fetch for every matched ETF."""
    from app.schemas import ETF, Performance
    from app.services.etf_history import latest_etf_query, get_etf_version

    db = SessionLocal()
    try:
        query = latest_etf_query(db)
        if isins:
            isin_list = [i.strip().upper() for i in isins.split(",") if i.strip()]
            query = query.filter(ETF.isin.in_(isin_list))
        else:
            query = query.filter(ETF.provider.ilike("ishares"))
        etfs = query.order_by(ETF.isin).all()

        if only_missing and etfs:
            have_prices = {row[0] for row in db.query(Performance.etf_id).filter(
                Performance.etf_id.in_([e.identity_id for e in etfs])).distinct().all()}
            etfs = [e for e in etfs if e.identity_id not in have_prices]

        etf_ids = [e.identity_id for e in etfs]
    finally:
        db.close()

    job_id = str(uuid4())
    _refresh_jobs[job_id] = {
        "status": "running", "done": 0, "total": len(etf_ids), "current_ticker": "",
        "total_rows_upserted": 0, "etfs": [], "errors": [],
    }

    def _run():
        import time
        from app.services.price_fetcher_ishares import fetch_prices_ishares

        db2 = SessionLocal()
        try:
            for i, etf_id in enumerate(etf_ids):
                etf = get_etf_version(db2, etf_id)
                if not etf:
                    continue
                _refresh_jobs[job_id].update({"done": i, "current_ticker": etf.isin})
                try:
                    result = fetch_prices_ishares(etf.identity_id, etf.isin, db2)
                    if result["success"]:
                        _refresh_jobs[job_id]["total_rows_upserted"] += result["price_count"]
                        _refresh_jobs[job_id]["etfs"].append(
                            {"isin": etf.isin, "rows_upserted": result["price_count"], "source": "ishares"})
                    else:
                        _refresh_jobs[job_id]["errors"].append(f"{etf.isin}: {result['error']}")
                except Exception as exc:
                    db2.rollback()
                    _refresh_jobs[job_id]["errors"].append(f"{etf.isin}: {exc}")
                time.sleep(1.5)  # be a good citizen to the issuer's site between requests
            _refresh_jobs[job_id].update({"status": "done", "done": len(etf_ids), "current_ticker": ""})
        except Exception as exc:
            _refresh_jobs[job_id].update({"status": "error", "errors": _refresh_jobs[job_id]["errors"] + [str(exc)]})
        finally:
            db2.close()

    threading.Thread(target=_run, daemon=True).start()
    return {"job_id": job_id, "total": len(etf_ids)}


@router.post("/refresh-prices")
def refresh_prices_endpoint(_: None = Depends(verify_admin_secret)):
    """
    Start an async price refresh job. Returns a job_id immediately.
    Poll GET /admin/refresh-prices/status/{job_id} for live progress.
    """
    from app.services.ishares_import import refresh_daily_prices

    job_id = str(uuid4())
    _refresh_jobs[job_id] = {
        "status": "running",
        "done": 0,
        "total": 0,
        "current_ticker": "",
        "total_rows_upserted": 0,
        "etfs": [],
        "errors": [],
    }

    def _run():
        db = SessionLocal()
        try:
            def _progress(done: int, total: int, ticker: str):
                _refresh_jobs[job_id].update({"done": done, "total": total, "current_ticker": ticker})

            result = refresh_daily_prices(db, progress_cb=_progress)
            _refresh_jobs[job_id].update({
                "status": "done",
                "done": result.get("total_etfs", 0),
                "total": result.get("total_etfs", 0),
                "current_ticker": "",
                "total_rows_upserted": result["total_rows_upserted"],
                "etfs": result["etfs"],
                "errors": result["errors"],
            })
        except Exception as exc:
            _refresh_jobs[job_id].update({"status": "error", "errors": [str(exc)]})
        finally:
            db.close()

    threading.Thread(target=_run, daemon=True).start()
    return {"job_id": job_id}


@router.get("/refresh-prices/status/{job_id}")
def refresh_prices_status(job_id: str, _: None = Depends(verify_admin_secret)):
    """Poll for progress of a running or completed refresh job."""
    job = _refresh_jobs.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found or expired.")
    return job


@router.post("/refresh-fx-rates")
def refresh_fx_rates_endpoint(
    db: Session = Depends(get_db),
    _: None = Depends(verify_admin_secret),
):
    """
    Fetch/store the latest rate to USD for every distinct ETF currency, via the
    free Frankfurter API (frankfurter.dev — no API key, no quotas).
    Used to convert fund_size into a comparable USD figure (fund_size_usd) across
    ETFs denominated in different currencies (e.g. JPY funds otherwise look huge
    purely due to currency, not actual size).
    """
    from app.services.fx_service import refresh_all_fx_rates
    return refresh_all_fx_rates(db)


@router.post("/recalculate-scores")
def recalculate_scores_endpoint(
    db: Session = Depends(get_db),
    _: None = Depends(verify_admin_secret),
):
    """
    Force-recompute the TrueETF Quality Score for every ETF and overwrite the
    cached values in the etf_scores table. Normal /scores/etfs requests reuse
    the cache, so run this after holdings, allocation, or fund size data changes.
    """
    from app.services.scoring_service import compute_trueetf_scores
    results = compute_trueetf_scores(db, force_recalculate=True)
    available = [r for r in results if r["status"] == "available"]
    return {
        "total": len(results),
        "available": len(available),
        "unavailable": len(results) - len(available),
    }


@router.post("/backfill-eodhd-symbols")
def backfill_eodhd_symbols(
    db: Session = Depends(get_db),
    _: None = Depends(verify_admin_secret),
):
    """
    One-time migration: populate etf.listings['eodhd_symbol'] for ETFs that were
    imported before this field was tracked. Derives the symbol from the ETF ticker
    and the exchange suffix inferred from their price history currency.
    After running this, 'Refresh Prices' will use EODHD for all ETFs.
    """
    from app.schemas import ETF as ETFModel
    import os, requests as req_lib

    token = os.getenv("EODHD_TOKEN")
    if not token:
        raise HTTPException(status_code=503, detail="EODHD_TOKEN not set — cannot verify symbols.")

    etfs = db.query(ETFModel).order_by(ETFModel.isin).all()
    updated = []
    skipped = []

    for etf in etfs:
        # Already has a symbol stored
        if etf.listings and etf.listings.get("eodhd_symbol"):
            skipped.append({"isin": etf.isin, "reason": "already set",
                            "eodhd_symbol": etf.listings["eodhd_symbol"]})
            continue

        # Try to derive from catalogue yfinance symbol - use ISIN if available
        candidate = None
        if etf.listings and etf.listings.get("eodhd_symbol"):
            candidate = etf.listings["eodhd_symbol"]
        else:
            # Guess based on currency: USD→.US, EUR→.AS, GBP→.LSE (best effort)
            # Without ticker, we use ISIN-based logic or currency hints
            suffix = {"USD": ".US", "GBP": ".LSE", "EUR": ".AS"}.get(etf.currency or "", ".AS")
            # Use provider name + ISIN for better matching
            if etf.provider:
                candidate = f"{etf.provider}_{etf.isin}{suffix}"
            else:
                candidate = f"{etf.isin}{suffix}"

        # Verify the candidate actually returns data from EODHD
        try:
            resp = req_lib.get(
                f"https://eodhd.com/api/eod/{candidate}",
                params={"api_token": token, "fmt": "json", "from": "2026-01-01",
                        "to": "2026-01-31", "period": "d"},
                timeout=15,
            )
            if resp.status_code == 200 and resp.json():
                etf.listings = {**(etf.listings or {}), "eodhd_symbol": candidate}
                db.commit()
                updated.append({"isin": etf.isin, "eodhd_symbol": candidate})
            else:
                skipped.append({"isin": etf.isin, "reason": f"HTTP {resp.status_code} or empty",
                                "candidate": candidate})
        except Exception as exc:
            skipped.append({"isin": etf.isin, "reason": str(exc), "candidate": candidate})

    return {"updated": updated, "skipped": skipped}


@router.post("/preview-import")
def preview_import_endpoint(
    symbol: str,
    isin: Optional[str] = None,
    name: Optional[str] = None,
    ter: Optional[float] = None,
    csv_file: Optional[UploadFile] = File(None),
    db: Session = Depends(get_db),
    _: None = Depends(verify_admin_secret),
):
    """
    Preview an ETF import without committing to database.
    Fetches metadata, prices (1-2 years), and calculates performance metrics.
    
    Returns: {
        metadata: {name, isin, ter, currency, provider, domicile, fund_size},
        metrics: {total_return, ytd_return, volatility, sharpe_ratio, max_drawdown, ...},
        prices: [{date, close_price}, ...],  # Last 1-2 years, sampled for charting
        holdings_preview: {count, ...},
        message: "Ready to import"
    }
    """
    from app.services.etf_import_service import (
        _eodhd_token, _fetch_eodhd_meta, _fetch_eodhd_isin, 
        _fetch_eodhd_currency, _upload_performance, upsert_eodhd_prices
    )
    from app.services.performance_calculator import calculate_metrics, get_price_points_for_chart
    from app.schemas import Performance
    
    logs: list = []
    symbol = symbol.strip().upper()
    ticker = symbol.split(".")[0]
    
    try:
        # ---- Metadata ----
        logs.append(f"Preview: fetching metadata for {symbol}...")
        token = _eodhd_token()
        eodhd_meta = {}
        if token:
            eodhd_meta = _fetch_eodhd_meta(symbol, token, logs)
            if not eodhd_meta or not eodhd_meta.get("name"):
                # Try fallback exchanges
                fallback_exchanges = ["LSE", "XETRA", "MI", "PA", "AS"]
                for fb_exch in fallback_exchanges:
                    fb_sym = f"{ticker}.{fb_exch}"
                    eodhd_meta = _fetch_eodhd_meta(fb_sym, token, logs)
                    if eodhd_meta and eodhd_meta.get("name"):
                        break
        
        # Apply overrides
        isin_final = (isin or eodhd_meta.get("isin") or "").strip().upper() or None
        name_final = name or eodhd_meta.get("name") or ticker
        ter_final = ter if ter is not None else eodhd_meta.get("ter")
        currency_final = eodhd_meta.get("currency") or "USD"
        
        metadata = {
            "name": name_final,
            "isin": isin_final,
            "ter": ter_final,
            "currency": currency_final,
            "provider": eodhd_meta.get("provider"),
            "domicile": eodhd_meta.get("domicile"),
            "fund_size": eodhd_meta.get("fund_size"),
            "benchmark": eodhd_meta.get("benchmark"),
            "dividend_policy": eodhd_meta.get("dividend_policy"),
        }
        
        # ---- Fetch Last 2 Years of Prices ----
        logs.append(f"Fetching price history...")
        price_data = []
        if token:
            try:
                import requests
                from datetime import date, timedelta
                
                to_date = date.today()
                from_date = to_date - timedelta(days=730)  # ~2 years
                
                resp = requests.get(
                    f"https://eodhd.com/api/eod/{symbol}",
                    params={
                        "api_token": token,
                        "fmt": "json",
                        "from": from_date.isoformat(),
                        "to": to_date.isoformat(),
                        "period": "d"
                    },
                    timeout=60,
                )
                
                if resp.status_code == 200:
                    rows = resp.json()
                    for row in rows:
                        close = float(row.get("adjusted_close") or row.get("close") or 0)
                        if close > 0:
                            price_data.append({
                                "date": row["date"],
                                "close_price": round(close, 4),
                            })
                    logs.append(f"Fetched {len(price_data)} price records")
                else:
                    logs.append(f"Price fetch failed: HTTP {resp.status_code}")
            except Exception as e:
                logs.append(f"Price fetch error: {e}")
        
        # ---- Calculate Metrics ----
        metrics = {}
        if price_data:
            metrics = calculate_metrics(price_data)
            logs.append(f"Calculated metrics from {metrics['price_count']} prices")
        else:
            logs.append("No price data available for metrics")
        
        # ---- Holdings Preview ----
        holdings_preview = {
            "count": len(eodhd_meta.get("holdings", [])),
            "sample": [
                {
                    "name": h["name"],
                    "weight": h["weight"],
                    "sector": h.get("sector", "—"),
                }
                for h in eodhd_meta.get("holdings", [])[:5]
            ] if eodhd_meta.get("holdings") else []
        }
        
        # ---- Chart Data (sampled for frontend) ----
        chart_data = get_price_points_for_chart(price_data, max_points=250)
        
        return {
            "status": "ok",
            "metadata": metadata,
            "metrics": metrics,
            "prices": chart_data,
            "holdings_preview": holdings_preview,
            "logs": logs,
            "ready_to_import": isin_final is not None and len(price_data) > 10,
            "message": "Preview complete. Ready to import." if len(price_data) > 10 else "Warning: Limited price data"
        }
    
    except Exception as exc:
        logs.append(f"Preview failed: {exc}")
        raise HTTPException(status_code=500, detail=str(exc))


@router.post("/import-etf")
def import_etf_endpoint(
    symbol: str,
    isin: Optional[str] = None,
    name: Optional[str] = None,
    ter: Optional[float] = None,
    valid_date: Optional[date_type] = None,
    csv_file: Optional[UploadFile] = File(None),
    db: Session = Depends(get_db),
    _: None = Depends(verify_admin_secret),
):
    """Register or update an ETF by EODHD symbol (e.g. 'EIMI.SW', 'SWDA.LSE').
    All metadata is fetched from EODHD. Provide isin only if EODHD does not return it."""
    from app.services.etf_import_service import import_etf
    csv_bytes = csv_file.file.read() if csv_file else None
    logs: list = []
    try:
        result = import_etf(symbol, csv_bytes, db, logs, isin_override=isin, name_override=name,
                    ter_override=ter, valid_date=valid_date)
        return {"status": "ok", "logs": logs, **result}
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Unexpected error: {exc}")


@router.post("/init-db")
def init_db_endpoint(_: None = Depends(verify_admin_secret)):
    from app.db.database import init_db
    init_db()
    return {"status": "ok", "message": "Database tables created"}


@router.post("/api-keys")
def create_key(
    name: str,
    email: str,
    rate_limit_per_minute: int = 60,
    db: Session = Depends(get_db),
    _: None = Depends(verify_admin_secret),
):
    raw_key, db_key = create_api_key(db, name=name, rate_limit_per_minute=rate_limit_per_minute, email=email)
    return {
        "api_key": raw_key,
        "name": db_key.name,
        "email": db_key.email,
        "id": str(db_key.id),
        "rate_limit_per_minute": db_key.rate_limit_per_minute,
        "is_admin": db_key.is_admin,
    }


@router.get("/request-logs")
def get_request_logs(
    limit: int = 100,
    offset: int = 0,
    api_key_name: Optional[str] = None,
    email: Optional[str] = None,
    path: Optional[str] = None,
    db: Session = Depends(get_db),
    _: None = Depends(verify_admin_secret),
):
    """Return paginated request logs, newest first. Filter by api_key_name, email, or path prefix."""
    from app.schemas import RequestLog
    q = db.query(RequestLog)
    if api_key_name:
        q = q.filter(RequestLog.api_key_name.ilike(f"%{api_key_name}%"))
    if email:
        q = q.filter(RequestLog.email.ilike(f"%{email}%"))
    if path:
        q = q.filter(RequestLog.path.ilike(f"{path}%"))
    total = q.count()
    rows = q.order_by(RequestLog.created_at.desc()).offset(offset).limit(limit).all()
    return {
        "total": total,
        "limit": limit,
        "offset": offset,
        "logs": [
            {
                "id": r.id,
                "api_key_name": r.api_key_name,
                "email": r.email,
                "method": r.method,
                "path": r.path,
                "query_string": r.query_string,
                "request_body": r.request_body,
                "status_code": r.status_code,
                "response_time_ms": r.response_time_ms,
                "client_ip": r.client_ip,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in rows
        ],
    }


@router.post("/reset")
def reset(
    db: Session = Depends(get_db),
    _: None = Depends(verify_admin_secret),
):
    """Delete all ETF data (holdings, allocations, performance, ETFs) from the database."""
    from app.schemas import ETFIdentity, Holding, Allocation, Performance
    db.query(Holding).delete()
    db.query(Allocation).delete()
    db.query(Performance).delete()
    db.query(ETFIdentity).delete()
    db.commit()
    return {"reset": True, "message": "All ETF data deleted. Run /admin/import-ishares to import real data."}


@router.delete("/etfs/{etf_id}", status_code=204)
def delete_etf(
    etf_id: UUID,
    db: Session = Depends(get_db),
    _: None = Depends(verify_admin_secret),
):
    """Delete a single ETF and all its holdings, allocations and performance data."""
    from app.schemas import ETFIdentity
    from app.services.etf_history import resolve_identity_id
    identity_id = resolve_identity_id(db, str(etf_id))
    identity = db.query(ETFIdentity).filter(ETFIdentity.id == identity_id).first() if identity_id else None
    if not identity:
        raise HTTPException(status_code=404, detail="ETF not found")
    db.delete(identity)
    db.commit()


@router.delete("/etfs", status_code=200)
def delete_etfs(
    etf_ids: List[UUID],
    db: Session = Depends(get_db),
    _: None = Depends(verify_admin_secret),
):
    """Delete multiple ETFs by ID list. Returns count of deleted records."""
    from app.schemas import ETFIdentity
    from app.services.etf_history import resolve_identity_id
    deleted = 0
    for etf_id in etf_ids:
        identity_id = resolve_identity_id(db, str(etf_id))
        identity = db.query(ETFIdentity).filter(ETFIdentity.id == identity_id).first() if identity_id else None
        if identity:
            db.delete(identity)
            deleted += 1
    db.commit()
    return {"deleted": deleted}


@router.delete("/etfs/by-isin/{isin}", status_code=200)
def delete_etf_by_isin(
    isin: str,
    db: Session = Depends(get_db),
    _: None = Depends(verify_admin_secret),
):
    """Delete an ETF by ISIN and all its holdings, allocations, and performance data."""
    from app.schemas import ETFIdentity
    isin_upper = isin.strip().upper()
    identity = db.query(ETFIdentity).filter(ETFIdentity.isin == isin_upper).first()
    if not identity:
        raise HTTPException(status_code=404, detail=f"ETF with ISIN {isin_upper} not found")
    
    # Delete cascades to holdings, allocations, performance via foreign keys
    db.delete(identity)
    db.commit()
    return {"deleted": True, "isin": isin_upper, "message": f"ETF {isin_upper} and all related data removed"}


@router.patch("/etfs/{etf_id}")
def update_etf_metadata(
    etf_id: UUID,
    body: ETFUpdateBody,
    db: Session = Depends(get_db),
    _: None = Depends(verify_admin_secret),
):
    """Update ETF metadata fields. Only provided fields are changed."""
    from decimal import Decimal
    from app.services.etf_history import create_or_get_etf_version, get_etf, get_fund_size_snapshot, upsert_fund_size
    current = get_etf(db, str(etf_id))
    if not current:
        raise HTTPException(status_code=404, detail="ETF not found")
    valid_date = body.valid_date or date_type.today()
    etf, _ = create_or_get_etf_version(db, current.isin, valid_date)
    for field, value in body.dict(exclude_none=True, exclude={"valid_date", "fund_size", "fund_size_currency"}).items():
        if field == "ter" and value is not None:
            setattr(etf, field, Decimal(str(value)))
        elif field == "isin" and value:
            setattr(etf, field, value.strip().upper() or None)
        elif field == "domicile" and value:
            setattr(etf, field, value.strip().upper()[:2])
        elif field == "currency" and value:
            setattr(etf, field, value.strip().upper()[:3])
        else:
            setattr(etf, field, value or None)
    upsert_fund_size(db, etf.identity_id, body.fund_size, valid_date, body.fund_size_currency)
    fund_size = get_fund_size_snapshot(db, etf.identity_id, valid_date)
    db.commit()
    db.refresh(etf)
    return {
        "id": str(etf.identity_id), "valid_date": etf.valid_date.isoformat(), "name": etf.name,
        "isin": etf.isin, "ter": float(etf.ter) if etf.ter else None,
        "currency": etf.currency, "provider": etf.provider,
        "domicile": etf.domicile, "fund_size": fund_size.fund_size if fund_size else None,
        "fund_size_currency": (fund_size.currency or etf.currency) if fund_size else None,
        "benchmark": etf.benchmark, "dividend_policy": etf.dividend_policy,
        "replication_method": etf.replication_method,
    }


@router.get("/funds")
def list_etf_funds(
    db: Session = Depends(get_db),
    _: None = Depends(verify_admin_secret),
):
    from app.schemas import ETFIdentity, ETFFund, ETFShareClass

    funds = db.query(ETFFund).order_by(ETFFund.name, ETFFund.id).all()
    result = []
    for fund in funds:
        classes = db.query(ETFShareClass).filter_by(fund_id=fund.id).all()
        identities = db.query(ETFIdentity).filter(
            ETFIdentity.id.in_([item.identity_id for item in classes])
        ).all() if classes else []
        result.append({
            "id": str(fund.id),
            "name": fund.name,
            "provider": fund.provider,
            "base_currency": fund.base_currency,
            "share_classes_complete": fund.share_classes_complete,
            "share_class_isins": sorted(identity.isin for identity in identities),
        })
    return result


@router.patch("/funds/{fund_id}")
def update_etf_fund(
    fund_id: UUID,
    body: ETFFundUpdateBody,
    db: Session = Depends(get_db),
    _: None = Depends(verify_admin_secret),
):
    from app.schemas import ETFFund

    fund = db.query(ETFFund).filter_by(id=fund_id).first()
    if fund is None:
        raise HTTPException(status_code=404, detail="Fund not found")
    if body.name is not None:
        fund.name = body.name.strip()[:255]
    if body.base_currency is not None:
        fund.base_currency = body.base_currency.strip().upper()[:3] or None
    if body.share_classes_complete is not None:
        fund.share_classes_complete = body.share_classes_complete
    db.commit()
    return {
        "id": str(fund.id),
        "name": fund.name,
        "base_currency": fund.base_currency,
        "share_classes_complete": fund.share_classes_complete,
    }


@router.patch("/share-classes/{isin}")
def update_share_class_mapping(
    isin: str,
    body: ETFShareClassUpdateBody,
    db: Session = Depends(get_db),
    _: None = Depends(verify_admin_secret),
):
    from app.services.etf_history import assign_share_class_to_fund, resolve_identity_id

    identity_id = resolve_identity_id(db, isin)
    if identity_id is None:
        raise HTTPException(status_code=404, detail=f"Share class {isin.upper()} not found")
    try:
        share_class = assign_share_class_to_fund(
            db, identity_id, body.fund_id,
            currency=body.currency,
            dividend_policy=body.dividend_policy,
            hedged=body.hedged,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    db.commit()
    return {
        "isin": isin.strip().upper(),
        "fund_id": str(share_class.fund_id),
        "currency": share_class.currency,
        "dividend_policy": share_class.dividend_policy,
        "hedged": share_class.hedged,
    }


def _holding_dict(h) -> dict:
    return {
        "id": str(h.id), "etf_id": str(h.etf_id), "date": h.date.isoformat(),
        "instrument_isin": h.instrument_isin, "instrument_name": h.instrument_name,
        "weight": float(h.weight), "sector": h.sector, "country": h.country,
        "created_at": h.created_at.isoformat() if h.created_at else None,
    }


@router.patch("/etfs/{etf_id}/holdings/{holding_id}")
def update_holding(
    etf_id: UUID,
    holding_id: UUID,
    body: HoldingUpdateBody,
    db: Session = Depends(get_db),
    _: None = Depends(verify_admin_secret),
):
    """Update a single holding row."""
    from decimal import Decimal
    from app.schemas import Holding
    h = db.query(Holding).filter(Holding.id == holding_id, Holding.etf_id == etf_id).first()
    if not h:
        raise HTTPException(status_code=404, detail="Holding not found")
    for field, value in body.dict(exclude_none=True).items():
        if field == "weight":
            setattr(h, field, Decimal(str(value)))
        elif field in ("country", "instrument_isin"):
            setattr(h, field, (value or "").strip().upper())
        else:
            setattr(h, field, value)
    db.commit()
    db.refresh(h)
    return _holding_dict(h)


@router.delete("/etfs/{etf_id}/holdings/{holding_id}", status_code=204)
def delete_holding(
    etf_id: UUID,
    holding_id: UUID,
    db: Session = Depends(get_db),
    _: None = Depends(verify_admin_secret),
):
    """Delete a single holding row."""
    from app.schemas import Holding
    h = db.query(Holding).filter(Holding.id == holding_id, Holding.etf_id == etf_id).first()
    if not h:
        raise HTTPException(status_code=404, detail="Holding not found")
    db.delete(h)
    db.commit()


@router.post("/etfs/{etf_id}/holdings", status_code=201)
def add_holding(
    etf_id: UUID,
    body: HoldingCreateBody,
    db: Session = Depends(get_db),
    _: None = Depends(verify_admin_secret),
):
    """Add a new holding row to an ETF."""
    from decimal import Decimal
    from app.api.utils import resolve_etf
    from app.schemas import Holding
    etf = resolve_etf(db, str(etf_id), body.date)
    if not etf:
        raise HTTPException(status_code=404, detail="ETF not found")
    h = Holding(
        etf_id=etf.identity_id,
        date=body.date or date_type.today(),
        instrument_isin=(body.instrument_isin or "").strip().upper()[:12],
        instrument_name=(body.instrument_name or "")[:255],
        weight=Decimal(str(body.weight)),
        sector=body.sector or None,
        country=(body.country or "").strip().upper()[:2] or None,
    )
    db.add(h)
    db.commit()
    db.refresh(h)
    return _holding_dict(h)


# ───────────────────────────────────────────────────────────────────────────
# ETF Import from Factsheet PDF
# ───────────────────────────────────────────────────────────────────────────

@router.post("/etf/upload-factsheet")
async def upload_factsheet(
    file: UploadFile = File(...),
):
    """Upload an ETF factsheet PDF for data extraction."""
    import logging
    logger = logging.getLogger(__name__)
    
    try:
        from app.services.pdf_extraction import PDFExtractionService
        
        if not file.filename.endswith('.pdf'):
            return {"status": "error", "message": "Only PDF files are supported"}
        
        pdf_bytes = await file.read()
        result = PDFExtractionService.extract_from_pdf(pdf_bytes)
        return result
    except Exception as e:
        logger.exception(f"PDF upload error: {str(e)}")
        return {
            "status": "error",
            "message": f"Failed to process PDF: {str(e)}",
            "error_type": type(e).__name__
        }


class ETFImportRequest(BaseModel):
    metadata: dict  # Must include 'isin' as the ETF identity key
    holdings: List[dict]
    date: Optional[date_type] = None
    valid_date: Optional[date_type] = None
    eodhd_symbol: Optional[str] = None  # Optional: for fetching historical prices


# ───────────────────────────────────────────────────────────────────────────
# Provider Metadata Import (UBS / iShares Excel exports)
# ───────────────────────────────────────────────────────────────────────────

_PROVIDER_FILES = {
    "ubs": ("UBS ETF Product Overview CH EN.xlsx",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
    "ishares": ("iShares-Switzerland.xls", "application/vnd.ms-excel"),
}


@router.get("/provider-metadata/{provider}-file")
def download_provider_file(provider: str, _: None = Depends(verify_admin_secret)):
    """Download the current UBS/iShares Excel export committed in the repo, for inspection."""
    entry = _PROVIDER_FILES.get(provider)
    if not entry:
        raise HTTPException(status_code=404, detail="Unknown provider (use 'ubs' or 'ishares')")
    filename, media_type = entry
    path = _BACKEND_ROOT / filename
    if not path.exists():
        raise HTTPException(status_code=404, detail=f"{filename} not found on server")
    return FileResponse(path, filename=filename, media_type=media_type)


@router.post("/import-provider-metadata")
async def import_provider_metadata_endpoint(
    ubs_file: Optional[UploadFile] = File(None),
    ishares_file: Optional[UploadFile] = File(None),
    db: Session = Depends(get_db),
    _: None = Depends(verify_admin_secret),
):
    """
    Upload UBS and/or iShares provider metadata Excel exports and import them.
    Upserts ETF rows by ISIN: existing fields are only filled in when currently
    empty (never overwritten); conflicts are reported in `log`, not silently applied.
    """
    import io
    from import_provider_metadata import parse_ubs, parse_ishares, upsert

    if not ubs_file and not ishares_file:
        raise HTTPException(status_code=422, detail="Provide at least one of ubs_file / ishares_file")

    response: dict = {}

    if ubs_file:
        try:
            content = await ubs_file.read()
            rows = parse_ubs(io.BytesIO(content))
            response["ubs"] = upsert(db, rows, "UBS")
        except Exception as exc:
            response["ubs"] = {"error": str(exc)}

    if ishares_file:
        try:
            content = await ishares_file.read()
            rows = parse_ishares(io.BytesIO(content))
            response["ishares"] = upsert(db, rows, "iShares")
        except Exception as exc:
            response["ishares"] = {"error": str(exc)}

    return response


@router.post("/etf/import-data")
async def import_etf_data(
    request: ETFImportRequest,
    db: Session = Depends(get_db),
    _: None = Depends(verify_admin_secret),
):
    """Import extracted ETF data into the database.
    
    If eodhd_symbol is provided, also fetches historical prices from EODHD.
    """
    from decimal import Decimal
    from app.schemas import ETF, Holding, Allocation
    from datetime import date as date_type
    from app.services.etf_import_service import upsert_eodhd_prices, _eodhd_token, _fetch_eodhd_currency
    from app.services.etf_history import create_or_get_etf_version, upsert_fund_size
    
    isin = (request.metadata.get('isin') or '').strip().upper()
    
    if not isin:
        raise HTTPException(status_code=400, detail="ISIN is required in metadata")
    
    holding_date = request.date or date_type.today()
    valid_date = request.valid_date or holding_date
    
    try:
        domicile = request.metadata.get('domicile')
        etf, created = create_or_get_etf_version(db, isin, valid_date, {
            "name": request.metadata.get('name', isin),
            "provider": request.metadata.get('provider'),
            "domicile": domicile.strip().upper()[:2] if domicile else None,
            "ter": Decimal(str(request.metadata.get('ter', 0))) if request.metadata.get('ter') else None,
            "benchmark": request.metadata.get('benchmark'),
            "currency": request.metadata.get('currency', 'USD'),
            "replication_method": request.metadata.get('replication_method'),
            "dividend_policy": request.metadata.get('dividend_policy'),
        })
        if not created:
            raise HTTPException(status_code=409, detail=f"ETF {isin} already has a metadata version for {valid_date}")
        upsert_fund_size(
            db,
            etf.identity_id,
            request.metadata.get('fund_size'),
            valid_date,
            request.metadata.get('fund_size_currency'),
        )
        db.flush()

        # Add holdings to the selected ETF identity
        for holding_data in request.holdings:
            holding = Holding(
                etf_id=etf.identity_id,
                date=holding_date,
                instrument_isin=(holding_data.get('instrument_isin') or '').strip().upper()[:12] or None,
                instrument_name=(holding_data.get('instrument_name') or '')[:255],
                weight=Decimal(str(holding_data.get('weight', 0))),
                sector=holding_data.get('sector'),
                country=(holding_data.get('country') or '').strip().upper()[:2] or None,
            )
            db.add(holding)
        
        db.flush()  # Flush holdings before creating allocations
        
        # Create allocations from holdings (for donut charts)
        holdings = db.query(Holding).filter(Holding.etf_id == etf.identity_id, Holding.date == holding_date).all()
        total_weight = sum(float(h.weight) for h in holdings if h.weight)
        
        # Country allocations
        country_totals = {}
        for holding in holdings:
            if holding.country and holding.weight:
                country_totals[holding.country] = country_totals.get(holding.country, 0.0) + float(holding.weight)
        
        for country, weight in country_totals.items():
            if weight > 0:
                pct = round(weight / total_weight * 100, 4) if total_weight > 0 else 0
                db.add(Allocation(etf_id=etf.identity_id, date=holding_date, type="country", bucket=country, weight=pct))
        
        # Sector allocations
        sector_totals = {}
        for holding in holdings:
            if holding.sector and holding.weight:
                sector_totals[holding.sector] = sector_totals.get(holding.sector, 0.0) + float(holding.weight)
        
        for sector, weight in sector_totals.items():
            if weight > 0:
                pct = round(weight / total_weight * 100, 4) if total_weight > 0 else 0
                db.add(Allocation(etf_id=etf.identity_id, date=holding_date, type="sector", bucket=sector, weight=pct))
        
        # Currency allocations — derived from holding country codes
        _COUNTRY_CURRENCY = {
            'DE': 'EUR', 'FR': 'EUR', 'IT': 'EUR', 'ES': 'EUR', 'NL': 'EUR',
            'BE': 'EUR', 'FI': 'EUR', 'AT': 'EUR', 'IE': 'EUR', 'PT': 'EUR',
            'GR': 'EUR', 'SK': 'EUR', 'SI': 'EUR', 'LU': 'EUR', 'EE': 'EUR',
            'LV': 'EUR', 'LT': 'EUR', 'MT': 'EUR', 'CY': 'EUR',
            'GB': 'GBP', 'CH': 'CHF', 'US': 'USD', 'CA': 'CAD',
            'JP': 'JPY', 'AU': 'AUD', 'NZ': 'NZD', 'SE': 'SEK',
            'DK': 'DKK', 'NO': 'NOK', 'HK': 'HKD', 'CN': 'CNY',
            'KR': 'KRW', 'TW': 'TWD', 'SG': 'SGD', 'IN': 'INR',
            'BR': 'BRL', 'MX': 'MXN', 'ZA': 'ZAR', 'PL': 'PLN',
            'HU': 'HUF', 'CZ': 'CZK', 'IL': 'ILS', 'TH': 'THB',
        }
        currency_totals = {}
        for holding in holdings:
            if holding.country and holding.weight:
                currency = _COUNTRY_CURRENCY.get(holding.country.upper(), 'Other')
                currency_totals[currency] = currency_totals.get(currency, 0.0) + float(holding.weight)
        
        for currency, weight in currency_totals.items():
            if weight > 0:
                pct = round(weight / total_weight * 100, 4) if total_weight > 0 else 0
                db.add(Allocation(etf_id=etf.identity_id, date=holding_date, type="currency", bucket=currency, weight=pct))
        
        db.commit()
        db.refresh(etf)
        
        # Fetch prices: try EODHD first (if symbol provided), then fall back to yfinance
        price_count = 0
        price_source = None
        price_error = None
        
        if request.eodhd_symbol:
            # Try EODHD first
            try:
                token = _eodhd_token()
                if not token:
                    price_error = "EODHD_TOKEN not set, trying yfinance..."
                else:
                    # Detect currency for this specific listing
                    actual_currency = _fetch_eodhd_currency(request.eodhd_symbol, token, []) or etf.currency or "USD"
                    price_count = upsert_eodhd_prices(
                        etf_id=etf.identity_id,
                        eodhd_symbol=request.eodhd_symbol.strip().upper(),
                        token=token,
                        db=db,
                        from_date="2000-01-01",
                        currency=actual_currency,
                    )
                    db.commit()
                    price_source = "EODHD"
            except Exception as e:
                price_error = f"EODHD failed ({str(e)}), trying yfinance..."
        
        # Fall back to yfinance if EODHD not used or failed
        if price_count == 0:
            try:
                from app.services.price_fetcher_yfinance import fetch_prices_yfinance
                result = fetch_prices_yfinance(
                    etf_id=etf.identity_id,
                    isin=etf.isin,
                    etf_name=etf.name,
                    db=db,
                    from_date="2000-01-01",
                )
                if result["success"]:
                    price_count = result["price_count"]
                    price_source = f"yfinance ({result['ticker']})"
                    price_error = None
                    # Correct the ETF currency from the actual trading currency
                    if result.get("currency") and result["currency"] != etf.currency:
                        print(f"Updating ETF currency: {etf.currency} -> {result['currency']}")
                        etf.currency = result["currency"]
                        db.commit()
                else:
                    if not price_error:
                        price_error = result["message"]
                    else:
                        price_error += f"; yfinance: {result['message']}"
            except Exception as e:
                if not price_error:
                    price_error = f"yfinance error: {str(e)}"
                else:
                    price_error += f"; yfinance error: {str(e)}"
        
        return {
            "status": "success",
            "etf": {
                "id": str(etf.identity_id),
                "valid_date": etf.valid_date.isoformat(),
                "isin": etf.isin,
                "name": etf.name,
                "provider": etf.provider,
                "holdings_count": len(request.holdings),
                "price_count": price_count,
                "price_source": price_source,
                "price_error": price_error,
            }
        }
    except HTTPException:
        db.rollback()
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=400, detail=f"Failed to import ETF: {str(e)}")


# ── Settings Management ────────────────────────────────────────────────────────

class SettingsUpdateBody(BaseModel):
    contact_email: Optional[str] = None


@router.get("/settings")
def get_settings(
    db: Session = Depends(get_db),
    _: None = Depends(verify_admin_secret),
):
    """Retrieve all application settings."""
    from app.schemas import Settings
    
    settings = db.query(Settings).all()
    result = {}
    for setting in settings:
        result[setting.key] = setting.value
    
    # Ensure contact_email has a default
    if "contact_email" not in result:
        result["contact_email"] = "stefan.heinecke1@gmail.com"
    
    return result


@router.patch("/settings")
def update_settings(
    body: SettingsUpdateBody,
    db: Session = Depends(get_db),
    _: None = Depends(verify_admin_secret),
):
    """Update application settings."""
    from app.schemas import Settings
    from datetime import datetime
    
    updated = {}
    
    if body.contact_email is not None:
        # Validate email format
        if not body.contact_email or "@" not in body.contact_email:
            raise HTTPException(status_code=422, detail="Invalid email address")
        
        setting = db.query(Settings).filter(Settings.key == "contact_email").first()
        if not setting:
            setting = Settings(key="contact_email", value=body.contact_email)
            db.add(setting)
        else:
            setting.value = body.contact_email
            setting.updated_at = datetime.utcnow()
        db.commit()
        updated["contact_email"] = body.contact_email
    
    return {"updated": updated, "message": "Settings updated successfully"}


@router.get("/contact-messages")
def get_contact_messages(
    db: Session = Depends(get_db),
    _: None = Depends(verify_admin_secret),
    limit: int = 50,
    offset: int = 0,
):
    """Retrieve contact form submissions."""
    from app.schemas import ContactMessage
    
    messages = db.query(ContactMessage).order_by(
        ContactMessage.created_at.desc()
    ).limit(limit).offset(offset).all()
    
    total = db.query(ContactMessage).count()
    
    return {
        "total": total,
        "limit": limit,
        "offset": offset,
        "messages": [
            {
                "id": str(m.id),
                "name": m.name,
                "email": m.email,
                "message": m.message,
                "created_at": m.created_at.isoformat() if m.created_at else None,
            }
            for m in messages
        ]
    }
