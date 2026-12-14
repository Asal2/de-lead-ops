-- P12/P72: every month reconciles from file rows to what dbt reads. The equations are
-- the boolean columns of rpt_reconciliation (one definition, also copied into
-- status.json); any month that is not `month_ok` fails the build. A NULL count makes an
-- equation false, so a missing count or a month on one side only fails too.
select *
from {{ ref('rpt_reconciliation') }}
where not month_ok
