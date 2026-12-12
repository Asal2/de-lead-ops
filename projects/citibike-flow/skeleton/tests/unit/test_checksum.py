import duckdb
import pytest

from citibike_flow.checksum import content_checksum


def _con(rows: list[tuple[str, int]]) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.execute("CREATE TABLE t (k VARCHAR, v INTEGER)")
    if rows:
        con.executemany("INSERT INTO t VALUES (?, ?)", rows)
    return con


def test_order_independent() -> None:
    a = content_checksum(_con([("a", 1), ("b", 2)]), "t")
    b = content_checksum(_con([("b", 2), ("a", 1)]), "t")
    assert a == b
    assert a[0] == 2


def test_detects_value_change_and_duplicate() -> None:
    base = content_checksum(_con([("a", 1), ("b", 2)]), "t")
    assert content_checksum(_con([("a", 1), ("b", 3)]), "t") != base
    assert content_checksum(_con([("a", 1), ("b", 2), ("b", 2)]), "t")[0] == 3


def test_empty_and_bad_name() -> None:
    assert content_checksum(_con([]), "t") == (0, "0" * 32)
    with pytest.raises(ValueError):
        content_checksum(_con([]), "t; DROP TABLE t")
