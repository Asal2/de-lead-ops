-- `stage` dedupes ride_id within a month. A ride listed in two monthly files would count
-- twice in the marts; warn with the ids until the live data says how often it happens.
{{ config(severity = 'warn') }}
select ride_id, min(month) as first_month, max(month) as last_month
from {{ ref('stg_trips') }}
group by ride_id
having min(month) <> max(month)
