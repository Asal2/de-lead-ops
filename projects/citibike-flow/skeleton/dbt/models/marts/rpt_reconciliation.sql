-- One row per month: stage's counts next to dbt's (P12). `assert_reconciliation` fails
-- on any month where
--   file_rows     = staged_rows + null_ride_id + exact_duplicates + conflict_duplicates
--   staged_rows   = stg_rows        (dbt reads exactly what stage wrote)
--   outside_month = out_of_month    (stage's flag reached the mart)
--   stg_rows      = fct_rows        (the station ASOF joins dropped or doubled nothing)
-- or where a month is on only one side (NULLs). `is_clean` is never NULL, so
-- fct = clean + flagged holds by construction; the counts are kept for status.json.
-- `gbfs_matched_share` (P6) = share of non-NULL trip station ids (start and end) that
-- are a GBFS short_name on any observed day; assert_station_match_share checks it for
-- current-era months (legacy ids predate GBFS short_names, so they are reported only).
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
)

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
