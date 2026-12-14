-- Station versions (SCD type 2), rebuilt from scratch on every run (P4): no dbt
-- snapshot, no state. Two sources, never overlapping in time:
--
-- gbfs_observed (from the first GBFS day on): gaps-and-islands over *observed* days
-- (days with a GBFS file; P7). Per station, ordered by observed day, a version starts
--   'appear'  at the first sighting, or after >= 3 consecutive observed days without
--             the station (it was retired; a missing file never counts), and
--   'change'  when the normalized attributes (P8) differ from the station's previous
--             sighting. A -> B -> A gives three versions (lag, not group by).
-- An absence of 1-2 observed days is bridged: the version simply continues.
--   valid_from     = first sighting (local midnight; trips are naive local time, P13)
--   observed_after = the change happened in (observed_after, valid_from]: for 'change'
--                    the station's own previous sighting (a bridged absence widens it),
--                    for 'appear' the previous observed day of the feed (NULL on the
--                    feed's first day). A gap day widens it without making a version.
--   valid_to       = the next 'change' version's valid_from; or, once the station has
--                    been missing for 3 observed days, the first of those days (the
--                    station is treated as gone from then on, retroactively); else
--                    NULL (current).
--
-- trip_file_inferred (before the first GBFS day only; P5): per station id and calendar
-- month of started_at, the most frequent name (ties by name) and the median start/end
-- coordinates (5 dp), capacity unknown. Valid for that month, clipped at the first GBFS
-- day. Built from the same trips, so every pre-GBFS trip with an id matches; P6 is
-- therefore measured against GBFS short_names directly (assert_station_match_share).
with gbfs as (
    select
        *,
        md5(concat_ws(
            '|', coalesce(name, ''), coalesce(cast(lat as varchar), ''),
            coalesce(cast(lon as varchar), ''), coalesce(cast(capacity as varchar), '')
        )) as attr_hash
    from {{ ref('stg_gbfs') }}
),

days as (
    select dt, row_number() over (order by dt) as day_idx
    from (select distinct dt from gbfs)
),

bounds as (
    select min(dt) as first_day, max(day_idx) as max_idx from days
),

sightings as (
    select
        g.*,
        d.day_idx,
        lag(d.day_idx) over w as prev_idx,
        lag(g.dt) over w as prev_dt,
        lag(g.attr_hash) over w as prev_hash
    from gbfs as g
    inner join days as d on d.dt = g.dt
    window w as (partition by g.short_name order by d.day_idx)
),

marked as (
    select
        *,
        case
            when prev_idx is null or day_idx - prev_idx > 3 then 'appear'
            when attr_hash <> prev_hash then 'change'
        end as start_kind
    from sightings
),

numbered as (
    select
        *,
        count(start_kind) over (
            partition by short_name order by day_idx rows unbounded preceding
        ) as version_no
    from marked
),

islands as (
    select
        short_name,
        version_no,
        min(dt) as first_seen,
        max(dt) as last_seen,
        min(day_idx) as first_idx,
        max(day_idx) as last_idx,
        arg_min(start_kind, day_idx) as start_kind,
        arg_min(prev_dt, day_idx) as prev_seen,
        arg_min(station_id, day_idx) as station_id,
        arg_min(name, day_idx) as name,
        arg_min(lat, day_idx) as lat,
        arg_min(lon, day_idx) as lon,
        arg_min(capacity, day_idx) as capacity
    from numbered
    group by short_name, version_no
),

gbfs_versions as (
    select
        i.short_name,
        'gbfs_observed' as attr_source,
        cast(i.first_seen as timestamp) as valid_from,
        case
            when lead(i.start_kind) over w = 'change'
                then cast(lead(i.first_seen) over w as timestamp)
            when i.last_idx + 3 <= b.max_idx then cast(gone.dt as timestamp)
        end as valid_to,
        case when i.start_kind = 'change' then i.prev_seen else before.dt end as observed_after,
        i.first_seen,
        i.last_seen,
        i.station_id,
        i.name,
        i.lat,
        i.lon,
        i.capacity
    from islands as i
    cross join bounds as b
    left join days as gone on gone.day_idx = i.last_idx + 1
    left join days as before on before.day_idx = i.first_idx - 1
    window w as (partition by i.short_name order by i.first_idx)
),

trip_sides as (
    select start_station_id as short_name, start_station_name as name,
        start_lat as lat, start_lng as lon, started_at
    from {{ ref('stg_trips') }}
    union all
    select end_station_id, end_station_name, end_lat, end_lng, started_at
    from {{ ref('stg_trips') }}
),

pre_gbfs as (
    select
        s.short_name,
        date_trunc('month', s.started_at) as month_start,
        nullif(regexp_replace(trim(s.name), '\s+', ' ', 'g'), '') as name,
        s.lat,
        s.lon
    from trip_sides as s
    cross join bounds as b
    where s.short_name is not null and s.started_at < b.first_day
),

name_counts as (
    select
        short_name,
        month_start,
        name,
        row_number() over (
            partition by short_name, month_start order by count(*) desc, name nulls last
        ) as rn
    from pre_gbfs
    group by short_name, month_start, name
),

inferred_coords as (
    select
        short_name,
        month_start,
        round(median(lat), 5) as lat,
        round(median(lon), 5) as lon
    from pre_gbfs
    group by short_name, month_start
),

inferred_versions as (
    select
        c.short_name,
        'trip_file_inferred' as attr_source,
        cast(c.month_start as timestamp) as valid_from,
        least(
            cast(c.month_start + interval 1 month as timestamp),
            cast(b.first_day as timestamp)
        ) as valid_to,
        cast(null as date) as observed_after,
        cast(null as date) as first_seen,
        cast(null as date) as last_seen,
        cast(null as varchar) as station_id,
        n.name,
        c.lat,
        c.lon,
        cast(null as integer) as capacity
    from inferred_coords as c
    inner join name_counts as n
        on n.short_name = c.short_name and n.month_start = c.month_start and n.rn = 1
    cross join bounds as b
),

versions as (
    select * from gbfs_versions
    union all
    select * from inferred_versions
)

select
    md5(concat_ws('|', short_name, attr_source, cast(valid_from as varchar)))
        as station_version_key,
    *
from versions
