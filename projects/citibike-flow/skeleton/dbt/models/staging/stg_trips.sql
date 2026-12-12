-- M0 smoke model: proves dbt-core + dbt-duckdb build on Python 3.13 over staged Parquet.
-- M2a replaces it with the full current/legacy contract (P15).
select
    ride_id,
    rideable_type,
    cast(started_at as timestamp) as started_at,
    cast(ended_at as timestamp) as ended_at,
    nullif(trim(start_station_id), '') as start_station_id,
    nullif(trim(end_station_id), '') as end_station_id,
    member_casual
from read_parquet('{{ var("staged_trips_glob") }}')
