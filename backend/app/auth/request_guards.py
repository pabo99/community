"""Pure request-header checks used to harden state-changing unauthenticated routes.

Side-effect free (no logging, no I/O) so they are trivially unit-testable.

``Content-Type`` policy (``is_json_content_type``): the media type must be exactly
``application/json`` (case-insensitive). The only accepted parameter is a single
``charset`` equal to ``utf-8`` (case-insensitive, optionally in double quotes).
Everything else is rejected: other media types (including ``+json`` suffixes),
multiple comma-separated values, unknown or duplicate parameters, other charsets,
empty/missing values, control or non-ASCII characters, and values longer than
``MAX_CONTENT_TYPE_LENGTH``.

``Sec-Fetch-Site`` policy (``is_allowed_fetch_site``): an absent header is allowed
(non-browser clients do not send it); a present header (trimmed, case-insensitive)
must be ``same-origin`` or ``none``.
"""

from __future__ import annotations

from collections.abc import Sequence

MAX_CONTENT_TYPE_LENGTH = 200
_JSON_MEDIA_TYPE = "application/json"
_ALLOWED_FETCH_SITES = frozenset({"same-origin", "none"})


def _is_plain_ascii(value: str) -> bool:
    return all(" " <= ch <= "~" for ch in value)


def is_json_content_type(value: str | None) -> bool:
    """Return True only for ``application/json`` with valid parameters."""
    if not value or len(value) > MAX_CONTENT_TYPE_LENGTH or not _is_plain_ascii(value):
        return False
    if "," in value:
        return False
    media_type, *params = value.split(";")
    if media_type.strip().lower() != _JSON_MEDIA_TYPE:
        return False
    seen_charset = False
    for param in params:
        name, sep, raw = param.strip().partition("=")
        if not sep or name.lower() != "charset" or seen_charset:
            return False
        seen_charset = True
        if len(raw) >= 2 and raw.startswith('"') and raw.endswith('"'):
            raw = raw[1:-1]
        if raw.lower() != "utf-8":
            return False
    return True


def is_allowed_fetch_site(values: Sequence[str]) -> bool:
    """Return True if no ``Sec-Fetch-Site`` header is present or all are allowed.

    ``values`` are the raw values of every ``Sec-Fetch-Site`` header received
    (empty sequence when the header is absent).
    """
    return all(v.strip().lower() in _ALLOWED_FETCH_SITES for v in values)
