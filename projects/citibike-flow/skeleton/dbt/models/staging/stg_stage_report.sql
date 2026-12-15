-- One row per staged month from stage_report.json: the counts `stage` saw before dbt
-- (P12). rpt_reconciliation checks dbt's row counts against them. `schema_version` is
-- tested (accepted_values [3]) so a format change fails by name, not as missing counts.
with report as (
    select content::json as j
    from read_text('{{ var("stage_report_path") }}')
),

months as (
    select unnest(json_keys(j, '$.months')) as month_key, j
    from report
)

select
    month_key as month,
    (j ->> 'schema_version')::integer as schema_version,
    j -> 'months' -> month_key ->> 'era' as era,
    (j -> 'months' -> month_key ->> 'file_rows')::bigint as file_rows,
    (j -> 'months' -> month_key ->> 'staged_rows')::bigint as staged_rows,
    (j -> 'months' -> month_key ->> 'null_ride_id')::bigint as null_ride_id,
    (j -> 'months' -> month_key ->> 'exact_duplicates')::bigint as exact_duplicates,
    (j -> 'months' -> month_key ->> 'conflict_duplicates')::bigint as conflict_duplicates,
    (j -> 'months' -> month_key ->> 'outside_month')::bigint as outside_month
from months
