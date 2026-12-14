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
-- Stations (M2b): each side is LEFT-joined to the dim_station_scd2 version valid at
-- `started_at` (DESIGN §1; the end station too) with a range condition. Versions are
-- disjoint (assert_station_versions_disjoint), so at most one matches; if that ever
-- broke, rows would double and `stg_rows = fct_rows` in assert_reconciliation fails
-- loudly. A range join measured ~3x cheaper than ASOF + CASE on 15M trips (P63). `unmatched_station`: an id with no
-- version at that time (P6), only judged when started_at is known (a NULL start is
-- already `bad_duration`). `unknown_station` = a missing id (dockless) or unmatched.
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

stationed as (
    select
        t.*,
        ds.station_version_key as start_station_key,
        ds.attr_source as start_attr_source,
        de.station_version_key as end_station_key,
        de.attr_source as end_attr_source,
        coalesce(
            t.started_at is not null and (
                (t.start_station_id is not null and ds.station_version_key is null)
                or (t.end_station_id is not null and de.station_version_key is null)
            ),
            false
        ) as unmatched_station
    from timed as t
    left join {{ ref('dim_station_scd2') }} as ds
        on ds.short_name = t.start_station_id
        and t.started_at >= ds.valid_from
        and (ds.valid_to is null or t.started_at < ds.valid_to)
    left join {{ ref('dim_station_scd2') }} as de
        on de.short_name = t.end_station_id
        and t.started_at >= de.valid_from
        and (de.valid_to is null or t.started_at < de.valid_to)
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
        start_station_id is null or end_station_id is null or unmatched_station
            as unknown_station,
        outside_month as out_of_month
    from stationed
)

select
    * exclude (started_ambiguous, ended_ambiguous, outside_month),
    not (bad_duration or short_same_station or unknown_station or out_of_month) as is_clean
from flagged
