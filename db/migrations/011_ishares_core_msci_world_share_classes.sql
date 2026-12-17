DO $$
DECLARE
    canonical_fund_id UUID;
    class_row RECORD;
    share_class_identity_id UUID;
    old_fund_id UUID;
BEGIN
    SELECT share_class.fund_id
    INTO canonical_fund_id
    FROM etf_identifiers identifier
    JOIN etf_share_classes share_class
      ON share_class.identity_id = identifier.identity_id
    WHERE identifier.identifier_type = 'ISIN'
      AND UPPER(identifier.identifier_value) = 'IE00BKBF6H24'
      AND identifier.valid_to IS NULL
    LIMIT 1;

    IF canonical_fund_id IS NULL THEN
        RAISE EXCEPTION 'Cannot find fund for anchor ISIN IE00BKBF6H24';
    END IF;

    CREATE TEMP TABLE core_world_source_funds (
        fund_id UUID PRIMARY KEY
    ) ON COMMIT DROP;

    FOR class_row IN
        SELECT * FROM (VALUES
            (
                'IE00BD45YS76',
                'iShares Core MSCI World UCITS ETF GBP Hedged (Dist)',
                'GBP', 'Distributing', TRUE, 0.300::NUMERIC
            ),
            (
                'IE00B4L5Y983',
                'iShares Core MSCI World UCITS ETF USD (Acc)',
                'USD', 'Accumulating', FALSE, 0.200::NUMERIC
            ),
            (
                'IE000OHHIBC6',
                'iShares Core MSCI World UCITS ETF USD (Dist)',
                'USD', 'Distributing', FALSE, 0.200::NUMERIC
            )
        ) AS sibling_classes(isin, name, currency, dividend_policy, hedged, ter)
    LOOP
        SELECT identifier.identity_id
        INTO share_class_identity_id
        FROM etf_identifiers identifier
        WHERE identifier.identifier_type = 'ISIN'
          AND UPPER(identifier.identifier_value) = class_row.isin
        ORDER BY (identifier.valid_to IS NULL) DESC, identifier.valid_from DESC
        LIMIT 1;

        IF share_class_identity_id IS NULL THEN
            share_class_identity_id := gen_random_uuid();
            INSERT INTO etf_identities (id, created_at)
            VALUES (share_class_identity_id, CURRENT_TIMESTAMP);
        END IF;

        IF NOT EXISTS (
            SELECT 1 FROM etf_identifiers identifier
            WHERE identifier.identity_id = share_class_identity_id
              AND identifier.identifier_type = 'ISIN'
              AND UPPER(identifier.identifier_value) = class_row.isin
              AND identifier.valid_to IS NULL
        ) THEN
            INSERT INTO etf_identifiers (
                id, identity_id, identifier_type, identifier_value, valid_from
            ) VALUES (
                gen_random_uuid(), share_class_identity_id, 'ISIN', class_row.isin, CURRENT_DATE
            );
        END IF;

        SELECT share_class.fund_id
        INTO old_fund_id
        FROM etf_share_classes share_class
        WHERE share_class.identity_id = share_class_identity_id;

        IF old_fund_id IS NULL THEN
            INSERT INTO etf_share_classes (identity_id, fund_id)
            VALUES (share_class_identity_id, canonical_fund_id);
        ELSIF old_fund_id <> canonical_fund_id THEN
            INSERT INTO pg_temp.core_world_source_funds (fund_id)
            VALUES (old_fund_id)
            ON CONFLICT DO NOTHING;

            UPDATE etf_share_classes
            SET fund_id = canonical_fund_id
            WHERE identity_id = share_class_identity_id;
        END IF;

        UPDATE etf_share_class_versions
        SET valid_to = CURRENT_DATE
        WHERE share_class_id = share_class_identity_id
          AND valid_from < CURRENT_DATE
          AND valid_to IS NULL;

        INSERT INTO etf_share_class_versions (
            share_class_id, valid_from, name, currency, dividend_policy, hedged, ter
        ) VALUES (
            share_class_identity_id, CURRENT_DATE, class_row.name, class_row.currency,
            class_row.dividend_policy, class_row.hedged, class_row.ter
        )
        ON CONFLICT (share_class_id, valid_from) DO UPDATE
        SET name = EXCLUDED.name,
            currency = EXCLUDED.currency,
            dividend_policy = EXCLUDED.dividend_policy,
            hedged = EXCLUDED.hedged,
            ter = EXCLUDED.ter;
    END LOOP;

    UPDATE etf_funds
    SET share_classes_complete = TRUE
    WHERE id = canonical_fund_id;

    UPDATE etf_fund_versions
    SET name = 'iShares Core MSCI World UCITS ETF',
        provider = COALESCE(provider, 'iShares'),
        base_currency = 'USD'
    WHERE fund_id = canonical_fund_id;

    INSERT INTO etf_fund_versions (
        fund_id, valid_from, valid_to, name, provider, base_currency, domicile,
        benchmark, replication_method, asset_class, sfdr_classification,
        inception_date, num_constituents
    )
    SELECT canonical_fund_id, source.valid_from, source.valid_to,
           'iShares Core MSCI World UCITS ETF', COALESCE(source.provider, 'iShares'),
           'USD', source.domicile, source.benchmark, source.replication_method,
           source.asset_class, source.sfdr_classification, source.inception_date,
           source.num_constituents
    FROM etf_fund_versions source
    JOIN pg_temp.core_world_source_funds old_fund ON old_fund.fund_id = source.fund_id
    WHERE NOT EXISTS (
        SELECT 1 FROM etf_fund_versions existing
        WHERE existing.fund_id = canonical_fund_id
          AND existing.valid_from = source.valid_from
    )
    ON CONFLICT (fund_id, valid_from) DO NOTHING;

    INSERT INTO fund_size_snapshots (
        id, fund_id, valid_date, fund_size, currency, created_at
    )
    SELECT gen_random_uuid(), canonical_fund_id, source.valid_date,
           source.fund_size, source.currency, source.created_at
    FROM fund_size_snapshots source
    JOIN pg_temp.core_world_source_funds old_fund ON old_fund.fund_id = source.fund_id
    WHERE NOT EXISTS (
        SELECT 1 FROM fund_size_snapshots existing
        WHERE existing.fund_id = canonical_fund_id
          AND existing.valid_date = source.valid_date
    )
    ON CONFLICT (fund_id, valid_date) DO NOTHING;

    WITH ordered_versions AS (
        SELECT id,
               LEAD(valid_from) OVER (ORDER BY valid_from) AS next_valid_from
        FROM etf_fund_versions
        WHERE fund_id = canonical_fund_id
    )
    UPDATE etf_fund_versions version
    SET valid_to = ordered_versions.next_valid_from
    FROM ordered_versions
    WHERE version.id = ordered_versions.id;

    DELETE FROM etf_funds fund
    USING pg_temp.core_world_source_funds old_fund
    WHERE fund.id = old_fund.fund_id
      AND NOT EXISTS (
          SELECT 1 FROM etf_share_classes share_class
          WHERE share_class.fund_id = fund.id
      );
END $$;