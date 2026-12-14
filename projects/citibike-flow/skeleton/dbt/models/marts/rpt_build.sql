-- One row: the dbt invocation that wrote this warehouse file (P74). citibike_flow.report
-- reads the warehouse only when this id equals run_results' invocation id *and* that run
-- shows every model it reads as `success`, so another build's tables (a reused or
-- mixed-up file) never pass as this build's numbers. No refs on purpose: a failing test
-- upstream must not skip it, or a reconciliation break would hide its own numbers. Kept
-- out of the content tables so their P11 checksums stay identical across rebuilds.
select '{{ invocation_id }}' as dbt_invocation_id
