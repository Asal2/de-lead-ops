"""Order-independent content checksum of a DuckDB relation (P11).

Parquet bytes are not deterministic, so two builds are compared by row count plus the sum
of a per-row hash over the normalized row text. Sum is order-independent; the hash is
DuckDB's 64-bit `hash()`, so the DuckDB version is pinned in the lock.
"""

from __future__ import annotations

import re

import duckdb

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*$")


def content_checksum(con: duckdb.DuckDBPyConnection, relation: str) -> tuple[int, str]:
    """Return (row_count, hex digest) for `relation` (a table or view name)."""
    if not _IDENT.match(relation):
        raise ValueError(f"not a plain relation name: {relation!r}")
    # fetchall, not fetchone: DuckDB 2 refuses further work on a connection that still
    # holds an unfinished result, and callers keep using `con` after this.
    rows = con.execute(
        f"""
        SELECT count(*), coalesce(sum(hash(t::VARCHAR)::HUGEINT), 0)
        FROM (SELECT * FROM {relation}) AS t
        """
    ).fetchall()
    if len(rows) != 1:  # pragma: no cover - aggregate always returns a row
        raise RuntimeError("checksum query returned nothing")
    row = rows[0]
    return int(row[0]), format(int(row[1]) % (1 << 128), "032x")
