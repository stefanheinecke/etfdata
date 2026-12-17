DO $$
DECLARE
    fund_row RECORD;
    foreign_key RECORD;
    candidate_id UUID;
BEGIN
    CREATE TEMP TABLE fund_id_remap (
        old_id UUID PRIMARY KEY,
        new_id UUID NOT NULL UNIQUE
    ) ON COMMIT DROP;

    FOR fund_row IN
        SELECT fund.id
        FROM public.etf_funds fund
        JOIN public.etf_identities identity ON identity.id = fund.id
    LOOP
        LOOP
            candidate_id := gen_random_uuid();
            EXIT WHEN NOT EXISTS (
                SELECT 1 FROM public.etf_identities WHERE id = candidate_id
            ) AND NOT EXISTS (
                SELECT 1 FROM public.etf_funds WHERE id = candidate_id
            ) AND NOT EXISTS (
                SELECT 1 FROM pg_temp.fund_id_remap WHERE new_id = candidate_id
            );
        END LOOP;

        INSERT INTO pg_temp.fund_id_remap (old_id, new_id)
        VALUES (fund_row.id, candidate_id);
    END LOOP;

    INSERT INTO public.etf_funds (id, share_classes_complete, created_at)
    SELECT remap.new_id, fund.share_classes_complete, fund.created_at
    FROM public.etf_funds fund
    JOIN pg_temp.fund_id_remap remap ON remap.old_id = fund.id;

    FOR foreign_key IN
        SELECT child_namespace.nspname AS schema_name,
               child_table.relname AS table_name,
               child_column.attname AS column_name
        FROM pg_constraint constraint_row
        JOIN pg_class parent_table
          ON parent_table.oid = constraint_row.confrelid
        JOIN pg_namespace parent_namespace
          ON parent_namespace.oid = parent_table.relnamespace
        JOIN pg_class child_table
          ON child_table.oid = constraint_row.conrelid
        JOIN pg_namespace child_namespace
          ON child_namespace.oid = child_table.relnamespace
        JOIN LATERAL unnest(constraint_row.conkey) WITH ORDINALITY
          AS child_key(attnum, position) ON TRUE
        JOIN LATERAL unnest(constraint_row.confkey) WITH ORDINALITY
          AS parent_key(attnum, position)
          ON parent_key.position = child_key.position
        JOIN pg_attribute child_column
          ON child_column.attrelid = child_table.oid
         AND child_column.attnum = child_key.attnum
        JOIN pg_attribute parent_column
          ON parent_column.attrelid = parent_table.oid
         AND parent_column.attnum = parent_key.attnum
        WHERE constraint_row.contype = 'f'
          AND parent_namespace.nspname = 'public'
          AND parent_table.relname = 'etf_funds'
          AND parent_column.attname = 'id'
    LOOP
        EXECUTE format(
            'UPDATE %I.%I AS child SET %I = remap.new_id '
            'FROM pg_temp.fund_id_remap AS remap WHERE child.%I = remap.old_id',
            foreign_key.schema_name,
            foreign_key.table_name,
            foreign_key.column_name,
            foreign_key.column_name
        );
    END LOOP;

    DELETE FROM public.etf_funds fund
    USING pg_temp.fund_id_remap remap
    WHERE fund.id = remap.old_id;
END $$;