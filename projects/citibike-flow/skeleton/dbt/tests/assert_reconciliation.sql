-- P12: every month reconciles from file rows to what dbt reads. Returns the offending
-- months; any row fails the build. `is distinct from`, not `<>`: a missing count is a
-- failure, never a NULL that slips through.
select *
from {{ ref('rpt_reconciliation') }}
where file_rows is null
   or stg_rows is null
   or file_rows is distinct from
      staged_rows + null_ride_id + exact_duplicates + conflict_duplicates
   or staged_rows is distinct from stg_rows
   or stg_rows is distinct from fct_rows
   or outside_month is distinct from out_of_month
