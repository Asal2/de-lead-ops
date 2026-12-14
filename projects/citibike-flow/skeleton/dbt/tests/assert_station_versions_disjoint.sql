-- One version per station at any instant: (short_name, valid_from) unique, every
-- interval non-empty, and no version starts before the previous one ends. The ASOF
-- join in fct_trips would otherwise pick between tied rows arbitrarily (P11).
with v as (
    select
        short_name,
        valid_from,
        valid_to,
        lag(valid_to) over (partition by short_name order by valid_from) as prev_to,
        lag(valid_from) over (partition by short_name order by valid_from) as prev_from,
        lag(valid_to is null) over (partition by short_name order by valid_from) as prev_open
    from {{ ref('dim_station_scd2') }}
)

select *
from v
where valid_from is null
   or valid_from >= valid_to
   or valid_from = prev_from
   or prev_open
   or valid_from < prev_to
