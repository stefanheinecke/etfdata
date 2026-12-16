from datetime import date, datetime
from uuid import UUID, uuid4
from sqlalchemy import Column, String, Integer, BigInteger, DateTime, Numeric, Date, Boolean, Text, JSON, ForeignKey, UniqueConstraint, Index, text
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import relationship

Base = declarative_base()

class ETF(Base):
    __tablename__ = "etfs"

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    identity_id = Column(PGUUID(as_uuid=True), ForeignKey("etf_identities.id", ondelete="CASCADE"), nullable=False, index=True)
    valid_date = Column(Date, nullable=False, default=date.today, server_default=text("CURRENT_DATE"))
    isin = Column(String(12), nullable=False, index=True)
    name = Column(String(255), nullable=False)
    provider = Column(String(50), nullable=True, index=True)
    domicile = Column(String(2), nullable=True)
    ter = Column(Numeric(5, 3))
    benchmark = Column(String(255))
    currency = Column(String(3), nullable=True)
    dividend_policy = Column(String(20))  # "Accumulating" | "Distributing"
    replication_method = Column(String(50))  # "Physical (Full replication)" | "Physical (Sampling)" | "Synthetic"
    asset_class = Column(String(50))  # "Equities" | "Bonds" | "Real Estate" | "Commodities" | "Precious Metals" | ...
    sfdr_classification = Column(String(10))  # "Art.6" | "Art.8" | "Art.9"
    inception_date = Column(Date)
    wkn = Column(String(20))
    num_constituents = Column(Integer)
    data_source = Column(String(50))  # provenance of the metadata, e.g. "UBS", "iShares", "EODHD", "PDF"
    listings = Column(JSON)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    identity = relationship("ETFIdentity", back_populates="versions")

    __table_args__ = (
        UniqueConstraint("identity_id", "valid_date", name="idx_etfs_identity_valid_date"),
    )


class ETFIdentity(Base):
    __tablename__ = "etf_identities"

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    isin = Column(String(12), unique=True, nullable=False, index=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    versions = relationship("ETF", back_populates="identity", cascade="all, delete-orphan")
    holdings = relationship("Holding", back_populates="etf", cascade="all, delete-orphan")
    allocations = relationship("Allocation", back_populates="etf", cascade="all, delete-orphan")
    performance = relationship("Performance", back_populates="etf", cascade="all, delete-orphan")
    fund_sizes = relationship("FundSize", back_populates="etf", cascade="all, delete-orphan")


class FundSize(Base):
    __tablename__ = "fund_sizes"

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid4, server_default=text("gen_random_uuid()"))
    etf_id = Column(PGUUID(as_uuid=True), ForeignKey("etf_identities.id", ondelete="CASCADE"), nullable=False, index=True)
    valid_date = Column(Date, nullable=False, default=date.today, server_default=text("CURRENT_DATE"))
    fund_size = Column(BigInteger)
    currency = Column(String(3), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    etf = relationship("ETFIdentity", back_populates="fund_sizes")

    __table_args__ = (
        UniqueConstraint("etf_id", "valid_date", name="idx_fund_sizes_etf_date"),
    )

class Holding(Base):
    __tablename__ = "holdings"

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid4, server_default=text("gen_random_uuid()"))
    etf_id = Column(PGUUID(as_uuid=True), ForeignKey("etf_identities.id", ondelete="CASCADE"), nullable=False, index=True)
    date = Column(Date, nullable=False, index=True)
    instrument_isin = Column(String(50), nullable=True)  # May not be available in all factsheets
    instrument_name = Column(String(255), nullable=False)
    weight = Column(Numeric(8, 4), nullable=False)
    country = Column(String(2), index=True)
    sector = Column(String(100), index=True)
    currency = Column(String(3), nullable=True)  # Provider-reported holding market currency.
    created_at = Column(DateTime, default=datetime.utcnow)

    etf = relationship("ETFIdentity", back_populates="holdings")

    __table_args__ = (
        UniqueConstraint("etf_id", "date", "instrument_isin", name="idx_holdings_unique_isin"),
        Index("idx_holdings_etf_date", "etf_id", "date"),
        Index("idx_holdings_isin", "instrument_isin"),  # For optional ISIN lookups
    )

class Allocation(Base):
    __tablename__ = "allocations"

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    etf_id = Column(PGUUID(as_uuid=True), ForeignKey("etf_identities.id", ondelete="CASCADE"), nullable=False, index=True)
    date = Column(Date, nullable=False)
    type = Column(String(20), nullable=False)
    bucket = Column(String(100), nullable=False)
    weight = Column(Numeric(8, 4), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)

    etf = relationship("ETFIdentity", back_populates="allocations")

    __table_args__ = (
        UniqueConstraint("etf_id", "date", "type", "bucket", name="idx_allocations_unique"),
        Index("idx_allocations_etf_type_date", "etf_id", "type", "date"),
    )

class Performance(Base):
    __tablename__ = "performance"

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    etf_id = Column(PGUUID(as_uuid=True), ForeignKey("etf_identities.id", ondelete="CASCADE"), nullable=False, index=True)
    date = Column(Date, nullable=False)
    nav = Column(Numeric(12, 4))
    close_price = Column(Numeric(12, 4))
    currency = Column(String(3), nullable=True)
    dividend = Column(Numeric(12, 4))
    created_at = Column(DateTime, default=datetime.utcnow)

    etf = relationship("ETFIdentity", back_populates="performance")

    __table_args__ = (
        UniqueConstraint("etf_id", "date", name="idx_performance_unique"),
        Index("idx_performance_etf_date", "etf_id", "date"),
    )

class ETFScore(Base):
    """Cached TrueETF Quality Score per ETF."""
    __tablename__ = "etf_scores"

    etf_id = Column(PGUUID(as_uuid=True), ForeignKey("etf_identities.id", ondelete="CASCADE"), primary_key=True)
    trueetf_score = Column(Numeric(4, 1))
    status = Column(String(20), nullable=False)  # "available" | "unavailable"
    data = Column(JSON, nullable=False)  # full metrics/score payload (see scoring_service.py)
    calculated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

class ETFExplanation(Base):
    """Cached AI-generated plain-English explanation of an ETF, grounded strictly
    in this ETF's own DB data (see etf_explainer.py). Regenerated only on demand."""
    __tablename__ = "etf_explanations"

    etf_id = Column(PGUUID(as_uuid=True), ForeignKey("etf_identities.id", ondelete="CASCADE"), primary_key=True)
    text = Column(Text, nullable=False)
    model = Column(String(50))
    generated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

class FXRate(Base):
    __tablename__ = "fx_rates"

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    date = Column(Date, nullable=False)
    source_currency = Column(String(3), nullable=False)
    target_currency = Column(String(3), nullable=False)
    rate = Column(Numeric(18, 8), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        UniqueConstraint("date", "source_currency", "target_currency", name="idx_fx_rates_unique"),
        Index("idx_fx_rates_pair_date", "source_currency", "target_currency", "date"),
    )

class APIKey(Base):
    __tablename__ = "api_keys"

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    key = Column(String(64), unique=True, nullable=False, index=True)
    name = Column(String(100), nullable=False)
    email = Column(String(255), nullable=True)
    rate_limit_per_minute = Column(Integer, default=60)
    is_active = Column(Boolean, default=True, index=True)
    is_admin = Column(Boolean, default=False, nullable=False, server_default=text("false"))
    created_at = Column(DateTime, default=datetime.utcnow)
    last_used_at = Column(DateTime)
    expires_at = Column(DateTime)

class GoogleAccount(Base):
    __tablename__ = "google_accounts"

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    google_sub = Column(String(255), unique=True, nullable=False, index=True)
    email = Column(String(255), nullable=False, index=True)
    name = Column(String(255))
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, nullable=False)

class WebSession(Base):
    __tablename__ = "web_sessions"

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    google_account_id = Column(
        PGUUID(as_uuid=True),
        ForeignKey("google_accounts.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    token_hash = Column(String(64), unique=True, nullable=False, index=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    expires_at = Column(DateTime, nullable=False, index=True)
    revoked_at = Column(DateTime)

class EmailWebSession(Base):
    __tablename__ = "email_web_sessions"

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    email = Column(String(255), nullable=False, index=True)
    token_hash = Column(String(64), unique=True, nullable=False, index=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    expires_at = Column(DateTime, nullable=False, index=True)
    revoked_at = Column(DateTime)

class RequestLog(Base):
    __tablename__ = "request_logs"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    api_key_id = Column(PGUUID(as_uuid=True), ForeignKey("api_keys.id", ondelete="SET NULL"), nullable=True, index=True)
    api_key_name = Column(String(100))
    email = Column(String(255))
    method = Column(String(10), nullable=False)
    path = Column(String(500), nullable=False)
    query_string = Column(Text)
    request_body = Column(Text)
    status_code = Column(Integer)
    response_time_ms = Column(Integer)
    client_ip = Column(String(50))
    created_at = Column(DateTime, default=datetime.utcnow, index=True)

    __table_args__ = (
        Index("idx_request_logs_created_at", "created_at"),
        Index("idx_request_logs_api_key_id", "api_key_id"),
    )

class PendingKeyRequest(Base):
    __tablename__ = "pending_key_requests"

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    token = Column(String(64), unique=True, nullable=False, index=True)
    email = Column(String(255), nullable=False, index=True)
    browser_token_hash = Column(String(64), unique=True, index=True)
    is_replacement = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    expires_at = Column(DateTime, nullable=False)
    confirmed_at = Column(DateTime)


class ETLJob(Base):
    __tablename__ = "etl_jobs"

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    job_name = Column(String(100), nullable=False)
    status = Column(String(20))
    started_at = Column(DateTime)
    completed_at = Column(DateTime)
    error_message = Column(Text)
    records_processed = Column(Integer)
    created_at = Column(DateTime, default=datetime.utcnow)


class Settings(Base):
    __tablename__ = "settings"

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    key = Column(String(100), unique=True, nullable=False, index=True)
    value = Column(Text)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class ContactMessage(Base):
    __tablename__ = "contact_messages"

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    name = Column(String(255), nullable=False)
    email = Column(String(255), nullable=False, index=True)
    message = Column(Text, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, index=True)
