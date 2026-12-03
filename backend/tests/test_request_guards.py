"""Unit tests for the pure request-header guards."""

from __future__ import annotations

import pytest
from app.auth.request_guards import (
    MAX_CONTENT_TYPE_LENGTH,
    is_allowed_fetch_site,
    is_json_content_type,
)


@pytest.mark.parametrize(
    "value",
    [
        "application/json",
        "Application/JSON",
        "APPLICATION/JSON",
        "  application/json  ",
        "application/json; charset=utf-8",
        "application/json;charset=UTF-8",
        "application/json ;  charset=Utf-8",
        "application/json; CHARSET=utf-8",
        'application/json; charset="utf-8"',
        'application/json; charset="UTF-8"',
    ],
)
def test_json_content_type_accepted(value: str) -> None:
    assert is_json_content_type(value) is True


@pytest.mark.parametrize(
    "value",
    [
        None,
        "",
        "   ",
        "text/plain",
        "text/json",
        "application/x-www-form-urlencoded",
        "multipart/form-data; boundary=x",
        "application/vnd.x+json",
        "application/vnd.api+json",
        "application/json-patch+json",
        "application/jsonp",
        "application/json5",
        "application/jsonx",
        "application/json, text/plain",
        "text/plain, application/json",
        "application/json; charset=iso-8859-1",
        "application/json; charset=utf-16",
        "application/json; charset=",
        "application/json; charset",
        'application/json; charset="utf-8',
        'application/json; charset="utf-8";',
        "application/json;",
        "application/json; charset=utf-8; charset=utf-8",
        "application/json; charset=utf-8; charset=iso-8859-1",
        "application/json; boundary=x",
        "application/json; version=1",
        "application/json; charset =utf-8",
        "application/json; charset= utf-8",
        "application/json; charset=utf-8 x",
        "application/json\x00",
        "application/json\r\nX-Evil: 1",
        "application/json\t; charset=utf-8",
        "application/jsón",
        "application/json; charset=utf-8\x7f",
        "application/json;" + " " * MAX_CONTENT_TYPE_LENGTH,
        "application/json; x=" + "a" * 5000,
        "a" * 5000,
    ],
)
def test_json_content_type_rejected(value: str | None) -> None:
    assert is_json_content_type(value) is False


@pytest.mark.parametrize(
    "values",
    [
        [],
        ["same-origin"],
        ["none"],
        ["SAME-ORIGIN"],
        ["None"],
        ["  same-origin  "],
        ["same-origin", "none"],
    ],
)
def test_fetch_site_allowed(values: list[str]) -> None:
    assert is_allowed_fetch_site(values) is True


@pytest.mark.parametrize(
    "values",
    [
        ["cross-site"],
        ["same-site"],
        ["CROSS-SITE"],
        [""],
        ["   "],
        ["unknown"],
        ["same-origin, cross-site"],
        ["same-origin;x"],
        ["null"],
        ["same-origin", "cross-site"],
        ["cross-site", "same-origin"],
    ],
)
def test_fetch_site_rejected(values: list[str]) -> None:
    assert is_allowed_fetch_site(values) is False
