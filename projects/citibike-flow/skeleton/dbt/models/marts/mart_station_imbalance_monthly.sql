-- The public mart (contract enforced, P18): one row per (month, station_id) with the
-- station's net flow, peak-hour imbalance and a compare with the same calendar month of
-- the baseline year (var `baseline_year`, P21). Derived from mart_station_hourly_flow,
-- so its totals equal the hourly ones by construction (assert_mart_conserves_trips ties
-- the hourly mart to rpt_reconciliation.clean_rows).
--
-- Scale-free numbers carry the compare (M2c review #1): ridership roughly doubled since
-- 2019, so raw net counts mostly measure growth. `imbalance_ratio` = net / (dep + arr),
-- in [-1, 1]; the peak ratios are the same over weekday 07-09 h and 16-18 h. Commuter
-- stations empty in one peak and refill in the other, so their whole-day ratio sits
-- near 0: the peak ratio changes are the primary "worse than 2019" measure, and
-- `imbalance_rank` orders by the larger absolute peak net (code review #1, #2).
-- `baseline_net_departures` is context only.
--
-- `is_baseline` means year = var `baseline_year` (the one legacy month loaded, P21);
-- the P6 gate uses the era `stage` reports instead. Station attributes cost one extra
-- 2-column scan of fct_trips (`keys`); cheap next to the joins in fct_trips.
--
-- Station attributes come from dim_station_scd2 (one definition of name/coordinates,
-- GBFS coordinates once they exist): the version used by most clean trips of the
-- station in the month, ties by key.
--
-- Baseline match: 2019 trip files use integer station ids, the current era GBFS
-- short_names, so ids can't be joined. Each station is matched to the nearest baseline
-- station of the same calendar month within var `baseline_max_distance_m`
-- (equirectangular distance; ties by distance, then baseline station id). Many-to-one
-- is allowed (a split station maps to its predecessor) and visible in
-- `baseline_match_count`. `baseline_month` is set whenever that month was loaded; the
-- station columns are NULL otherwise, and `baseline_match_status` says why.
{% set by = var('baseline_year') %}
with hourly as (
    select * from {{ ref('mart_station_hourly_flow') }}
),

month_days as (
    select month, count_if(isodow(day) < 6) as weekdays
    from (
        select month, {{ month_calendar_days('month') }} as day
        from (select distinct month from hourly)
    )
    group by month
),

totals as (
    select
        month,
        station_id,
        sum(departures)::bigint as departures,
        sum(arrivals)::bigint as arrivals,
        coalesce(sum(net_departures) filter (
            where day_type = 'weekday' and hour in (7, 8, 9)
        ), 0)::bigint as am_net,
        coalesce(sum(departures + arrivals) filter (
            where day_type = 'weekday' and hour in (7, 8, 9)
        ), 0)::bigint as am_volume,
        coalesce(sum(net_departures) filter (
            where day_type = 'weekday' and hour in (16, 17, 18)
        ), 0)::bigint as pm_net,
        coalesce(sum(departures + arrivals) filter (
            where day_type = 'weekday' and hour in (16, 17, 18)
        ), 0)::bigint as pm_volume
    from hourly
    group by month, station_id
),

keys as (
    select month, start_station_id as station_id, start_station_key as station_version_key
    from {{ ref('fct_trips') }}
    where is_clean
    union all
    select month, end_station_id, end_station_key
    from {{ ref('fct_trips') }}
    where is_clean
),

top_key as (
    select month, station_id, station_version_key
    from keys
    group by month, station_id, station_version_key
    qualify row_number() over (
        partition by month, station_id order by count(*) desc, station_version_key
    ) = 1
),

stations as (
    select
        t.*,
        d.name as station_name,
        d.lat,
        d.lon,
        (t.departures - t.arrivals)::bigint as net_departures,
        round((t.departures - t.arrivals) / nullif(t.departures + t.arrivals, 0), 6)
            as imbalance_ratio,
        round(t.am_net / nullif(md.weekdays, 0), 3) as am_peak_net_per_weekday,
        round(t.pm_net / nullif(md.weekdays, 0), 3) as pm_peak_net_per_weekday,
        round(t.am_net / nullif(t.am_volume, 0), 6) as am_peak_imbalance_ratio,
        round(t.pm_net / nullif(t.pm_volume, 0), 6) as pm_peak_imbalance_ratio,
        greatest(abs(t.am_net), abs(t.pm_net)) as peak_abs_net,
        left(t.month, 4) = '{{ by }}' as is_baseline,
        '{{ by }}' || substr(t.month, 5) as same_month_baseline
    from totals as t
    inner join month_days as md on md.month = t.month
    inner join top_key as k on k.month = t.month and k.station_id = t.station_id
    inner join {{ ref('dim_station_scd2') }} as d
        on d.station_version_key = k.station_version_key
),

baseline_months as (
    select distinct month from stations where is_baseline
),

candidates as (
    select
        c.month,
        c.station_id,
        b.station_id as baseline_station_id,
        6371000 * sqrt(
            power(radians(b.lat - c.lat), 2)
            + power(cos(radians((b.lat + c.lat) / 2)) * radians(b.lon - c.lon), 2)
        ) as distance_m
    from stations as c
    inner join stations as b
        on b.is_baseline and not c.is_baseline and b.month = c.same_month_baseline
),

matches as (
    select *, count(*) over (partition by month, baseline_station_id) as baseline_match_count
    from (
        select *
        from candidates
        where distance_m <= {{ var('baseline_max_distance_m') }}
        qualify row_number() over (
            partition by month, station_id order by distance_m, baseline_station_id
        ) = 1
    )
)

select
    s.month,
    s.station_id,
    s.station_name,
    s.lat,
    s.lon,
    s.departures,
    s.arrivals,
    s.net_departures,
    s.imbalance_ratio,
    s.am_peak_net_per_weekday,
    s.pm_peak_net_per_weekday,
    s.am_peak_imbalance_ratio,
    s.pm_peak_imbalance_ratio,
    row_number() over (
        partition by s.month order by s.peak_abs_net desc, s.station_id
    ) as imbalance_rank,
    s.is_baseline,
    bm.month as baseline_month,
    m.baseline_station_id,
    round(m.distance_m, 1) as baseline_distance_m,
    m.baseline_match_count,
    case
        when s.is_baseline then 'is_baseline'
        when bm.month is null then 'no_baseline_month'
        when m.baseline_station_id is not null then 'matched'
        when s.lat is null or s.lon is null then 'no_coords'
        else 'none_in_range'
    end as baseline_match_status,
    b.net_departures as baseline_net_departures,
    b.imbalance_ratio as baseline_imbalance_ratio,
    b.am_peak_imbalance_ratio as baseline_am_peak_imbalance_ratio,
    b.pm_peak_imbalance_ratio as baseline_pm_peak_imbalance_ratio,
    round(s.imbalance_ratio - b.imbalance_ratio, 6) as imbalance_ratio_change,
    round(s.am_peak_imbalance_ratio - b.am_peak_imbalance_ratio, 6)
        as am_peak_imbalance_ratio_change,
    round(s.pm_peak_imbalance_ratio - b.pm_peak_imbalance_ratio, 6)
        as pm_peak_imbalance_ratio_change
from stations as s
left join baseline_months as bm
    on not s.is_baseline and bm.month = s.same_month_baseline
left join matches as m on m.month = s.month and m.station_id = s.station_id
left join stations as b
    on b.month = s.same_month_baseline and b.station_id = m.baseline_station_id
    and b.is_baseline
