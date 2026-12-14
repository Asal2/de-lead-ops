-- P6: per month, the share of trip station ids (start and end, NULLs excluded) that are
-- a GBFS short_name on any observed day. Time-free on purpose: it is what the M0 probe
-- measures and it means something before the first GBFS day, where every id matches
-- its own trip_file_inferred version by construction. The threshold comes from the
-- probe (var `min_station_match_share`).
select month, gbfs_matched_share
from {{ ref('rpt_reconciliation') }}
where gbfs_matched_share is null  -- a month with no station id at all is not a pass
   or gbfs_matched_share < {{ var('min_station_match_share') }}
