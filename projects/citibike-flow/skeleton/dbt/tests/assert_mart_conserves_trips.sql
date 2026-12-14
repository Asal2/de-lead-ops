-- Every clean trip is exactly one departure and one arrival in its file month: per
-- month, each mart's departures and arrivals equal rpt_reconciliation's clean_rows.
-- The monthly mart is checked too (code review #4): it inner-joins station attributes,
-- so a broken key there would drop stations from the public mart. A month on only one
-- side fails (a month with 0 clean trips has no mart rows, hence the coalesce).
with marts as (
    select 'hourly' as mart, month, sum(departures) as departures, sum(arrivals) as arrivals
    from {{ ref('mart_station_hourly_flow') }}
    group by month
    union all
    select 'monthly', month, sum(departures), sum(arrivals)
    from {{ ref('mart_station_imbalance_monthly') }}
    group by month
),

expected as (
    select m.mart, r.month, r.clean_rows
    from {{ ref('rpt_reconciliation') }} as r
    cross join (select 'hourly' as mart union all select 'monthly') as m
)

select coalesce(e.mart, h.mart) as mart, coalesce(e.month, h.month) as month,
    e.clean_rows, h.departures, h.arrivals
from expected as e
full outer join marts as h on h.mart = e.mart and h.month = e.month
where coalesce(h.departures, 0) is distinct from e.clean_rows
   or coalesce(h.arrivals, 0) is distinct from e.clean_rows
