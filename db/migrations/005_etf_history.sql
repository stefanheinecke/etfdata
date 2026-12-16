CREATE TABLE IF NOT EXISTS etf_identities (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    isin VARCHAR(12) NOT NULL UNIQUE,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

ALTER TABLE etfs ADD COLUMN IF NOT EXISTS identity_id UUID;
ALTER TABLE etfs ADD COLUMN IF NOT EXISTS valid_date DATE DEFAULT CURRENT_DATE;

INSERT INTO etf_identities (id, isin, created_at)
SELECT e.id, e.isin, COALESCE(e.created_at, CURRENT_TIMESTAMP)
FROM etfs e
WHERE NOT EXISTS (
    SELECT 1 FROM etf_identities i WHERE i.isin = e.isin OR i.id = e.id
)
ON CONFLICT DO NOTHING;

UPDATE etfs e
SET identity_id = i.id
FROM etf_identities i
WHERE e.isin = i.isin AND e.identity_id IS NULL;

UPDATE etfs SET valid_date = CURRENT_DATE WHERE valid_date IS NULL;
ALTER TABLE etfs ALTER COLUMN identity_id SET NOT NULL;
ALTER TABLE etfs ALTER COLUMN valid_date SET NOT NULL;
ALTER TABLE etfs ALTER COLUMN valid_date SET DEFAULT CURRENT_DATE;

DO $$
DECLARE
    constraint_name TEXT;
BEGIN
    FOR constraint_name IN
        SELECT c.conname
        FROM pg_constraint c
        WHERE c.conrelid = 'etfs'::regclass
          AND c.contype = 'u'
          AND pg_get_constraintdef(c.oid) = 'UNIQUE (isin)'
    LOOP
        EXECUTE format('ALTER TABLE etfs DROP CONSTRAINT %I', constraint_name);
    END LOOP;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'etfs'::regclass AND conname = 'idx_etfs_identity_valid_date'
    ) THEN
        ALTER TABLE etfs
            ADD CONSTRAINT idx_etfs_identity_valid_date UNIQUE (identity_id, valid_date);
    END IF;

END $$;

DROP INDEX IF EXISTS ix_etfs_isin;
CREATE INDEX IF NOT EXISTS ix_etfs_isin ON etfs (isin);

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'etfs'::regclass
          AND contype = 'f'
          AND confrelid = 'etf_identities'::regclass
    ) THEN
        ALTER TABLE etfs
            ADD CONSTRAINT fk_etfs_identity FOREIGN KEY (identity_id)
            REFERENCES etf_identities(id) ON DELETE CASCADE;
    END IF;
END $$;

CREATE TABLE IF NOT EXISTS fund_sizes (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    etf_id UUID NOT NULL REFERENCES etf_identities(id) ON DELETE CASCADE,
    valid_date DATE NOT NULL DEFAULT CURRENT_DATE,
    fund_size BIGINT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT idx_fund_sizes_etf_date UNIQUE (etf_id, valid_date)
);

ALTER TABLE fund_sizes ALTER COLUMN id SET DEFAULT gen_random_uuid();

DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_name = 'etfs' AND column_name = 'fund_size'
    ) THEN
        EXECUTE $sql$
            INSERT INTO fund_sizes (id, etf_id, valid_date, fund_size)
            SELECT gen_random_uuid(), identity_id, valid_date, fund_size::BIGINT
            FROM etfs
            WHERE fund_size IS NOT NULL
            ON CONFLICT (etf_id, valid_date) DO UPDATE
            SET fund_size = EXCLUDED.fund_size
        $sql$;
        ALTER TABLE etfs DROP COLUMN fund_size;
    END IF;
END $$;

DO $$
DECLARE
    table_name TEXT;
    foreign_key RECORD;
BEGIN
    FOREACH table_name IN ARRAY ARRAY[
        'holdings', 'allocations', 'performance', 'etf_scores', 'etf_explanations'
    ] LOOP
        IF to_regclass(table_name) IS NULL THEN
            CONTINUE;
        END IF;

        FOR foreign_key IN
            SELECT conname
            FROM pg_constraint
            WHERE conrelid = to_regclass(table_name)
              AND contype = 'f'
              AND confrelid = 'etfs'::regclass
        LOOP
            EXECUTE format('ALTER TABLE %I DROP CONSTRAINT %I', table_name, foreign_key.conname);
        END LOOP;

        IF NOT EXISTS (
            SELECT 1
            FROM pg_constraint c
            WHERE c.conrelid = to_regclass(table_name)
              AND c.contype = 'f'
              AND c.confrelid = 'etf_identities'::regclass
        ) THEN
            EXECUTE format(
                'ALTER TABLE %I ADD CONSTRAINT %I FOREIGN KEY (etf_id) REFERENCES etf_identities(id) ON DELETE CASCADE',
                table_name, 'fk_' || table_name || '_identity'
            );
        END IF;
    END LOOP;
END $$;
