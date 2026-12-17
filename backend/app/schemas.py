from datetime import date, datetime
from uuid import UUID, uuid4
from sqlalchemy import Column, String, Integer, BigInteger, DateTime, Numeric, Date, Boolean, Text, JSON, ForeignKey, UniqueConstraint, Index, text
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import relationship

Base = declarative_base()

class ETFIdentity(Base):
    __tablename__ = "etf_identities"

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    created_at = Column(DateTime, default=datetime.utcnow)

    identifiers = relationship("ETFIdentifier", back_populates="identity", cascade="all, delete-orphan")
    holdings = relationship("Holding", back_populates="etf", cascade="all, delete-orphan")
    allocations = relationship("Allocation", back_populates="etf", cascade="all, delete-orphan")
    performance = relationship("Performance", back_populates="etf", cascade="all, delete-orphan")
    share_class = relationship("ETFShareClass", back_populates="identity", uselist=False, cascade="all, delete-orphan")


class ETFIdentifier(Base):
    __tablename__ = "etf_identifiers"

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid4, server_default=text("gen_random_uuid()"))
    identity_id = Column(PGUUID(as_uuid=True), ForeignKey("etf_identities.id", ondelete="CASCADE"), nullable=False, index=True)
    identifier_type = Column(String(20), nullable=False)
    identifier_value = Column(String(50), nullable=False)
    valid_from = Column(Date, nullable=False)
    valid_to = Column(Date)
    created_at = Column(DateTime, default=datetime.utcnow)

    identity = relationship("ETFIdentity", back_populates="identifiers")

    __table_args__ = (
        UniqueConstraint("identity_id", "identifier_type", "valid_from", name="uq_etf_identifiers_identity_type_from"),
        Index(
            "uq_etf_identifiers_active_value",
            "identifier_type",
            "identifier_value",
            unique=True,
            postgresql_where=text("valid_to IS NULL"),
            sqlite_where=text("valid_to IS NULL"),
        ),
    )


class ETFFund(Base):
    __tablename__ = "etf_funds"

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    share_classes_complete = Column(Boolean, nullable=False, default=False, server_default=text("FALSE"))
    created_at = Column(DateTime, default=datetime.utcnow)

    share_classes = relationship("ETFShareClass", back_populates="fund")
    versions = relationship("ETFFundVersion", back_populates="fund", cascade="all, delete-orphan")
    fund_size_snapshots = relationship("FundSizeSnapshot", back_populates="fund", cascade="all, delete-orphan")


class ETFFundVersion(Base):
    __tablename__ = "etf_fund_versions"

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid4, server_default=text("gen_random_uuid()"))
    fund_id = Column(PGUUID(as_uuid=True), ForeignKey("etf_funds.id", ondelete="CASCADE"), nullable=False, index=True)
    valid_from = Column(Date, nullable=False)
    valid_to = Column(Date)
    name = Column(String(255), nullable=False)
    provider = Column(String(50))
    base_currency = Column(String(3))
    domicile = Column(String(2))
    benchmark = Column(String(255))
    replication_method = Column(String(50))
    asset_class = Column(String(50))
    sfdr_classification = Column(String(10))
    inception_date = Column(Date)
    num_constituents = Column(Integer)
    created_at = Column(DateTime, default=datetime.utcnow)

    fund = relationship("ETFFund", back_populates="versions")

    __table_args__ = (
        UniqueConstraint("fund_id", "valid_from", name="uq_etf_fund_versions_fund_from"),
        Index("ix_etf_fund_versions_validity", "fund_id", "valid_from", "valid_to"),
    )


class ETFShareClass(Base):
    __tablename__ = "etf_share_classes"

    identity_id = Column(PGUUID(as_uuid=True), ForeignKey("etf_identities.id", ondelete="CASCADE"), primary_key=True)
    fund_id = Column(PGUUID(as_uuid=True), ForeignKey("etf_funds.id", ondelete="CASCADE"), nullable=False, index=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    identity = relationship("ETFIdentity", back_populates="share_class")
    fund = relationship("ETFFund", back_populates="share_classes")
    versions = relationship("ETFShareClassVersion", back_populates="share_class", cascade="all, delete-orphan")
    snapshots = relationship("ShareClassSnapshot", back_populates="share_class", cascade="all, delete-orphan")


class ETFShareClassVersion(Base):
    __tablename__ = "etf_share_class_versions"

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid4, server_default=text("gen_random_uuid()"))
    share_class_id = Column(PGUUID(as_uuid=True), ForeignKey("etf_share_classes.identity_id", ondelete="CASCADE"), nullable=False, index=True)
    valid_from = Column(Date, nullable=False)
    valid_to = Column(Date)
    name = Column(String(255))
    currency = Column(String(3))
    dividend_policy = Column(String(20))
    hedged = Column(Boolean)
    ter = Column(Numeric(5, 3))
    wkn = Column(String(20))
    data_source = Column(String(50))
    listings = Column(JSON)
    created_at = Column(DateTime, default=datetime.utcnow)

    share_class = relationship("ETFShareClass", back_populates="versions")

    __table_args__ = (
        UniqueConstraint("share_class_id", "valid_from", name="uq_etf_share_class_versions_class_from"),
        Index("ix_etf_share_class_versions_validity", "share_class_id", "valid_from", "valid_to"),
    )


class ShareClassSnapshot(Base):
    __tablename__ = "share_class_snapshots"

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid4, server_default=text("gen_random_uuid()"))
    share_class_id = Column(PGUUID(as_uuid=True), ForeignKey("etf_share_classes.identity_id", ondelete="CASCADE"), nullable=False, index=True)
    valid_date = Column(Date, nullable=False)
    currency = Column(String(3), nullable=False)
    shares_outstanding = Column(BigInteger, nullable=True)
    nav = Column(Numeric(20, 8), nullable=True)
    net_assets = Column(Numeric(24, 4), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    share_class = relationship("ETFShareClass", back_populates="snapshots")

    __table_args__ = (
        UniqueConstraint("share_class_id", "valid_date", name="idx_share_class_snapshots_class_date"),
    )


class FundSizeSnapshot(Base):
    __tablename__ = "fund_size_snapshots"

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid4, server_default=text("gen_random_uuid()"))
    fund_id = Column(PGUUID(as_uuid=True), ForeignKey("etf_funds.id", ondelete="CASCADE"), nullable=False, index=True)
    valid_date = Column(Date, nullable=False, default=date.today, server_default=text("CURRENT_DATE"))
    fund_size = Column(BigInteger)
    currency = Column(String(3), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)

    fund = relationship("ETFFund", back_populates="fund_size_snapshots")

    __table_args__ = (
        UniqueConstraint("fund_id", "valid_date", name="uq_fund_size_snapshots_fund_date"),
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
