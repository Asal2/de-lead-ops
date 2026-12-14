{{ config(severity='warn') }}
-- A truncated feed (half the stations missing) for 3 observed days would retire and
-- reopen most stations (P7 churn). Warn when a day lists > 10 % fewer stations than
-- the previous observed day, so the runner looks before that happens.
with per_day as (
    select dt, count(*) as stations
    from {{ ref('stg_gbfs') }}
    group by dt
),

compared as (
    select dt, stations, lag(stations) over (order by dt) as prev_stations
    from per_day
)

select *
from compared
where stations < 0.9 * prev_stations
