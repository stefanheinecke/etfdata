CREATE TABLE IF NOT EXISTS etf_identifiers (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    identity_id UUID NOT NULL REFERENCES etf_identities(id) ON DELETE CASCADE,
    identifier_type VARCHAR(20) NOT NULL,
    identifier_value VARCHAR(50) NOT NULL,
    valid_from DATE NOT NULL,
    valid_to DATE,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_etf_identifiers_identity_type_from
        UNIQUE (identity_id, identifier_type, valid_from)
);
CREATE INDEX IF NOT EXISTS ix_etf_identifiers_identity_id ON etf_identifiers (identity_id);
CREATE UNIQUE INDEX IF NOT EXISTS uq_etf_identifiers_active_value
    ON etf_identifiers (identifier_type, identifier_value) WHERE valid_to IS NULL;

CREATE TABLE IF NOT EXISTS etf_fund_versions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    fund_id UUID NOT NULL REFERENCES etf_funds(id) ON DELETE CASCADE,
    valid_from DATE NOT NULL,
    valid_to DATE,
    name VARCHAR(255) NOT NULL,
    provider VARCHAR(50),
    base_currency VARCHAR(3),
    domicile VARCHAR(2),
    benchmark VARCHAR(255),
    replication_method VARCHAR(50),
    asset_class VARCHAR(50),
    sfdr_classification VARCHAR(10),
    inception_date DATE,
    num_constituents INTEGER,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_etf_fund_versions_fund_from UNIQUE (fund_id, valid_from)
);
CREATE INDEX IF NOT EXISTS ix_etf_fund_versions_fund_id ON etf_fund_versions (fund_id);
CREATE INDEX IF NOT EXISTS ix_etf_fund_versions_validity
    ON etf_fund_versions (fund_id, valid_from, valid_to);

CREATE TABLE IF NOT EXISTS etf_share_class_versions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    share_class_id UUID NOT NULL REFERENCES etf_share_classes(identity_id) ON DELETE CASCADE,
    valid_from DATE NOT NULL,
    valid_to DATE,
    name VARCHAR(255),
    currency VARCHAR(3),
    dividend_policy VARCHAR(20),
    hedged BOOLEAN,
    ter NUMERIC(5, 3),
    wkn VARCHAR(20),
    data_source VARCHAR(50),
    listings JSON,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_etf_share_class_versions_class_from UNIQUE (share_class_id, valid_from)
);
CREATE INDEX IF NOT EXISTS ix_etf_share_class_versions_share_class_id
    ON etf_share_class_versions (share_class_id);
CREATE INDEX IF NOT EXISTS ix_etf_share_class_versions_validity
    ON etf_share_class_versions (share_class_id, valid_from, valid_to);

CREATE TABLE IF NOT EXISTS fund_size_snapshots (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    fund_id UUID NOT NULL REFERENCES etf_funds(id) ON DELETE CASCADE,
    valid_date DATE NOT NULL,
    fund_size BIGINT,
    currency VARCHAR(3) NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_fund_size_snapshots_fund_date UNIQUE (fund_id, valid_date)
);
CREATE INDEX IF NOT EXISTS ix_fund_size_snapshots_fund_id ON fund_size_snapshots (fund_id);

ALTER TABLE etf_identifiers ALTER COLUMN id SET DEFAULT gen_random_uuid();
ALTER TABLE etf_fund_versions ALTER COLUMN id SET DEFAULT gen_random_uuid();
ALTER TABLE etf_share_class_versions ALTER COLUMN id SET DEFAULT gen_random_uuid();

DO $$
BEGIN
    IF to_regclass('public.etfs') IS NOT NULL THEN
        IF EXISTS (
            SELECT 1 FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name = 'etf_funds' AND column_name = 'name'
        ) THEN
            EXECUTE $sql$
                INSERT INTO etf_funds (id, name, provider, base_currency, created_at)
                SELECT identity.id, COALESCE(latest.name, identity.isin, 'Fund'),
                       latest.provider, latest.currency, identity.created_at
                FROM etf_identities identity
                LEFT JOIN LATERAL (
                    SELECT name, provider, currency
                    FROM etfs WHERE identity_id = identity.id
                    ORDER BY valid_date DESC LIMIT 1
                ) latest ON TRUE
                ON CONFLICT (id) DO NOTHING
            $sql$;
        ELSE
            INSERT INTO etf_funds (id, created_at)
            SELECT identity.id, identity.created_at
            FROM etf_identities identity
            ON CONFLICT (id) DO NOTHING;
        END IF;

        INSERT INTO etf_share_classes (identity_id, fund_id, created_at)
        SELECT identity.id, identity.id, identity.created_at
        FROM etf_identities identity
        ON CONFLICT (identity_id) DO NOTHING;

        WITH source_rows AS (
            SELECT DISTINCT ON (identity_id, valid_date)
                   identity_id, valid_date, isin
            FROM etfs
            WHERE identity_id IS NOT NULL AND isin IS NOT NULL
            ORDER BY identity_id, valid_date, updated_at DESC NULLS LAST, created_at DESC NULLS LAST
        ), identifier_rows AS (
            SELECT identity_id, UPPER(isin) AS identifier_value, valid_date AS valid_from,
                   LEAD(valid_date) OVER (PARTITION BY identity_id ORDER BY valid_date) AS valid_to
            FROM source_rows
        )
        INSERT INTO etf_identifiers (
            identity_id, identifier_type, identifier_value, valid_from, valid_to
        )
        SELECT identity_id, 'ISIN', identifier_value, valid_from, valid_to
        FROM identifier_rows
        ON CONFLICT (identity_id, identifier_type, valid_from) DO NOTHING;

        INSERT INTO etf_identifiers (identity_id, identifier_type, identifier_value, valid_from)
        SELECT identity.id, 'ISIN', UPPER(identity.isin),
               COALESCE((SELECT MAX(etf.valid_date) FROM etfs etf WHERE etf.identity_id = identity.id), CURRENT_DATE)
        FROM etf_identities identity
        WHERE identity.isin IS NOT NULL
          AND NOT EXISTS (
              SELECT 1 FROM etf_identifiers identifier
              WHERE identifier.identity_id = identity.id
                AND identifier.identifier_type = 'ISIN'
                AND identifier.valid_to IS NULL
          )
        ON CONFLICT (identity_id, identifier_type, valid_from) DO NOTHING;

        WITH class_rows AS (
            SELECT DISTINCT ON (identity_id, valid_date)
                   identity_id, valid_date, name, currency, dividend_policy, hedged,
                   ter, wkn, data_source, listings
            FROM etfs
            WHERE identity_id IS NOT NULL
            ORDER BY identity_id, valid_date, updated_at DESC NULLS LAST, created_at DESC NULLS LAST
        ), class_versions AS (
            SELECT *, LEAD(valid_date) OVER (PARTITION BY identity_id ORDER BY valid_date) AS valid_to
            FROM class_rows
        )
        INSERT INTO etf_share_class_versions (
            share_class_id, valid_from, valid_to, name, currency, dividend_policy,
            hedged, ter, wkn, data_source, listings
        )
        SELECT versions.identity_id, versions.valid_date, versions.valid_to, versions.name,
               versions.currency, versions.dividend_policy, versions.hedged, versions.ter,
               versions.wkn, versions.data_source, versions.listings
        FROM class_versions versions
        JOIN etf_share_classes share_class ON share_class.identity_id = versions.identity_id
        ON CONFLICT (share_class_id, valid_from) DO NOTHING;

        WITH fund_rows AS (
            SELECT share_class.fund_id, etf.valid_date,
                   COALESCE(MAX(to_jsonb(fund)->>'name'), MAX(etf.name), 'Fund') AS name,
                   COALESCE(MAX(to_jsonb(fund)->>'provider'), MAX(etf.provider)) AS provider,
                   COALESCE(MAX(to_jsonb(fund)->>'base_currency'), MAX(etf.currency)) AS base_currency,
                   MAX(etf.domicile) AS domicile,
                   MAX(etf.benchmark) AS benchmark,
                   MAX(etf.replication_method) AS replication_method,
                   MAX(etf.asset_class) AS asset_class,
                   MAX(etf.sfdr_classification) AS sfdr_classification,
                   MAX(etf.inception_date) AS inception_date,
                   MAX(etf.num_constituents) AS num_constituents
            FROM etfs etf
            JOIN etf_share_classes share_class ON share_class.identity_id = etf.identity_id
            JOIN etf_funds fund ON fund.id = share_class.fund_id
            GROUP BY share_class.fund_id, etf.valid_date
        ), fund_versions AS (
            SELECT *, LEAD(valid_date) OVER (PARTITION BY fund_id ORDER BY valid_date) AS valid_to
            FROM fund_rows
        )
        INSERT INTO etf_fund_versions (
            fund_id, valid_from, valid_to, name, provider, base_currency, domicile,
            benchmark, replication_method, asset_class, sfdr_classification,
            inception_date, num_constituents
        )
        SELECT fund_id, valid_date, valid_to, name, provider, base_currency, domicile,
               benchmark, replication_method, asset_class, sfdr_classification,
               inception_date, num_constituents
        FROM fund_versions
        ON CONFLICT (fund_id, valid_from) DO NOTHING;

        IF to_regclass('public.fund_sizes') IS NOT NULL THEN
            INSERT INTO share_class_snapshots (
                share_class_id, valid_date, currency, shares_outstanding, nav
            )
            SELECT old_size.etf_id, old_size.valid_date,
                   COALESCE(
                       old_size.currency,
                       class_version.currency,
                       fund_version.base_currency,
                       'USD'
                   ),
                   old_size.shares_outstanding, old_size.nav
            FROM fund_sizes old_size
            JOIN etf_share_classes share_class
                ON share_class.identity_id = old_size.etf_id
            LEFT JOIN LATERAL (
                SELECT currency
                FROM etf_share_class_versions version
                WHERE version.share_class_id = share_class.identity_id
                  AND version.valid_from <= old_size.valid_date
                  AND (version.valid_to IS NULL OR version.valid_to > old_size.valid_date)
                ORDER BY version.valid_from DESC
                LIMIT 1
            ) class_version ON TRUE
            LEFT JOIN LATERAL (
                SELECT base_currency
                FROM etf_fund_versions version
                WHERE version.fund_id = share_class.fund_id
                  AND version.valid_from <= old_size.valid_date
                  AND (version.valid_to IS NULL OR version.valid_to > old_size.valid_date)
                ORDER BY version.valid_from DESC
                LIMIT 1
            ) fund_version ON TRUE
            WHERE old_size.shares_outstanding IS NOT NULL OR old_size.nav IS NOT NULL
            ON CONFLICT (share_class_id, valid_date) DO NOTHING;

            INSERT INTO fund_size_snapshots (fund_id, valid_date, fund_size, currency)
                 SELECT share_class.fund_id, old_size.valid_date, MAX(old_size.fund_size),
                     COALESCE(MAX(fund_version.base_currency), MAX(old_size.currency), 'USD')
            FROM fund_sizes old_size
                 JOIN etf_share_classes share_class ON share_class.identity_id = old_size.etf_id
            LEFT JOIN etf_fund_versions fund_version
                ON fund_version.fund_id = share_class.fund_id
             AND fund_version.valid_from <= old_size.valid_date
             AND (fund_version.valid_to IS NULL OR fund_version.valid_to > old_size.valid_date)
                 GROUP BY share_class.fund_id, old_size.valid_date
            ON CONFLICT (fund_id, valid_date) DO NOTHING;

            DROP TABLE fund_sizes;
        END IF;

        DROP TABLE etfs CASCADE;
    END IF;

    IF EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name = 'etf_identities' AND column_name = 'isin'
    ) THEN
        ALTER TABLE etf_identities DROP COLUMN isin;
    END IF;

    IF EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name = 'etf_funds' AND column_name = 'name'
    ) THEN
        ALTER TABLE etf_funds DROP COLUMN name;
        ALTER TABLE etf_funds DROP COLUMN provider;
        ALTER TABLE etf_funds DROP COLUMN base_currency;
    END IF;

    IF EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name = 'etf_share_classes' AND column_name = 'currency'
    ) THEN
        ALTER TABLE etf_share_classes DROP COLUMN currency;
        ALTER TABLE etf_share_classes DROP COLUMN dividend_policy;
        ALTER TABLE etf_share_classes DROP COLUMN hedged;
    END IF;
END $$;

UPDATE etf_share_class_versions
SET listings = (listings::jsonb - 'eodhd_symbol')::json
WHERE listings IS NOT NULL AND listings::jsonb ? 'eodhd_symbol';
UPDATE etf_share_class_versions
SET data_source = NULL
WHERE UPPER(COALESCE(data_source, '')) = 'EODHD';
