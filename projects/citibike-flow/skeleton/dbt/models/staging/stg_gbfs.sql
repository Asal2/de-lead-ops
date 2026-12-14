-- One row per (observed New York date, station short_name) from the daily GBFS files
-- written by `citibike_flow.gbfs` (already normalized per P8). A date is "observed"
-- exactly when its file exists; a missing file is a gap day, never an absence (P7).
-- No files at all is a build error: the pipeline captures GBFS before it builds.
select
    cast(regexp_extract(filename, 'dt=(\d{4}-\d{2}-\d{2})\.csv\.gz$', 1) as date) as dt,
    short_name,
    nullif(station_id, '') as station_id,
    nullif(name, '') as name,
    cast(nullif(lat, '') as double) as lat,
    cast(nullif(lon, '') as double) as lon,
    cast(nullif(capacity, '') as integer) as capacity
from read_csv(
    '{{ var("gbfs_glob") }}',
    header = true,
    filename = true,
    columns = {
        'short_name': 'VARCHAR', 'station_id': 'VARCHAR', 'name': 'VARCHAR',
        'lat': 'VARCHAR', 'lon': 'VARCHAR', 'capacity': 'VARCHAR'
    }
)
