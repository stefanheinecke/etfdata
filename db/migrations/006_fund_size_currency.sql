ALTER TABLE fund_sizes ADD COLUMN IF NOT EXISTS currency VARCHAR(3);

UPDATE fund_sizes fs
SET currency = (
    SELECT upper(left(e.currency, 3))
    FROM etfs e
    WHERE e.identity_id = fs.etf_id
      AND e.valid_date <= fs.valid_date
      AND e.currency IS NOT NULL
    ORDER BY e.valid_date DESC
    LIMIT 1
)
WHERE fs.currency IS NULL;