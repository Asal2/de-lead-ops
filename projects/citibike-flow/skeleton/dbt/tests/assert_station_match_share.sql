-- P6: per month, the share of trip station ids (start and end, NULLs excluded) that are
-- a GBFS short_name on any observed day. Time-free on purpose: it is what the M0 probe
-- measures and it means something before the first GBFS day, where every id matches
-- its own trip_file_inferred version by construction. The threshold comes from the
-- probe (var `min_station_match_share`).
-- Legacy-era months (the 2019 baseline) use integer station ids that predate GBFS
-- short_names, so their share is ~0 by construction: reported, not gated. The era comes
-- from `stage` (the header it mapped), not from a date. A month the report doesn't know
-- (era NULL) is still gated, and assert_reconciliation fails it anyway.
select month, era, gbfs_matched_share
from {{ ref('rpt_reconciliation') }}
where era is distinct from 'legacy'
  and (gbfs_matched_share is null  -- a month with no station id at all is not a pass
       or gbfs_matched_share < {{ var('min_station_match_share') }})
