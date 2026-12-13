-- One row per month: stage's counts next to dbt's (P12). `assert_reconciliation` fails
-- on any month where
--   file_rows     = staged_rows + null_ride_id + exact_duplicates + conflict_duplicates
--   staged_rows   = stg_rows        (dbt reads exactly what stage wrote)
--   outside_month = out_of_month    (stage's flag reached the mart)
-- or where a month is on only one side (NULLs). fct_trips is a plain projection of
-- stg_trips and `is_clean` is never NULL, so fct = clean + flagged holds by
-- construction and is not re-tested; the counts are kept for status.json (M3c).
with stg as (
    select month, count(*) as stg_rows
    from {{ ref('stg_trips') }}
    group by month
),

fct as (
    select
        month,
        count_if(is_clean) as clean_rows,
        count_if(not is_clean) as flagged_rows,
        count_if(bad_duration) as bad_duration,
        count_if(short_same_station) as short_same_station,
        count_if(unknown_station) as unknown_station,
        count_if(out_of_month) as out_of_month,
        count_if(dst_ambiguous) as dst_ambiguous,
        count_if(dst_gap) as dst_gap,
        count_if(duration_dst_adjusted) as duration_dst_adjusted,
        count_if(dup_conflict) as dup_conflict
    from {{ ref('fct_trips') }}
    group by month
)

select
    coalesce(r.month, s.month) as month,
    r.file_rows,
    r.staged_rows,
    r.null_ride_id,
    r.exact_duplicates,
    r.conflict_duplicates,
    r.outside_month,
    s.stg_rows,
    f.* exclude (month),
    round(f.unknown_station / nullif(s.stg_rows, 0), 6) as unknown_station_share
from {{ ref('stg_stage_report') }} as r
full outer join stg as s on s.month = r.month
left join fct as f on f.month = s.month
