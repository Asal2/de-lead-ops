-- One row per month: stage's counts next to dbt's (P12), plus one boolean per
-- reconciliation equation and `month_ok` (P72). These columns are the only definition of
-- the equations: `assert_reconciliation` fails on `not month_ok`, and status.json copies
-- them (citibike_flow.report). An equation with a NULL side is false, never NULL, so a
-- month that is on only one side fails.
--   rows_accounted       file_rows     = staged_rows + null_ride_id + exact + conflict
--   dbt_reads_stage      staged_rows   = stg_rows = fct_rows (dbt read exactly what stage
--                        wrote; the station range joins dropped or doubled nothing)
--   out_of_month_carried outside_month = out_of_month (stage's flag reached the mart)
--   has_mart_rows        the month has rows in mart_station_imbalance_monthly (a month
--                        with no clean trip at all is broken, not quiet)
-- `is_clean` is never NULL, so fct = clean + flagged holds by construction and is not an
-- equation. `gbfs_matched_share` (P6) = share of non-NULL trip station ids (start and
-- end) that are a GBFS short_name on any observed day; assert_station_match_share checks
-- it for current-era months against `min_station_match_share`, which is carried here so
-- a reader sees how close a pass was, as is `baseline_max_distance_m` (P72).
with stg as (
    select month, count(*) as stg_rows
    from {{ ref('stg_trips') }}
    group by month
),

gbfs_ids as (
    select distinct short_name from {{ ref('stg_gbfs') }}
),

sides as (
    select month, start_station_id as station_id from {{ ref('stg_trips') }}
    where start_station_id is not null
    union all
    select month, end_station_id from {{ ref('stg_trips') }}
    where end_station_id is not null
),

matched as (
    select
        s.month,
        round(count(g.short_name) / count(*), 6) as gbfs_matched_share
    from sides as s
    left join gbfs_ids as g on g.short_name = s.station_id
    group by s.month
),

mart_months as (
    select distinct month from {{ ref('mart_station_imbalance_monthly') }}
),

fct as (
    select
        month,
        count(*) as fct_rows,
        count_if(is_clean) as clean_rows,
        count_if(not is_clean) as flagged_rows,
        count_if(bad_duration) as bad_duration,
        count_if(short_same_station) as short_same_station,
        count_if(unknown_station) as unknown_station,
        count_if(start_station_id is null or end_station_id is null) as null_station,
        count_if(unmatched_station) as unmatched_station,
        count_if(start_attr_source = 'trip_file_inferred') as start_inferred,
        count_if(end_attr_source = 'trip_file_inferred') as end_inferred,
        count_if(out_of_month) as out_of_month,
        count_if(dst_ambiguous) as dst_ambiguous,
        count_if(dst_gap) as dst_gap,
        count_if(duration_dst_adjusted) as duration_dst_adjusted,
        count_if(dup_conflict) as dup_conflict
    from {{ ref('fct_trips') }}
    group by month
),

joined as (
    select
        coalesce(r.month, s.month) as month,
        r.era,
        r.file_rows,
        r.staged_rows,
        r.null_ride_id,
        r.exact_duplicates,
        r.conflict_duplicates,
        r.outside_month,
        s.stg_rows,
        f.* exclude (month),
        round(f.unknown_station / nullif(s.stg_rows, 0), 6) as unknown_station_share,
        m.gbfs_matched_share
    from {{ ref('stg_stage_report') }} as r
    full outer join stg as s on s.month = r.month
    left join fct as f on f.month = s.month
    left join matched as m on m.month = s.month
),

checked as (
    select
        *,
        coalesce(
            file_rows = staged_rows + null_ride_id + exact_duplicates + conflict_duplicates,
            false
        ) as rows_accounted,
        coalesce(staged_rows = stg_rows and stg_rows = fct_rows, false) as dbt_reads_stage,
        coalesce(outside_month = out_of_month, false) as out_of_month_carried,
        coalesce(month in (select month from mart_months), false) as has_mart_rows
    from joined
)

select
    *,
    rows_accounted and dbt_reads_stage and out_of_month_carried and has_mart_rows as month_ok,
    cast({{ var('min_station_match_share') }} as double) as min_station_match_share,
    cast({{ var('baseline_max_distance_m') }} as double) as baseline_max_distance_m,
    (select max(dt) from {{ ref('stg_gbfs') }}) as latest_gbfs_dt
from checked
