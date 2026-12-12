"""Paged S3 ListObjectsV2 parsing and trip-file key classification (DESIGN §2, P9).

Pure functions only: fetching lives in `http.py`, so tests run on fixture XML.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass

_NS = {"s3": "http://s3.amazonaws.com/doc/2006-03-01/"}

# 202509-citibike-tripdata.zip, 202509-citibike-tripdata.csv.zip, 2019-citibike-tripdata.zip,
# JC-202509-citibike-tripdata.csv.zip (Jersey City: out of scope).
_MONTHLY = re.compile(r"^(?P<ym>\d{6})-citibike-tripdata(?:_\d+)?(?:\.csv)?\.zip$")
_YEARLY = re.compile(r"^(?P<y>\d{4})-citibike-tripdata(?:_\d+)?(?:\.csv)?\.zip$")


@dataclass(frozen=True)
class S3Object:
    key: str
    size: int
    last_modified: str
    etag: str


@dataclass(frozen=True)
class ListPage:
    objects: list[S3Object]
    next_token: str | None


def parse_list_page(xml_text: str) -> ListPage:
    """Parse one ListObjectsV2 response. Raises ValueError on an unexpected document."""
    root = ET.fromstring(xml_text)
    if not root.tag.endswith("ListBucketResult"):
        raise ValueError(f"not a ListBucketResult: {root.tag}")
    objects = [
        S3Object(
            key=_text(c, "s3:Key"),
            size=int(_text(c, "s3:Size")),
            last_modified=_text(c, "s3:LastModified"),
            etag=_text(c, "s3:ETag").strip('"'),
        )
        for c in root.findall("s3:Contents", _NS)
    ]
    truncated = (root.findtext("s3:IsTruncated", default="false", namespaces=_NS)) == "true"
    token = root.findtext("s3:NextContinuationToken", default=None, namespaces=_NS)
    if truncated and not token:
        raise ValueError("listing is truncated but has no NextContinuationToken")
    return ListPage(objects=objects, next_token=token if truncated else None)


def _text(el: ET.Element, path: str) -> str:
    value = el.findtext(path, namespaces=_NS)
    if value is None:
        raise ValueError(f"missing {path} in listing entry")
    return value


@dataclass(frozen=True)
class TripFile:
    obj: S3Object
    period: str  # "YYYY-MM" for a monthly file, "YYYY" for a yearly bundle
    yearly: bool


def classify(objects: list[S3Object]) -> list[TripFile]:
    """NYC trip zips only (Jersey City and other keys are ignored), sorted by key."""
    out: list[TripFile] = []
    for o in objects:
        if m := _MONTHLY.match(o.key):
            ym = m["ym"]
            out.append(TripFile(o, f"{ym[:4]}-{ym[4:]}", yearly=False))
        elif m := _YEARLY.match(o.key):
            out.append(TripFile(o, m["y"], yearly=True))
    return sorted(out, key=lambda t: t.obj.key)


def files_for_month(files: list[TripFile], month: str) -> list[TripFile]:
    """Monthly files for `month` (YYYY-MM); falls back to that year's bundle (P9)."""
    monthly = [f for f in files if not f.yearly and f.period == month]
    return monthly or [f for f in files if f.yearly and f.period == month[:4]]
