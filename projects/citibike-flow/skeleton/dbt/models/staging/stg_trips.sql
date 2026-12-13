-- One row per staged trip (current era; legacy mapping lands in M1c and is applied in
-- `stage`, so this model sees one contract). `stage` already trimmed, typed, deduped
-- and flagged `dup_conflict` / `outside_month`; this view adds UTC and DST flags (P51).
-- `month` is the source file's month (hive partition), not derived from started_at.
with src as (
    select
        month,
        ride_id,
        rideable_type,
        member_casual,
        start_station_id,
        start_station_name,
        end_station_id,
        end_station_name,
        start_lat,
        start_lng,
        end_lat,
        end_lng,
        started_at,
        ended_at,
        {{ to_utc('started_at') }} as started_at_utc,
        {{ to_utc('ended_at') }} as ended_at_utc,
        {{ is_dst_gap('started_at') }} or {{ is_dst_gap('ended_at') }} as dst_gap,
        {{ is_dst_ambiguous('started_at') }} as started_ambiguous,
        {{ is_dst_ambiguous('ended_at') }} as ended_ambiguous,
        dup_conflict,
        outside_month
    from read_parquet(
        '{{ var("staged_trips_glob") }}',
        hive_partitioning = true,
        hive_types = {'month': 'VARCHAR'}
    )
)

select *, started_ambiguous or ended_ambiguous as dst_ambiguous
from src
