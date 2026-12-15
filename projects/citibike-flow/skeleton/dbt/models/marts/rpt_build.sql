-- One row: the dbt invocation that wrote this warehouse file (P74), and what it was built
-- from (P77). citibike_flow.report reads the warehouse only when this id equals
-- run_results' invocation id *and* that run shows every model it reads as `success`, so
-- another build's tables (a reused or mixed-up file) never pass as this build's numbers.
-- No refs on purpose: a failing test upstream must not skip it, or a reconciliation break
-- would hide its own numbers. Kept out of the content tables so their P11 checksums stay
-- identical across rebuilds.
--
-- Inputs (P77): `stage_report` is the stage report text this build read (its per-month
-- source refs feed the fingerprint), and `gbfs_days` + `gbfs_digest` cover every GBFS day
-- file the build read: SHA-256 over "date:sha256(file bytes)" lines in date order. Keyed
-- on the date from the file name, never the path, which differs per machine. The files
-- are gzipped with mtime 0 (P11), so the same day gives the same bytes.
with gbfs as (
    select
        regexp_extract(filename, 'dt=(\d{4}-\d{2}-\d{2})\.csv\.gz$', 1) as dt,
        sha256(content) as file_sha256
    from read_blob('{{ var("gbfs_glob") }}')
)

select
    '{{ invocation_id }}' as dbt_invocation_id,
    (select content from read_text('{{ var("stage_report_path") }}')) as stage_report,
    (select count(*) from gbfs) as gbfs_days,
    (
        select sha256(string_agg(dt || ':' || file_sha256, chr(10) order by dt))
        from gbfs
    ) as gbfs_digest
