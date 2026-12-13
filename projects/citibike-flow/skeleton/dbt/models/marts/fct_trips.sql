-- One row per staged trip with the four quality flags (P25). No row is dropped here:
-- marts filter on `is_clean`, and rpt_reconciliation proves
-- stg rows = fct rows = clean rows + flagged rows per month (P12).
--
-- Duration is measured on UTC instants. In the fall-back hour a local time maps to two
-- instants and ICU picks the later one, so a trip that starts in the first pass of that
-- hour and ends in the second reads as negative. Only such impossible negatives are
-- repaired, by reading the start as the earlier instant (+1 h), and
-- `duration_dst_adjusted` says so. A non-negative reading is kept as read, because both
-- readings are possible then. (Reading the end earlier can only shorten a negative.)
-- A DST trip is flagged (`dst_ambiguous`, `dst_gap`), never dropped (criterion 4).
--
-- `unknown_station`: a missing start or end station id (dockless e-bike). M2b extends
-- it to ids with no station version in dim_station_scd2 (P6).
with base as (
    select
        *,
        date_diff('second', started_at_utc, ended_at_utc) as raw_duration_s
    from {{ ref('stg_trips') }}
),

timed as (
    select
        * exclude (raw_duration_s),
        coalesce(raw_duration_s < 0 and started_ambiguous and raw_duration_s + 3600 >= 0, false)
            as duration_dst_adjusted,
        case when duration_dst_adjusted then raw_duration_s + 3600 else raw_duration_s end
            as duration_s
    from base
),

flagged as (
    select
        *,
        cast(started_at as date) as dt,
        hour(started_at) as start_hour,
        isodow(started_at) >= 6 as is_weekend,
        coalesce(duration_s <= 0 or duration_s > 86400, true) as bad_duration,
        coalesce(
            duration_s < 60 and start_station_id = end_station_id, false
        ) as short_same_station,
        start_station_id is null or end_station_id is null as unknown_station,
        outside_month as out_of_month
    from timed
)

select
    * exclude (started_ambiguous, ended_ambiguous, outside_month),
    not (bad_duration or short_same_station or unknown_station or out_of_month) as is_clean
from flagged
