"""Real services and SQL queries against isolated in-memory SQLite, never the live DB."""
import asyncio
from datetime import date, datetime, timedelta
import html
import importlib
import json
import math
import os
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from app.schemas import (
    ETFIdentity, ETFIdentifier, ETFFund, ETFFundVersion, ETFShareClass,
    ETFShareClassVersion, FundSizeSnapshot, FXRate, Holding,
    Allocation, Performance, ETFScore, ShareClassSnapshot,
)
from app.models import ETFResponse, ExposureRequest
from app.services.asset_classes import normalize_asset_class, normalize_isin, normalize_bucket
from app.services.analytics_service import AnalyticsService, _allocation_snapshot, _holdings_snapshot
from app.services.scoring_service import _compute_raw_metrics, compute_trueetf_scores, compute_portfolio_score
from app.services.etf_history import (
    aggregate_complete_funds,
    assign_share_class_to_fund,
    create_or_get_etf_version,
    ensure_share_class,
    get_etf,
    get_fund_size,
    upsert_fund_size,
    upsert_share_class_snapshot,
)
from app.services.performance_calculator import calculate_monthly_flows, calculate_monthly_fund_flows
from app.load_script import load_fund_size_snapshots
from app.api.routes.etfs import list_etfs
from astra.smi_reconstruction import fetch_ishares_fund_size

DAY = date(2026, 9, 8)
APPLE, MICROSOFT, NVIDIA = "US0378331005", "US5949181045", "US67066G1040"


class AssetResponseTests(unittest.TestCase):
    def test_aliases_and_computed_response_from_orm(self):
        cases = [(None, "Unknown", False), ("mystery", "Unknown", False),
                 (" Aktien ", "Equities", True), ("Fixed Income", "Bonds", False),
                 ("Obligationen", "Bonds", False), ("Listed Real Estate", "Real Estate", True),
                 ("Precious Metals", "Commodities", False), ("Geldmarkt", "Money Market", False),
                 ("multi asset", "Multi-Asset", False), ("Crypto", "Digital Assets", False)]
        for raw, category, supported in cases:
            with self.subTest(raw=raw):
                etf = SimpleNamespace(
                    id=uuid4(), isin="IE00B4L5Y983", name="Test", asset_class=raw,
                    valid_date=DAY, created_at=datetime.now(), updated_at=datetime.now(),
                )
                result = ETFResponse.model_validate(etf).model_dump(mode="json")
                self.assertEqual(result["asset_class"], category)
                self.assertEqual(result["equity_analytics_supported"], supported)
                self.assertEqual(etf.asset_class, raw)  # No ORM mutation / DB write.
        self.assertEqual(normalize_asset_class("private property"), "Unknown")

    def test_missing_asset_class_and_forged_flag(self):
        response = ETFResponse(id=uuid4(), isin="IE00B4L5Y983", name="Test",
                               created_at=datetime.now(), updated_at=datetime.now(),
                               equity_analytics_supported=True)
        self.assertFalse(response.model_dump()["equity_analytics_supported"])

    def test_identifiers_and_classifications_are_conservative(self):
        self.assertEqual(normalize_isin(" us0378331005 "), APPLE)
        for bad in (None, "", "US0378331004", "APPLE", "US000000000X"):
            self.assertIsNone(normalize_isin(bad))
        for label in (None, "Unknown", "Other", "unclassified", "ZZ"):
            self.assertIsNone(normalize_bucket(label, "country"))
            self.assertIsNone(normalize_bucket(label, "sector"))
        self.assertEqual(normalize_bucket("UK", "country"), "GB")
        self.assertEqual(normalize_bucket("Switzerland", "country"), "CH")
        self.assertEqual(normalize_bucket("healthcare", "sector"), "Health Care")


class CapitalFlowCalculatorTests(unittest.TestCase):
    def test_monthly_flow_subtracts_price_return_and_marks_outflow(self):
        sizes = [
            {"date": date(2026, 1, 1), "fund_size": 100},
            {"date": date(2026, 2, 1), "fund_size": 103},
            {"date": date(2026, 3, 1), "fund_size": 102},
        ]
        prices = [
            {"date": date(2026, 1, 1), "close_price": 100},
            {"date": date(2026, 2, 1), "close_price": 101},
            {"date": date(2026, 3, 1), "close_price": 104},
        ]

        points = calculate_monthly_flows(sizes, prices, months=12, as_of=date(2026, 3, 1))

        self.assertEqual(points[0]["flow_pct"], 2.0)
        self.assertEqual(points[0]["direction"], "inflow")
        self.assertEqual(points[1]["direction"], "outflow")
        self.assertLess(points[1]["flow_pct"], 0)

    def test_uses_previous_available_aum_snapshot_when_month_is_missing(self):
        sizes = [
            {"date": date(2025, 12, 1), "fund_size": 100},
            {"date": date(2026, 2, 1), "fund_size": 103},
        ]
        prices = [
            {"date": date(2025, 12, 1), "close_price": 100},
            {"date": date(2026, 2, 1), "close_price": 101},
        ]

        points = calculate_monthly_flows(sizes, prices, months=12, as_of=date(2026, 2, 1))
        self.assertEqual(len(points), 1)
        self.assertEqual(points[0]["period_start"], "2025-12-01")
        self.assertEqual(points[0]["period_days"], 62)

    def test_uses_latest_aum_snapshot_per_month(self):
        sizes = [
            {"date": date(2025, 12, 31), "fund_size": 100},
            {"date": date(2026, 1, 1), "fund_size": 101},
            {"date": date(2026, 1, 20), "fund_size": 102},
            {"date": date(2026, 2, 1), "fund_size": 104},
        ]
        prices = [
            {"date": date(2025, 12, 31), "close_price": 100},
            {"date": date(2026, 1, 1), "close_price": 100},
            {"date": date(2026, 1, 20), "close_price": 101},
            {"date": date(2026, 2, 1), "close_price": 102},
        ]

        points = calculate_monthly_flows(sizes, prices, months=12, as_of=date(2026, 2, 1))

        self.assertEqual([point["date"] for point in points], ["2026-01-20", "2026-02-01"])

    def test_fund_flows_aggregate_share_classes_after_fx_conversion(self):
        prior_date = date(2026, 10, 1)
        current_date = date(2026, 12, 16)
        fund_sizes = [{"date": prior_date, "fund_size": 1000}, {"date": current_date, "fund_size": 1050}]
        classes = [
            {"currency": "GBP", "snapshots": [
                {"date": prior_date, "currency": "GBP", "net_assets": 500, "nav": 10},
                {"date": current_date, "currency": "GBP", "net_assets": 550, "nav": 11},
            ]},
            {"currency": "USD", "snapshots": [
                {"date": prior_date, "currency": "USD", "net_assets": 625, "nav": 25},
                {"date": current_date, "currency": "USD", "net_assets": 625, "nav": 25},
            ]},
        ]
        points = calculate_monthly_fund_flows(
            fund_sizes,
            classes,
            lambda currency, day: 0.8 if currency == "USD" else 1.0,
            months=12,
            as_of=current_date,
        )
        self.assertEqual(len(points), 1)
        self.assertEqual(points[0]["aum_growth_pct"], 5.0)
        self.assertEqual(points[0]["price_return_pct"], 5.0)
        self.assertEqual(points[0]["flow_pct"], 0.0)
        self.assertEqual(points[0]["share_classes_used"], 2)


class ISharesFundSizeTests(unittest.TestCase):
    @patch("astra.smi_reconstruction.download_provider")
    def test_reads_raw_fund_level_assets_not_rounded_display_millions(self, download):
        facts = {
            "componentId": "keyFundFacts",
            "containersByNameMap": {
                "default": {
                    "dataPointsByNameMap": {
                        "isin": {"value": "IE000SNWS0L0"},
                        "totalNetAssetsFundLevel": {
                            "label": "Net Assets of Fund",
                            "value": 3_010_819_985.24,
                            "formattedValue": "3,010 M",
                            "asOfDate": 20261215,
                            "prefix": "USD",
                        },
                        "sharesOutstanding": {
                            "value": 75_717_900,
                            "asOfDate": 20261215,
                        },
                    },
                },
            },
        }
        performance = {
            "componentId": "performance",
            "containersByNameMap": {
                "chart": {
                    "dataPointsByNameMap": {
                        "navData": {
                            "asOfDate": [20261214, 20261215],
                            "formattedValue": ["11.66", "11.52"],
                        },
                    },
                },
            },
        }
        html_content = (
            '<walrus-render-on-client componentprops="'
            + html.escape(json.dumps(facts), quote=True)
            + '"></walrus-render-on-client>'
            + '<walrus-render-on-client componentprops="'
            + html.escape(json.dumps(performance), quote=True)
            + '"></walrus-render-on-client>'
        )
        download.return_value = html_content.encode()

        result = fetch_ishares_fund_size(
            "IE000SNWS0L0",
            product_url="https://www.ishares.com/uk/individual/en/products/345063",
        )

        self.assertEqual(result["fund_size"], 3_010_819_985)
        self.assertEqual(result["currency"], "USD")
        self.assertEqual(result["as_of"], "2026-12-15")
        self.assertEqual(result["shares_outstanding"], 75_717_900)
        self.assertEqual(result["nav"], 11.52)


class AnalyticsDatabaseTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite+pysqlite:///:memory:")
        for model in (
            ETFIdentity, ETFIdentifier, ETFFund, ETFFundVersion, ETFShareClass,
            ETFShareClassVersion, ShareClassSnapshot, FundSizeSnapshot, FXRate,
            Holding, Allocation, Performance, ETFScore,
        ):
            model.__table__.create(self.engine)
        self.db = Session(self.engine)
        self.addCleanup(self.engine.dispose)
        self.addCleanup(self.db.close)

    def fund(self, asset="Equities", provider="Test", currency="USD"):
        isin = f"IE{uuid4().hex[:10].upper()}"
        record, _ = create_or_get_etf_version(
            self.db,
            isin,
            DAY,
            {
                "name": "Fund",
                "provider": provider,
                "asset_class": asset,
                "ter": 0.1,
                "currency": currency,
                "fund_currency": currency,
            },
        )
        return record

    def set_metadata(self, etf, **values):
        record, _ = create_or_get_etf_version(self.db, etf.isin, DAY, values)
        return record

    def test_metadata_and_fund_size_are_selected_as_of_date(self):
        isin = "IE00B4L5Y983"
        prior_date = DAY - timedelta(days=30)
        prior, created = create_or_get_etf_version(self.db, isin, prior_date, {"name": "Prior"})
        self.assertTrue(created)
        current, created = create_or_get_etf_version(self.db, isin, DAY, {"name": "Current"})
        self.assertFalse(created)
        self.assertEqual(prior.identity_id, current.identity_id)
        self.assertEqual(get_etf(self.db, isin, prior_date).name, "Prior")
        self.assertEqual(get_etf(self.db, isin, DAY).name, "Current")
        self.assertEqual(get_etf(self.db, isin, DAY - timedelta(days=1)).name, "Prior")

        upsert_fund_size(self.db, current.identity_id, 100, prior_date, "USD")
        upsert_fund_size(self.db, current.identity_id, 200, DAY, "USD")
        self.db.flush()
        self.assertEqual(get_fund_size(self.db, current.identity_id, prior_date), 100)
        self.assertEqual(get_fund_size(self.db, current.identity_id, DAY - timedelta(days=1)), 100)
        self.assertEqual(get_fund_size(self.db, current.identity_id, DAY), 200)

    def test_list_etfs_batches_snapshots_and_respects_as_of_date(self):
        etf = self.fund()
        upsert_fund_size(self.db, etf.identity_id, 100, DAY - timedelta(days=1), "USD")
        upsert_fund_size(self.db, etf.identity_id, 200, DAY + timedelta(days=1), "USD")
        upsert_share_class_snapshot(
            self.db, etf.identity_id, DAY - timedelta(days=1), "USD", 10, 1.25, 100
        )
        upsert_share_class_snapshot(
            self.db, etf.identity_id, DAY + timedelta(days=1), "USD", 20, 1.5, 200
        )
        self.db.flush()

        results = asyncio.run(list_etfs(skip=0, limit=50, valid_date=DAY, db=self.db))

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].fund_size, 100)
        self.assertEqual(results[0].shares_outstanding, 10)
        self.assertEqual(results[0].nav, 1.25)

    def test_ai_explainer_maps_provider_errors_to_actionable_runtime_error(self):
        import app.services.etf_explainer as explainer

        class FakeAuthenticationError(Exception):
            pass

        class FakeOpenAI:
            def __init__(self, **kwargs):
                self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

            def create(self, **kwargs):
                raise FakeAuthenticationError("invalid key")

        openai_module = ModuleType("openai")
        openai_module.OpenAI = FakeOpenAI
        openai_module.OpenAIError = Exception
        openai_module.AuthenticationError = FakeAuthenticationError
        openai_module.RateLimitError = type("FakeRateLimitError", (Exception,), {})
        openai_module.APIConnectionError = type("FakeConnectionError", (Exception,), {})
        openai_module.APITimeoutError = type("FakeTimeoutError", (Exception,), {})
        etf = SimpleNamespace(identity_id=uuid4())

        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}), \
                patch.dict(sys.modules, {"openai": openai_module}), \
                patch.object(explainer, "_load_cached", return_value=None), \
                patch.object(explainer, "build_etf_context", return_value="ETF facts"):
            with self.assertRaisesRegex(RuntimeError, "rejected OPENAI_API_KEY"):
                explainer.generate_etf_explanation(self.db, etf)

    def test_load_script_imports_ishares_net_assets_idempotently(self):
        first_fund = self.fund(provider="iShares", currency="GBP")
        self.fund(provider="Vanguard", currency="USD")
        source_date = date(2026, 12, 15)
        fetcher = lambda isin: {
            "fund_size": 3_010_819_985,
            "currency": "USD",
            "shares_outstanding": 250_000_000,
            "nav": 12.04,
            "as_of": source_date.isoformat(),
        }

        first_run = load_fund_size_snapshots(self.db, date(2026, 12, 16), fetcher)
        second_run = load_fund_size_snapshots(self.db, date(2026, 12, 16), fetcher)

        self.assertEqual(first_run["etfs_considered"], 1)
        self.assertEqual(first_run["etfs_imported"], 1)
        self.assertEqual(first_run["records_created"], 1)
        self.assertEqual(second_run["records_created"], 0)
        self.assertEqual(second_run["records_updated"], 1)
        rows = self.db.query(FundSizeSnapshot).filter_by(valid_date=source_date).all()
        self.assertEqual(len(rows), 1)
        share_class = self.db.query(ETFShareClass).filter_by(identity_id=first_fund.identity_id).one()
        self.assertEqual(rows[0].fund_id, share_class.fund_id)
        self.assertEqual(rows[0].fund_size, 3_010_819_985)
        self.assertEqual(rows[0].currency, "USD")
        class_snapshot = self.db.query(ShareClassSnapshot).filter_by(
            share_class_id=first_fund.identity_id,
            valid_date=source_date,
        ).one()
        self.assertEqual(class_snapshot.shares_outstanding, 250_000_000)
        self.assertEqual(float(class_snapshot.nav), 12.04)
        self.assertIsNone(class_snapshot.net_assets)

    def test_scoring_converts_fund_size_using_snapshot_currency(self):
        fund = self.fund(currency="GBP")
        upsert_fund_size(self.db, fund.identity_id, 3_010_819_985, DAY, currency="USD")
        with patch("app.services.scoring_service.get_latest_rate", return_value=1.0) as get_rate:
            metrics = _compute_raw_metrics(self.db, fund, DAY)
        get_rate.assert_called_once_with(self.db, "USD")
        self.assertEqual(metrics["fund_size_usd"], 3_010_819_985)

    def test_complete_fund_aggregates_mapped_share_classes_in_base_currency(self):
        usd_class = self.fund(currency="USD")
        gbp_class = self.fund(currency="GBP")
        usd_mapping = ensure_share_class(self.db, usd_class.identity_id, DAY, fund_currency="USD")
        ensure_share_class(self.db, gbp_class.identity_id, DAY, fund_currency="GBP")
        fund = self.db.query(ETFFund).filter_by(id=usd_mapping.fund_id).one()
        fund.share_classes_complete = True
        assign_share_class_to_fund(self.db, gbp_class.identity_id, fund.id)
        self.set_metadata(usd_class, fund_currency="GBP")
        self.db.add(FXRate(date=DAY, source_currency="GBP", target_currency="USD", rate=0.8))
        upsert_share_class_snapshot(self.db, usd_class.identity_id, DAY, "USD", 10, 10.0, 100.0)
        upsert_share_class_snapshot(self.db, gbp_class.identity_id, DAY, "GBP", 8, 10.0, 80.0)
        self.db.flush()

        updated = aggregate_complete_funds(self.db, DAY)
        snapshot = self.db.query(FundSizeSnapshot).filter_by(fund_id=fund.id, valid_date=DAY).one()

        self.assertEqual(updated, [fund.id])
        self.assertEqual(snapshot.fund_size, 205)
        self.assertEqual(snapshot.currency, "GBP")

    def test_flows_endpoint_returns_identity_scoped_points(self):
        with patch.dict(sys.modules, {"app.db.database": SimpleNamespace(get_db=lambda: None)}):
            routes = importlib.import_module("app.api.routes.etfs")
        fund = self.fund()
        prior_date = date(2026, 10, 1)
        current_date = date(2026, 12, 16)
        self.db.add_all([
            Performance(etf_id=fund.identity_id, date=prior_date, close_price=100),
            Performance(etf_id=fund.identity_id, date=current_date, close_price=101),
        ])
        upsert_fund_size(self.db, fund.identity_id, 100, prior_date, "USD")
        upsert_fund_size(self.db, fund.identity_id, 103, current_date, "USD")
        self.db.flush()

        with patch.object(routes, "resolve_etf", return_value=fund):
            result = asyncio.run(routes.get_etf_flows(
                str(fund.identity_id), months=12, db=self.db, api_key=None,
            ))

        self.assertEqual(result["etf_id"], str(fund.identity_id))
        self.assertEqual(len(result["points"]), 1)
        self.assertEqual(result["points"][0]["period_start"], "2026-10-01")
        self.assertEqual(result["points"][0]["date"], "2026-12-16")
        self.assertEqual(result["points"][0]["flow_pct"], 2.0)
        self.assertEqual(result["points"][0]["direction"], "inflow")

    def test_flows_endpoint_converts_aum_snapshots_to_etf_currency(self):
        with patch.dict(sys.modules, {"app.db.database": SimpleNamespace(get_db=lambda: None)}):
            routes = importlib.import_module("app.api.routes.etfs")
        fund = self.fund(currency="GBP")
        prior_date = date(2026, 10, 1)
        current_date = date(2026, 12, 16)
        self.db.add_all([
            FXRate(date=prior_date, source_currency="GBP", target_currency="USD", rate=0.8),
            Performance(etf_id=fund.identity_id, date=prior_date, close_price=100),
            Performance(etf_id=fund.identity_id, date=current_date, close_price=100),
        ])
        upsert_fund_size(self.db, fund.identity_id, 100, prior_date, "USD")
        upsert_fund_size(self.db, fund.identity_id, 120, current_date, "GBP")
        self.db.flush()

        with patch.object(routes, "resolve_etf", return_value=fund):
            result = asyncio.run(routes.get_etf_flows(
                str(fund.identity_id), months=12, db=self.db, api_key=None,
            ))

        self.assertEqual(result["currency"], "GBP")
        self.assertEqual(len(result["points"]), 1)
        self.assertEqual(result["points"][0]["aum_growth_pct"], -4.0)
        self.assertEqual(result["points"][0]["flow_pct"], -4.0)

    def test_flows_endpoint_uses_all_complete_fund_share_classes(self):
        with patch.dict(sys.modules, {"app.db.database": SimpleNamespace(get_db=lambda: None)}):
            routes = importlib.import_module("app.api.routes.etfs")
        usd_class = self.fund()
        gbp_class = self.fund()
        create_or_get_etf_version(self.db, gbp_class.isin, DAY, {"currency": "GBP"})
        usd_mapping = ensure_share_class(self.db, usd_class.identity_id, DAY, fund_currency="USD")
        ensure_share_class(self.db, gbp_class.identity_id, DAY, fund_currency="GBP")
        fund = self.db.query(ETFFund).filter_by(id=usd_mapping.fund_id).one()
        fund.share_classes_complete = True
        assign_share_class_to_fund(self.db, gbp_class.identity_id, fund.id)
        create_or_get_etf_version(self.db, usd_class.isin, DAY, {"fund_currency": "GBP"})
        prior_date = date(2026, 10, 1)
        current_date = date(2026, 12, 16)
        for fx_date in (prior_date, current_date):
            self.db.add(FXRate(date=fx_date, source_currency="GBP", target_currency="USD", rate=0.8))
        for identity_id, currency, prior_assets, current_assets, prior_nav, current_nav in (
            (usd_class.identity_id, "USD", 100, 110, 10, 11),
            (gbp_class.identity_id, "GBP", 100, 100, 10, 10),
        ):
            upsert_share_class_snapshot(self.db, identity_id, prior_date, currency, 10, prior_nav, prior_assets)
            upsert_share_class_snapshot(self.db, identity_id, current_date, currency, 10, current_nav, current_assets)
        aggregate_complete_funds(self.db, prior_date)
        aggregate_complete_funds(self.db, current_date)
        self.db.flush()

        classes_result = asyncio.run(routes.get_etf_share_classes(
            str(usd_class.identity_id), valid_date=None, db=self.db, api_key=None,
        ))
        self.assertEqual(classes_result["fund_currency"], "GBP")
        self.assertTrue(classes_result["share_classes_complete"])
        self.assertEqual(len(classes_result["share_classes"]), 2)
        self.assertEqual({item["currency"] for item in classes_result["share_classes"]}, {"USD", "GBP"})

        with patch.object(routes, "resolve_etf", return_value=usd_class):
            result = asyncio.run(routes.get_etf_flows(
                str(usd_class.identity_id), months=12, db=self.db, api_key=None,
            ))

        self.assertEqual(result["fund_id"], str(fund.id))
        self.assertEqual(result["currency"], "GBP")
        self.assertTrue(result["share_classes_complete"])
        self.assertEqual(len(result["points"]), 1)
        self.assertEqual(result["points"][0]["share_classes_used"], 2)
        self.assertEqual(result["points"][0]["flow_pct"], 0.0)

    def test_flows_endpoint_can_scope_to_selected_share_class(self):
        with patch.dict(sys.modules, {"app.db.database": SimpleNamespace(get_db=lambda: None)}):
            routes = importlib.import_module("app.api.routes.etfs")
        selected_class = self.fund()
        sibling_class = self.fund()
        selected_mapping = ensure_share_class(self.db, selected_class.identity_id, DAY, fund_currency="USD")
        ensure_share_class(self.db, sibling_class.identity_id, DAY, fund_currency="USD")
        fund = self.db.query(ETFFund).filter_by(id=selected_mapping.fund_id).one()
        fund.share_classes_complete = True
        assign_share_class_to_fund(self.db, sibling_class.identity_id, fund.id)
        prior_date = date(2026, 10, 1)
        current_date = date(2026, 12, 16)
        upsert_share_class_snapshot(self.db, selected_class.identity_id, prior_date, "USD", 10, 10, 100)
        upsert_share_class_snapshot(self.db, selected_class.identity_id, current_date, "USD", 12, 10, 120)
        upsert_share_class_snapshot(self.db, sibling_class.identity_id, prior_date, "USD", 10, 10, 100)
        upsert_share_class_snapshot(self.db, sibling_class.identity_id, current_date, "USD", 10, 10, 100)
        self.db.flush()

        with patch.object(routes, "resolve_etf", return_value=selected_class):
            result = asyncio.run(routes.get_etf_flows(
                str(selected_class.identity_id), months=12, share_class_only=True,
                db=self.db, api_key=None,
            ))

        self.assertEqual(result["scope"], "share_class")
        self.assertEqual(len(result["points"]), 1)
        self.assertEqual(result["points"][0]["aum_growth_pct"], 20.0)
        self.assertEqual(result["points"][0]["flow_pct"], 20.0)

    def test_selected_class_flows_fall_back_to_labeled_fund_estimate(self):
        with patch.dict(sys.modules, {"app.db.database": SimpleNamespace(get_db=lambda: None)}):
            routes = importlib.import_module("app.api.routes.etfs")
        etf = self.fund()
        prior_date = date(2026, 10, 1)
        current_date = date(2026, 12, 16)
        self.db.add_all([
            Performance(etf_id=etf.identity_id, date=prior_date, close_price=100),
            Performance(etf_id=etf.identity_id, date=current_date, close_price=101),
        ])
        upsert_fund_size(self.db, etf.identity_id, 100, prior_date, "USD")
        upsert_fund_size(self.db, etf.identity_id, 103, current_date, "USD")
        self.db.flush()

        with patch.object(routes, "resolve_etf", return_value=etf):
            result = asyncio.run(routes.get_etf_flows(
                str(etf.identity_id), months=12, share_class_only=True,
                db=self.db, api_key=None,
            ))

        self.assertEqual(result["scope"], "fund_proxy")
        self.assertIn("Fund-level AUM", result["message"])
        self.assertEqual(len(result["points"]), 1)
        self.assertEqual(result["points"][0]["flow_pct"], 2.0)

    def test_flows_endpoint_refreshes_stale_ishares_prices(self):
        with patch.dict(sys.modules, {"app.db.database": SimpleNamespace(get_db=lambda: None)}):
            routes = importlib.import_module("app.api.routes.etfs")
        fund = self.fund(provider="iShares")
        current_date = date.today()
        prior_date = current_date - timedelta(days=76)
        stale_date = current_date - timedelta(days=30)
        self.db.add_all([
            Performance(etf_id=fund.identity_id, date=prior_date, close_price=100),
            Performance(etf_id=fund.identity_id, date=stale_date, close_price=101),
        ])
        upsert_fund_size(self.db, fund.identity_id, 100, prior_date, "USD")
        upsert_fund_size(self.db, fund.identity_id, 103, current_date, "USD")
        self.db.flush()

        def refresh_prices(identity_id, isin, db):
            db.add(Performance(
                etf_id=identity_id, date=current_date, close_price=102, nav=102, currency="USD",
            ))
            db.flush()

        with patch.object(routes, "resolve_etf", return_value=fund), \
                patch("app.services.price_fetcher_ishares.fetch_prices_ishares",
                      side_effect=refresh_prices) as fetch:
            result = asyncio.run(routes.get_etf_flows(
                str(fund.identity_id), months=12, db=self.db, api_key=None,
            ))

        fetch.assert_called_once_with(fund.identity_id, fund.isin, self.db)
        self.assertEqual(len(result["points"]), 1)
        self.assertEqual(result["points"][0]["price_return_pct"], 2.0)
        self.assertEqual(result["points"][0]["flow_pct"], 1.0)

    def holding(self, fund, isin=APPLE, weight=100, name="Apple", day=DAY, country="US", sector="Technology"):
        self.db.add(Holding(id=uuid4(), etf_id=fund.identity_id, date=day, instrument_isin=isin,
                            instrument_name=name, weight=weight, country=country, sector=sector))
        self.db.flush()

    def allocation(self, fund, kind, bucket, weight=100, day=DAY):
        self.db.add(Allocation(id=uuid4(), etf_id=fund.identity_id, date=day, type=kind, bucket=bucket, weight=weight))
        self.db.flush()

    def prices(self, fund):
        for i in range(260):
            self.db.add(Performance(id=uuid4(), etf_id=fund.identity_id, date=DAY - timedelta(days=260-i),
                                    close_price=100 * math.exp(i * .001 + .01 * math.sin(i))))
        self.db.flush()

    def pair(self, a, b, day=None):
        result = AnalyticsService.calculate_overlap(self.db, [a.identity_id, b.identity_id], day)
        return next(iter(result["matrix"].values())), result["common_holdings"]

    def portfolio(self, *funds):
        return [{"etf_id": str(f.identity_id), "weight": 100 / len(funds)} for f in funds]

    def test_partial_exposure_retained_for_charts_not_overlap(self):
        a, b = self.fund(), self.fund()
        self.allocation(a, "country", "US", 60)
        self.allocation(a, "country", "Unknown", 40)
        self.allocation(b, "country", "US", 100)
        exposure = AnalyticsService.calculate_portfolio_exposure(self.db, self.portfolio(a))
        self.assertEqual(exposure["countries"], {"US": 60.0})
        self.assertEqual(exposure["exposure_coverage"]["country"]["status"], "partial")
        self.assertEqual(exposure["exposure_coverage"]["country"]["coverage"], 60.0)
        pair = AnalyticsService.calculate_allocation_overlap(self.db, [a.identity_id, b.identity_id], "country")[0]
        self.assertIsNone(pair["weight_overlap"])
        self.assertEqual(pair["status"], "unavailable")

    def test_currency_fallback_uses_holding_currency_not_fund_currency(self):
        fund = self.fund(currency="CHF")
        self.holding(fund)
        exposure = AnalyticsService.calculate_portfolio_exposure(self.db, self.portfolio(fund))
        self.assertEqual(exposure["currencies"], {})
        holding = self.db.query(Holding).filter_by(etf_id=fund.identity_id).one()
        holding.currency = "USD"
        self.db.flush()
        exposure = AnalyticsService.calculate_portfolio_exposure(self.db, self.portfolio(fund))
        self.assertEqual(exposure["currencies"], {"USD": 100.0})
        self.assertEqual(exposure["exposure_coverage"]["currency"]["funds"][0]["source"], "holdings")

    def test_isin_aggregation_not_names(self):
        a, b = self.fund(), self.fund()
        self.holding(a, weight=30)
        self.holding(a, " us0378331005 ", 20, "Apple alternate listing")
        self.holding(a, MICROSOFT, 50, "Same name")
        self.holding(b, APPLE, 40, "Different label")
        self.holding(b, NVIDIA, 60, "Same name")
        row, holdings = self.pair(a, b)
        self.assertEqual(row["status"], "available")
        self.assertEqual(row["weight_overlap"], 40)
        self.assertEqual(row["common_count"], 1)
        self.assertEqual(holdings[0]["isin"], APPLE)
        self.assertEqual(holdings[0]["etf_a_weight"], 50)

    def test_unavailable_is_not_zero(self):
        good = self.fund()
        self.holding(good)
        for asset, isin, weight in [("Bonds", APPLE, 100), (None, APPLE, 100),
                                    ("Equities", None, 100), ("Equities", "US0378331004", 100),
                                    ("Equities", APPLE, 0), ("Equities", APPLE, -5)]:
            with self.subTest(asset=asset, isin=isin, weight=weight):
                bad = self.fund(asset)
                self.holding(bad, isin, weight)
                row, holdings = self.pair(good, bad)
                self.assertEqual(row["status"], "unavailable")
                self.assertIsNone(row["weight_overlap"])
                self.assertTrue(row["reason"])
                self.assertEqual(holdings, [])
        row, _ = self.pair(good, self.fund())
        self.assertIsNone(row["weight_overlap"])

    def test_nonfinite_holdings_are_unavailable(self):
        for weight in (float("nan"), float("inf"), None):
            with self.subTest(weight=weight):
                db = MagicMock()
                query = db.query.return_value
                query.filter.return_value = query
                query.all.return_value = [SimpleNamespace(weight=weight, instrument_isin=APPLE)]
                with patch("app.services.analytics_service.get_etf_version",
                           return_value=SimpleNamespace(asset_class="Equities")):
                    snapshot = _holdings_snapshot(db, uuid4(), DAY)
                self.assertEqual(snapshot["status"], "unavailable")
                self.assertEqual(snapshot["reason"], "Invalid holdings weights")

    def test_null_identifiers_never_match_and_zero_weight_ignored(self):
        a, b = self.fund(), self.fund()
        self.holding(a, None, 100, "Same name")
        self.holding(b, None, 100, "Same name")
        row, common = self.pair(a, b)
        self.assertIsNone(row["weight_overlap"])
        self.assertEqual(common, [])
        c, d = self.fund(), self.fund()
        for f in (c, d):
            self.holding(f)
            self.holding(f, None, 0)
        self.assertEqual(self.pair(c, d)[0]["weight_overlap"], 100)

    def test_holdings_dates_and_real_zero(self):
        a, b = self.fund(), self.fund("Real Estate")
        self.holding(a, APPLE, day=DAY-timedelta(days=2))
        self.holding(a, NVIDIA, day=DAY)
        self.holding(b, MICROSOFT, day=DAY-timedelta(days=1))
        row, _ = self.pair(a, b)
        self.assertEqual(row["weight_overlap"], 0)
        self.assertEqual(row["status"], "available")
        self.assertEqual(row["as_of_a"], DAY.isoformat())
        self.assertEqual(row["as_of_b"], (DAY-timedelta(days=1)).isoformat())
        self.assertIsNone(self.pair(a, b, DAY)[0]["weight_overlap"])

    def test_allocations_latest_per_type_aliases_and_dates(self):
        a, b = self.fund(), self.fund()
        for fund in (a, b):
            self.allocation(fund, "sector", "Technology", day=DAY+timedelta(days=1))
        self.allocation(a, "country", "United States", 60)
        self.allocation(a, "country", "US", 40)
        self.allocation(b, "country", "USA", 75, DAY-timedelta(days=1))
        self.allocation(b, "country", "Switzerland", 25, DAY-timedelta(days=1))
        row = AnalyticsService.calculate_allocation_overlap(self.db, [a.identity_id, b.identity_id], "country")[0]
        self.assertEqual(row["weight_overlap"], 75)
        self.assertEqual(row["coverage_a"], 100)
        self.assertEqual(row["source_b"], "allocations")
        self.assertEqual(row["as_of_a"], DAY.isoformat())
        self.assertEqual(row["buckets"][0]["bucket"], "US")
        self.assertEqual(row["buckets"][1]["overlap"], 0)
        row = AnalyticsService.calculate_allocation_overlap(self.db, [a.identity_id, b.identity_id], "country", DAY)[0]
        self.assertIsNone(row["weight_overlap"])

    def test_allocation_full_bucket_list_sorted_by_minimum(self):
        a, b = self.fund(), self.fund()
        sectors = ["Technology", "Healthcare", "Financials", "Consumer Discretionary", "Consumer Staples",
                   "Communication Services", "Industrials", "Materials", "Energy", "Utilities", "Real Estate"]
        for i, sector in enumerate(sectors):
            self.allocation(a, "sector", sector, (i+1) / 66 * 100)
            self.allocation(b, "sector", sector, (11-i) / 66 * 100)
        row = AnalyticsService.calculate_allocation_overlap(self.db, [a.identity_id, b.identity_id])[0]
        self.assertEqual(row["status"], "available")
        self.assertEqual(len(row["buckets"]), 11)
        self.assertEqual(row["buckets"][0]["bucket"], "Communication Services")
        self.assertEqual([r["overlap"] for r in row["buckets"]], sorted((r["overlap"] for r in row["buckets"]), reverse=True))

    def test_unknowns_not_matched_and_no_rescaling(self):
        a, b = self.fund(), self.fund()
        for fund in (a, b):
            self.allocation(fund, "country", "US", 96)
            self.allocation(fund, "country", "Other", 4)
        row = AnalyticsService.calculate_allocation_overlap(self.db, [a.identity_id, b.identity_id], "country")[0]
        self.assertEqual(row["weight_overlap"], 96)
        self.assertEqual(row["coverage_a"], 96)
        self.assertEqual(len(row["buckets"]), 1)
        low = self.fund()
        self.allocation(low, "country", "US", 20)
        self.holding(low, country="US")  # Existing incomplete allocations must not fall back.
        result = _allocation_snapshot(self.db, low.identity_id, "country")
        self.assertEqual(result["source"], "allocations")
        self.assertEqual(result["coverage"], 20)
        self.assertEqual(result["status"], "unavailable")

    def test_holdings_fallback_requires_explicit_reliable_metadata(self):
        a, b, c = self.fund(), self.fund(), self.fund()
        self.holding(a, country="US", sector="Technology")
        self.holding(b, country="US", sector="Information Technology")
        self.holding(c, name="US Technology Company", country=None, sector=None)
        row = AnalyticsService.calculate_allocation_overlap(self.db, [a.identity_id, b.identity_id], "sector")[0]
        self.assertEqual(row["source_a"], "holdings")
        self.assertEqual(row["weight_overlap"], 100)
        row = AnalyticsService.calculate_allocation_overlap(self.db, [a.identity_id, c.identity_id], "sector")[0]
        self.assertEqual(row["coverage_b"], 0)
        self.assertIsNone(row["weight_overlap"])

    def test_coverage_threshold_and_zero_allocations_do_not_fallback(self):
        for weight, expected in ((95, "available"), (94.99, "unavailable"), (0, "unavailable")):
            with self.subTest(weight=weight):
                fund = self.fund()
                self.allocation(fund, "sector", "Technology", weight)
                self.holding(fund)
                result = _allocation_snapshot(self.db, fund.identity_id, "sector")
                self.assertEqual(result["status"], expected)
                self.assertEqual(result["source"], "allocations")
                self.assertEqual(result["coverage"], weight)

    def test_pinned_allocation_date_selects_history_not_latest(self):
        a, b = self.fund(), self.fund()
        for fund in (a, b):
            self.allocation(fund, "country", "US", day=DAY)
        self.allocation(a, "country", "CH", day=DAY+timedelta(days=1))
        self.assertEqual(AnalyticsService.calculate_allocation_overlap(self.db, [a.identity_id, b.identity_id], "country")[0]["weight_overlap"], 0)
        result = AnalyticsService.calculate_allocation_overlap(self.db, [a.identity_id, b.identity_id], "country", DAY)[0]
        self.assertEqual(result["weight_overlap"], 100)
        self.assertEqual(result["as_of_a"], DAY.isoformat())

    def test_allocation_overlap_sorted_highest_first_unavailable_last(self):
        # Each fund needs >=95% classified coverage; a padding bucket keeps that
        # threshold met without changing which pair has the larger US overlap.
        a, b, c, bond = self.fund(), self.fund(), self.fund(), self.fund("Bonds")
        for fund, us, de in ((a, 80, 15), (b, 80, 15), (c, 10, 85)):
            self.allocation(fund, "country", "US", us)
            self.allocation(fund, "country", "DE", de)
        self.holding(bond)  # Bonds: unavailable, must sort after every available pair.
        pairs = AnalyticsService.calculate_allocation_overlap(self.db, [a.identity_id, b.identity_id, c.identity_id, bond.identity_id], "country")
        self.assertEqual([p["weight_overlap"] for p in pairs], [95, 25, 25, None, None, None])

    def test_exposure_and_top_holdings_are_partial_for_mixed_assets(self):
        equity, bond = self.fund(), self.fund("Bonds")
        self.holding(equity)
        self.holding(bond, MICROSOFT)
        for fund in (equity, bond):
            self.allocation(fund, "country", "US")
            self.allocation(fund, "sector", "Technology")
        portfolio = self.portfolio(equity, bond)
        result = AnalyticsService.calculate_portfolio_exposure(self.db, portfolio)
        self.assertEqual(result["countries"], {"US": 50})
        self.assertEqual(result["exposure_coverage"]["country"]["status"], "partial")
        self.assertEqual(result["exposure_coverage"]["country"]["coverage"], 50)
        self.assertTrue(all(isinstance(w, str) for w in result["analysis_warnings"]))
        result = AnalyticsService.calculate_portfolio_top_holdings(self.db, portfolio)
        self.assertEqual(result["top_holdings_status"], "partial")
        self.assertEqual(result["top_holdings_coverage"], 50)
        self.assertEqual(len(result["top_holdings"]), 1)
        self.assertEqual(result["top_holdings"][0]["weight"], 50)

    def test_top_holdings_aggregate_by_isin_and_keep_reported_weights(self):
        a, b = self.fund(), self.fund()
        self.holding(a, APPLE, 40, "Apple")
        self.holding(a, " us0378331005 ", 20, "Apple other listing")
        self.holding(b, APPLE, 80, "APPLE INC")
        result = AnalyticsService.calculate_portfolio_top_holdings(self.db, self.portfolio(a, b))
        self.assertEqual(len(result["top_holdings"]), 1)
        self.assertEqual(result["top_holdings"][0]["weight"], 70)
        self.assertEqual(result["top_holdings_coverage"], 70)

    def test_similar_excludes_unsupported_and_missing_baskets(self):
        a, good, missing, bond = self.fund(), self.fund(), self.fund(), self.fund("Bonds")
        for fund in (a, good, bond):
            self.holding(fund)
        result = AnalyticsService.find_similar_etfs(self.db, a.identity_id)
        self.assertEqual([r["etf_id"] for r in result["similar_etfs"]], [str(good.identity_id)])

    def test_replacements_same_class_and_missing_candidates_excluded(self):
        a, b, c, missing = self.fund(), self.fund(), self.fund("Aktien"), self.fund()
        real_estate, bond = self.fund("Real Estate"), self.fund("Bonds")
        for fund in (a, b):
            self.holding(fund)
        for fund in (c, real_estate, bond):
            self.holding(fund, MICROSOFT)
        portfolio = self.portfolio(a, b)
        result = AnalyticsService.suggest_lower_overlap_alternatives(self.db, portfolio, str(a.identity_id))
        self.assertEqual([r["etf_id"] for r in result["alternatives"]], [str(c.identity_id)])
        pair = AnalyticsService.suggest_pair_replacements(self.db, portfolio, include_replacements=True)[0]
        self.assertEqual(pair["current_overlap"], 100)
        self.assertEqual(pair["best_replacement"]["candidate_etf_id"], str(c.identity_id))
        self.assertEqual(pair["common_holdings"][0]["isin"], APPLE)
        # Default omits the replacement search entirely (used for automatic re-analysis).
        default_pair = AnalyticsService.suggest_pair_replacements(self.db, portfolio)[0]
        self.assertIsNone(default_pair["best_replacement"])
        self.assertEqual(default_pair["current_overlap"], 100)

    def test_pair_suggestions_include_zero_and_unavailable(self):
        a, b, bond = self.fund(), self.fund(), self.fund("Bonds")
        self.holding(a)
        self.holding(b, MICROSOFT)
        pairs = AnalyticsService.suggest_pair_replacements(self.db, self.portfolio(a, b, bond))
        self.assertEqual(len(pairs), 3)
        self.assertEqual(pairs[0]["current_overlap"], 0)
        self.assertEqual(pairs[0]["status"], "available")
        self.assertTrue(all(p["current_overlap"] is None for p in pairs[1:]))
        self.assertTrue(all(p["best_replacement"] is None for p in pairs))
        for pair in pairs:
            self.assertIn("etf_a_isin", pair)
            self.assertIn("etf_b_isin", pair)
            self.assertIn("reason", pair)

    def test_price_risk_remains_available_but_equity_scores_do_not(self):
        bond = self.fund("Fixed Income")
        self.holding(bond)
        self.prices(bond)
        risk = AnalyticsService.calculate_risk_metrics(self.db, etf_id=bond.identity_id)[0]
        self.assertIsNotNone(risk["volatility"])
        self.assertIsNone(risk["hhi"])
        self.assertEqual(risk["hhi_status"], "unavailable")
        score = compute_trueetf_scores(self.db)[0]
        self.assertIsNone(score["trueetf_score"])
        self.assertEqual(score["status"], "unavailable")
        portfolio = compute_portfolio_score(self.db, self.portfolio(bond))
        self.assertIsNone(portfolio["portfolio_score"])
        self.assertIsNone(portfolio["base_score"])

    def test_diversity_available_without_price_history(self):
        # Country/sector diversity must not be gated behind the price-history
        # requirement used for the composite quality score.
        fund = self.fund()
        self.holding(fund)
        self.allocation(fund, "country", "US", 60)
        self.allocation(fund, "country", "DE", 40)
        self.allocation(fund, "sector", "Information Technology", 100)
        risk = AnalyticsService.calculate_risk_metrics(self.db, etf_id=fund.identity_id)[0]
        self.assertIsNone(risk["volatility"])  # no price rows added
        self.assertAlmostEqual(risk["geo_div"], 1 - (0.6 ** 2 + 0.4 ** 2))
        self.assertEqual(risk["geo_div_status"], "available")
        self.assertEqual(risk["sector_div"], 0.0)
        score = compute_trueetf_scores(self.db, etf_ids=[fund.identity_id])[0]
        self.assertIsNone(score["trueetf_score"])  # composite score still needs price history

    def test_complete_scores_and_missing_component_not_fallback(self):
        good, bad = self.fund(), self.fund()
        for fund in (good, bad):
            self.prices(fund)
            upsert_fund_size(self.db, fund.identity_id, 1_000_000_000, DAY, "USD")
            self.allocation(fund, "country", "US")
            self.allocation(fund, "sector", "Technology")
            self.allocation(fund, "currency", "USD")
        self.holding(good)
        self.holding(bad, None)
        scores = {r["etf_id"]: r for r in compute_trueetf_scores(self.db)}
        self.assertEqual(scores[str(good.identity_id)]["status"], "available")
        self.assertEqual(scores[str(good.identity_id)]["hhi"], 10000)
        self.assertIsNone(scores[str(bad.identity_id)]["trueetf_score"])
        self.assertIn("hhi", scores[str(bad.identity_id)]["missing_components"])
        portfolio = compute_portfolio_score(self.db, self.portfolio(good, bad))
        self.assertIsNone(portfolio["portfolio_score"])
        self.assertIsNone(portfolio["pairwise_overlaps"][0]["weight_overlap_pct"])
        self.assertEqual(compute_portfolio_score(self.db, self.portfolio(good))["status"], "available")

    def test_portfolio_rejects_unavailable_overlap_even_with_cached_scores(self):
        a, b = self.fund(), self.fund()
        scores = [{"etf_id": str(f.identity_id), "isin": f.isin, "trueetf_score": 8, "geo_div": .5} for f in (a, b)]
        with patch("app.services.scoring_service.compute_trueetf_scores", return_value=scores):
            result = compute_portfolio_score(self.db, self.portfolio(a, b))
        self.assertEqual(result["status"], "unavailable")
        self.assertIsNone(result["portfolio_score"])
        self.assertIsNone(result["pairwise_overlaps"][0]["weight_overlap_pct"])

    def test_empty_subset_does_not_select_whole_catalog(self):
        self.fund()
        self.assertEqual(AnalyticsService.calculate_risk_metrics(self.db, etf_ids=[]), [])
        self.assertEqual(compute_trueetf_scores(self.db, etf_ids=[]), [])

    def test_exposure_route_dates_and_warning_merge_for_single_and_pair(self):
        # Import route without constructing any configured production DB engine.
        with patch.dict(sys.modules, {"app.db.database": SimpleNamespace(get_db=lambda: None)}):
            routes = importlib.import_module("app.api.routes.analytics")
        a, b = self.fund(), self.fund("Bonds")
        self.holding(a)
        for funds in ((a,), (a, b)):
            etfs_by_identity = {fund.identity_id: fund for fund in funds}
            with patch.object(routes, "resolve_etf",
                              side_effect=lambda db, id_, valid_date=None: etfs_by_identity[UUID(id_)]), \
                 patch.object(AnalyticsService, "calculate_allocation_overlap", wraps=AnalyticsService.calculate_allocation_overlap) as overlap:
                result = asyncio.run(routes.calculate_exposure(ExposureRequest(portfolio=self.portfolio(*funds)),
                                     date=DAY, db=self.db, api_key=None))
                self.assertIsInstance(result, dict)
                self.assertTrue(result["analysis_warnings"])
                if len(funds) == 2:
                    self.assertEqual(overlap.call_count, 2)
                    self.assertTrue(all(call.args[3] == DAY for call in overlap.call_args_list))
                    self.assertTrue(any("holdings" in w for w in result["analysis_warnings"]))


if __name__ == "__main__":
    unittest.main()