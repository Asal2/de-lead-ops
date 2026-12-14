-- Which stations empty out or fill up at which hours (DESIGN §1). One row per
-- (month, station_id, day_type, hour) with any activity; clean trips only (P25: clean
-- implies both station ids are known and matched, and both timestamps parse).
--
-- A departure counts at its start station in the local hour and day type of
-- `started_at`; an arrival at its end station in those of `ended_at` (docks fill when
-- bikes come back). `month` is the trip's source-file month, so every clean trip is one
-- departure and one arrival in the same month and assert_mart_conserves_trips can hold
-- exactly: a trip ending after midnight on the last day stays in its file month.
--
-- Built as two `union all` sides and one `group by`: an arrivals-only station gets
-- departures = 0, never NULL (M2c review #5).
--
-- Times are naive NY local (P13). In the fall-back month, hour 1 of that one day holds
-- two clock hours; in the spring month, a trip starting in the gap counts at its naive
-- hour 2 (a local hour that did not exist; it is flagged `dst_gap` in fct_trips).
-- Both Novembers (window and 2019 baseline) contain one fall-back day, so the compare is
-- not biased. Holidays count by weekday (e.g. Thanksgiving is a weekday in both years).
--
-- `days_of_type` = calendar days of that day type in the month, so `avg_net_per_day`
-- compares months with different weekday/weekend mixes.
with clean as (
    select month, start_station_id, end_station_id, started_at, ended_at
    from {{ ref('fct_trips') }}
    where is_clean
),

sides as (
    select
        month,
        start_station_id as station_id,
        hour(started_at) as hour,
        isodow(started_at) >= 6 as is_weekend,
        true as is_departure
    from clean
    union all
    select month, end_station_id, hour(ended_at), isodow(ended_at) >= 6, false
    from clean
),

flow as (
    select
        month,
        station_id,
        case when is_weekend then 'weekend' else 'weekday' end as day_type,
        hour,
        count_if(is_departure) as departures,
        count_if(not is_departure) as arrivals
    from sides
    group by all
),

calendar as (
    select
        month,
        {{ month_calendar_days('month') }} as day
    from (select distinct month from clean)
),

days as (
    select
        month,
        case when isodow(day) >= 6 then 'weekend' else 'weekday' end as day_type,
        count(*) as days_of_type
    from calendar
    group by all
)

select
    f.month,
    f.station_id,
    f.day_type,
    f.hour,
    f.departures,
    f.arrivals,
    f.departures - f.arrivals as net_departures,
    d.days_of_type,
    round((f.departures - f.arrivals) / d.days_of_type, 3) as avg_net_per_day
from flow as f
inner join days as d on d.month = f.month and d.day_type = f.day_type
