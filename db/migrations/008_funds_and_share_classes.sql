CREATE TABLE IF NOT EXISTS etf_funds (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    name VARCHAR(255) NOT NULL,
    provider VARCHAR(50),
    base_currency VARCHAR(3),
    share_classes_complete BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS etf_share_classes (
    identity_id UUID PRIMARY KEY REFERENCES etf_identities(id) ON DELETE CASCADE,
    fund_id UUID NOT NULL REFERENCES etf_funds(id) ON DELETE CASCADE,
    currency VARCHAR(3),
    dividend_policy VARCHAR(20),
    hedged BOOLEAN,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS ix_etf_share_classes_fund_id ON etf_share_classes (fund_id);

CREATE TABLE IF NOT EXISTS share_class_snapshots (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    share_class_id UUID NOT NULL REFERENCES etf_share_classes(identity_id) ON DELETE CASCADE,
    valid_date DATE NOT NULL,
    currency VARCHAR(3) NOT NULL,
    shares_outstanding BIGINT,
    nav NUMERIC(20, 8),
    net_assets NUMERIC(24, 4),
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT idx_share_class_snapshots_class_date UNIQUE (share_class_id, valid_date)
);
CREATE INDEX IF NOT EXISTS ix_share_class_snapshots_share_class_id ON share_class_snapshots (share_class_id);

ALTER TABLE etfs ADD COLUMN IF NOT EXISTS hedged BOOLEAN;
ALTER TABLE fund_sizes ADD COLUMN IF NOT EXISTS fund_id UUID REFERENCES etf_funds(id) ON DELETE CASCADE;
ALTER TABLE fund_sizes ALTER COLUMN etf_id DROP NOT NULL;

INSERT INTO etf_funds (id, name, provider, base_currency, created_at)
SELECT identity.id,
       COALESCE(metadata.name, identity.isin),
       metadata.provider,
       COALESCE(metadata.currency, 'USD'),
       identity.created_at
FROM etf_identities identity
LEFT JOIN LATERAL (
    SELECT name, provider, currency
    FROM etfs
    WHERE identity_id = identity.id
    ORDER BY valid_date DESC
    LIMIT 1
) metadata ON TRUE
ON CONFLICT (id) DO NOTHING;

INSERT INTO etf_share_classes (identity_id, fund_id, currency, dividend_policy, hedged)
SELECT identity.id, identity.id, metadata.currency, metadata.dividend_policy, metadata.hedged
FROM etf_identities identity
LEFT JOIN LATERAL (
    SELECT currency, dividend_policy, hedged
    FROM etfs
    WHERE identity_id = identity.id
    ORDER BY valid_date DESC
    LIMIT 1
) metadata ON TRUE
ON CONFLICT (identity_id) DO NOTHING;

UPDATE fund_sizes fs
SET fund_id = sc.fund_id
FROM etf_share_classes sc
WHERE fs.etf_id = sc.identity_id AND fs.fund_id IS NULL;

INSERT INTO share_class_snapshots (
    share_class_id, valid_date, currency, shares_outstanding, nav, net_assets
)
SELECT fs.etf_id,
       fs.valid_date,
       COALESCE(fs.currency, class.currency, 'USD'),
       fs.shares_outstanding,
       fs.nav,
       CASE
           WHEN fs.shares_outstanding IS NOT NULL AND fs.nav IS NOT NULL
           THEN fs.shares_outstanding * fs.nav
           ELSE NULL
       END
FROM fund_sizes fs
JOIN etf_share_classes class ON class.identity_id = fs.etf_id
WHERE fs.shares_outstanding IS NOT NULL OR fs.nav IS NOT NULL
ON CONFLICT (share_class_id, valid_date) DO NOTHING;

ALTER TABLE fund_sizes DROP COLUMN IF EXISTS shares_outstanding;
ALTER TABLE fund_sizes DROP COLUMN IF EXISTS nav;

CREATE UNIQUE INDEX IF NOT EXISTS idx_fund_sizes_fund_date
    ON fund_sizes (fund_id, valid_date) WHERE fund_id IS NOT NULL;