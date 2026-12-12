from pathlib import Path

import pytest

from citibike_flow import s3list

FIX = Path(__file__).parent.parent / "fixtures"


def test_parse_page_with_continuation() -> None:
    page = s3list.parse_list_page((FIX / "list_page1.xml").read_text())
    assert page.next_token == "1ab/C+d=="
    assert [o.key for o in page.objects][:2] == [
        "2019-citibike-tripdata.zip",
        "202509-citibike-tripdata.zip",
    ]
    assert page.objects[1].size == 2000
    assert page.objects[1].etag == "e2-3"


def test_last_page_has_no_token() -> None:
    page = s3list.parse_list_page((FIX / "list_page2.xml").read_text())
    assert page.next_token is None
    assert len(page.objects) == 1


def test_truncated_without_token_is_an_error() -> None:
    xml = (
        (FIX / "list_page1.xml")
        .read_text()
        .replace("<NextContinuationToken>1ab/C+d==</NextContinuationToken>", "")
    )
    with pytest.raises(ValueError, match="NextContinuationToken"):
        s3list.parse_list_page(xml)


def test_not_a_listing() -> None:
    with pytest.raises(ValueError, match="ListBucketResult"):
        s3list.parse_list_page("<Error><Code>AccessDenied</Code></Error>")


def test_classify_ignores_jersey_city_and_other_keys() -> None:
    objs = s3list.parse_list_page((FIX / "list_page1.xml").read_text()).objects
    files = s3list.classify(objs)
    assert [(f.period, f.yearly) for f in files] == [("2019", True), ("2025-09", False)]


def test_month_prefers_monthly_file_then_yearly_bundle() -> None:
    objs = s3list.parse_list_page((FIX / "list_page1.xml").read_text()).objects
    files = s3list.classify(objs)
    assert [f.obj.key for f in s3list.files_for_month(files, "2025-09")] == [
        "202509-citibike-tripdata.zip"
    ]
    assert [f.obj.key for f in s3list.files_for_month(files, "2019-09")] == [
        "2019-citibike-tripdata.zip"
    ]
    assert s3list.files_for_month(files, "2024-01") == []
