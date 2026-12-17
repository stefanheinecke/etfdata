import os
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, Session
from sqlalchemy.pool import NullPool

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://postgres:postgres@db:5432/etfdata")

engine = create_engine(
    DATABASE_URL,
    echo=False,
    poolclass=NullPool,
    pool_pre_ping=True,
)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

def init_db():
    from app.schemas import Base
    from sqlalchemy import text
    with engine.connect() as conn:
        # Drop pending_key_requests if it was created with the wrong schema
        # (a deployment bug merged ETLJob columns into it — safe to drop, it's ephemeral data)
        conn.execute(text("""
            DO $$ BEGIN
                IF EXISTS (
                    SELECT 1 FROM information_schema.columns
                    WHERE table_name = 'pending_key_requests' AND column_name = 'job_name'
                ) THEN
                    DROP TABLE pending_key_requests;
                END IF;
            END $$;
        """))
        conn.commit()
    from pathlib import Path
    migration_dir = Path(__file__).resolve().parents[3] / "db" / "migrations"
    legacy_migrations = (
        "005_etf_history.sql",
        "006_fund_size_currency.sql",
        "007_fund_size_shares_nav.sql",
    )
    with engine.connect() as conn:
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version VARCHAR(100) PRIMARY KEY,
                applied_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """))
        has_legacy_etfs = conn.execute(text(
            "SELECT to_regclass('public.etfs') IS NOT NULL"
        )).scalar()
        if has_legacy_etfs:
            applied = {
                row[0] for row in conn.execute(text("SELECT version FROM schema_migrations")).all()
            }
            for migration_name in legacy_migrations:
                if migration_name in applied:
                    continue
                migration_sql = (migration_dir / migration_name).read_text(encoding="utf-8")
                conn.execute(text(migration_sql))
                conn.execute(
                    text("INSERT INTO schema_migrations (version) VALUES (:version)"),
                    {"version": migration_name},
                )
        conn.commit()

    Base.metadata.create_all(bind=engine)

    has_legacy_etfs = False
    with engine.connect() as conn:
        has_legacy_etfs = conn.execute(text(
            "SELECT to_regclass('public.etfs') IS NOT NULL"
        )).scalar()
        conn.execute(text("""
            DO $$ BEGIN
                IF EXISTS (
                    SELECT 1 FROM information_schema.columns
                    WHERE table_name = 'etf_scores' AND column_name = 'goetf_score'
                ) AND NOT EXISTS (
                    SELECT 1 FROM information_schema.columns
                    WHERE table_name = 'etf_scores' AND column_name = 'trueetf_score'
                ) THEN
                    ALTER TABLE etf_scores RENAME COLUMN goetf_score TO trueetf_score;
                END IF;
            END $$;
        """))
        conn.execute(text("""
            UPDATE etf_scores
            SET data = (
                (data::jsonb - 'goetf_score')
                || jsonb_build_object('trueetf_score', data::jsonb -> 'goetf_score')
            )::json
            WHERE data::jsonb ? 'goetf_score'
        """))
        conn.execute(text("""
            UPDATE etf_explanations
            SET text = replace(text, 'GoETF', 'TrueETF')
            WHERE text LIKE '%GoETF%'
        """))
        conn.execute(text("ALTER TABLE api_keys ADD COLUMN IF NOT EXISTS email VARCHAR(255)"))
        has_admin_column = conn.execute(text("""
            SELECT EXISTS (
                SELECT 1 FROM information_schema.columns
                WHERE table_name = 'api_keys' AND column_name = 'is_admin'
            )
        """)).scalar()
        conn.execute(text(
            "ALTER TABLE api_keys ADD COLUMN IF NOT EXISTS "
            "is_admin BOOLEAN NOT NULL DEFAULT FALSE"
        ))
        if not has_admin_column:
            conn.execute(text(
                "UPDATE api_keys SET is_admin = TRUE "
                "WHERE LOWER(TRIM(email)) = 'stefan.heinecke1@gmail.com'"
            ))
        conn.execute(text("ALTER TABLE pending_key_requests ADD COLUMN IF NOT EXISTS browser_token_hash VARCHAR(64)"))
        conn.execute(text("ALTER TABLE pending_key_requests ADD COLUMN IF NOT EXISTS confirmed_at TIMESTAMP"))
        conn.execute(text(
            "CREATE UNIQUE INDEX IF NOT EXISTS ix_pending_key_requests_browser_token_hash "
            "ON pending_key_requests (browser_token_hash)"
        ))
        if has_legacy_etfs:
            conn.execute(text("ALTER TABLE etfs ADD COLUMN IF NOT EXISTS dividend_policy VARCHAR(20)"))
            conn.execute(text("ALTER TABLE etfs ADD COLUMN IF NOT EXISTS replication_method VARCHAR(50)"))
            conn.execute(text("ALTER TABLE etfs ADD COLUMN IF NOT EXISTS asset_class VARCHAR(50)"))
            conn.execute(text("ALTER TABLE etfs ADD COLUMN IF NOT EXISTS sfdr_classification VARCHAR(10)"))
            conn.execute(text("ALTER TABLE etfs ADD COLUMN IF NOT EXISTS inception_date DATE"))
            conn.execute(text("ALTER TABLE etfs ADD COLUMN IF NOT EXISTS wkn VARCHAR(20)"))
            conn.execute(text("ALTER TABLE etfs ADD COLUMN IF NOT EXISTS num_constituents INTEGER"))
            conn.execute(text("ALTER TABLE etfs ADD COLUMN IF NOT EXISTS data_source VARCHAR(50)"))
            conn.execute(text("ALTER TABLE etfs ALTER COLUMN isin SET NOT NULL"))
            conn.execute(text("ALTER TABLE etfs ALTER COLUMN provider DROP NOT NULL"))
            conn.execute(text("ALTER TABLE etfs ALTER COLUMN domicile DROP NOT NULL"))
            conn.execute(text("ALTER TABLE etfs ALTER COLUMN currency DROP NOT NULL"))
        conn.execute(text("ALTER TABLE performance ALTER COLUMN currency DROP NOT NULL"))
        conn.execute(text("ALTER TABLE holdings ALTER COLUMN instrument_isin TYPE VARCHAR(50)"))
        conn.execute(text("ALTER TABLE holdings ADD COLUMN IF NOT EXISTS currency VARCHAR(3)"))
        # Drop ticker column — ISIN is now the primary identifier
        if has_legacy_etfs:
            conn.execute(text("ALTER TABLE etfs DROP COLUMN IF EXISTS ticker"))
        # Update holdings schema: make instrument_isin nullable and update unique constraint
        # Use DO block to handle migrations safely
        if has_legacy_etfs:
            conn.execute(text("""
            DO $$ BEGIN
                -- Make instrument_isin nullable if it exists
                IF EXISTS (
                    SELECT 1 FROM information_schema.columns 
                    WHERE table_name='holdings' AND column_name='instrument_isin'
                ) THEN
                    ALTER TABLE holdings ALTER COLUMN instrument_isin DROP NOT NULL;
                END IF;
            END $$;
            """))
        
        migration = Path(__file__).with_name("holdings_isin_unique.sql").read_text(encoding="utf-8")
        conn.execute(text(migration))
        
        # Add index on instrument_isin for optional lookups
        conn.execute(text("""
            CREATE INDEX IF NOT EXISTS idx_holdings_isin ON holdings (instrument_isin)
        """))
        
        # Ensure holdings.id is auto-generated at the DB level (not just via the ORM default)
        conn.execute(text("ALTER TABLE holdings ALTER COLUMN id SET DEFAULT gen_random_uuid()"))
        
        # Create settings table if it doesn't exist and initialize default contact email
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS settings (
                id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                key VARCHAR(100) UNIQUE NOT NULL,
                value TEXT,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """))

        conn.execute(text("""
            DO $$
            BEGIN
                IF NOT EXISTS (
                    SELECT 1 FROM settings
                    WHERE key = 'migration_remove_legacy_admin_api_key_v1'
                ) THEN
                    DELETE FROM api_keys
                    WHERE LOWER(TRIM(name)) = 'admin'
                      AND (
                          email IS NULL
                          OR LOWER(TRIM(email)) <> 'stefan.heinecke1@gmail.com'
                      );
                    INSERT INTO settings (id, key, value)
                    VALUES (
                        gen_random_uuid(),
                        'migration_remove_legacy_admin_api_key_v1',
                        'done'
                    );
                END IF;
            END $$;
        """))
        
        # Insert default contact email if not already set
        conn.execute(text("""
            INSERT INTO settings (id, key, value) 
            VALUES (gen_random_uuid(), 'contact_email', 'stefan.heinecke1@gmail.com')
            ON CONFLICT (key) DO NOTHING
        """))
        
        # Create contact_messages table if it doesn't exist
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS contact_messages (
                id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                name VARCHAR(255) NOT NULL,
                email VARCHAR(255) NOT NULL,
                message TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """))
        
        conn.execute(text("""
            CREATE INDEX IF NOT EXISTS idx_contact_messages_email ON contact_messages (email)
        """))
        
        conn.execute(text("""
            CREATE INDEX IF NOT EXISTS idx_contact_messages_created_at ON contact_messages (created_at)
        """))
        
        for migration_name in (
            "009_normalized_funds_and_snapshots.sql",
            "010_distinct_fund_ids.sql",
            "011_ishares_core_msci_world_share_classes.sql",
        ):
            already_applied = conn.execute(
                text("SELECT 1 FROM schema_migrations WHERE version = :version"),
                {"version": migration_name},
            ).first()
            if already_applied:
                continue
            conn.execute(text((migration_dir / migration_name).read_text(encoding="utf-8")))
            conn.execute(
                text("INSERT INTO schema_migrations (version) VALUES (:version)"),
                {"version": migration_name},
            )
        conn.commit()
