"""OpenAPI contract of the test login endpoint (documentation only, no database)."""

from __future__ import annotations

import json
from typing import Any

import pytest
from app.config import Settings, get_settings
from app.main import create_app
from app.schemas.auth import AuthConfigResponse, TestAuthLoginRequest
from fastapi import FastAPI
from fastapi.testclient import TestClient

_DB = "postgresql+psycopg://u:SENTINEL_SECRET@127.0.0.1:1/x"
_PATH = "/api/test-auth/login"


def _app(environment: str, enabled: bool) -> FastAPI:
    settings = Settings(database_url=_DB, environment=environment, test_auth_enabled=enabled)
    app = create_app(settings)
    app.openapi_schema = None
    app.dependency_overrides[get_settings] = lambda: settings
    return app


def _resolve(spec: dict[str, Any], node: Any) -> Any:
    if isinstance(node, dict) and "$ref" in node:
        ref = node["$ref"]
        assert ref.startswith("#/components/schemas/"), ref
        return spec["components"]["schemas"][ref.rsplit("/", 1)[1]]
    return node


def _refs(node: Any) -> list[str]:
    if isinstance(node, dict):
        found = [node["$ref"]] if "$ref" in node else []
        return found + [r for v in node.values() for r in _refs(v)]
    if isinstance(node, list):
        return [r for v in node for r in _refs(v)]
    return []


def _check_refs(spec: dict[str, Any], node: Any, seen: set[str]) -> None:
    for ref in _refs(node):
        assert ref.startswith("#/components/schemas/"), ref
        name = ref.rsplit("/", 1)[1]
        assert name in spec["components"]["schemas"], ref
        if name not in seen:
            seen.add(name)
            _check_refs(spec, spec["components"]["schemas"][name], seen)


@pytest.mark.parametrize("environment", ["development", "test"])
def test_enabled_documents_request_body_and_responses(environment: str) -> None:
    spec = _app(environment, True).openapi()
    op = spec["paths"][_PATH]["post"]
    body = op["requestBody"]
    assert body["required"] is True
    assert set(body["content"]) == {"application/json"}
    schema = _resolve(spec, body["content"]["application/json"]["schema"])
    assert schema["properties"]["handle"]["enum"] == ["admin", "user"]
    assert schema["additionalProperties"] is False
    assert schema["required"] == ["handle"]
    assert schema == TestAuthLoginRequest.model_json_schema()

    responses = op["responses"]
    assert set(responses) == {"204", "403", "404", "409", "415", "422"}
    assert "content" not in responses["204"]
    for code, resp in responses.items():
        text = resp["description"].lower()
        assert text.strip()
        for word in ("secret", "token", "password", "cookie value", "sentinel"):
            assert word not in text, (code, text)
        assert "example" not in json.dumps(resp)
    for code in ("403", "404", "409", "415"):
        s = _resolve(spec, responses[code]["content"]["application/json"]["schema"])
        assert s["properties"] == {"detail": {"type": "string", "title": "Detail"}}
        assert s["required"] == ["detail"]
    s422 = _resolve(spec, responses["422"]["content"]["application/json"]["schema"])
    assert s422["title"] == "HTTPValidationError"
    _check_refs(spec, spec["paths"][_PATH], set())


def test_documented_422_matches_real_response() -> None:
    app = _app("development", True)
    spec = app.openapi()
    s422 = _resolve(
        spec,
        spec["paths"][_PATH]["post"]["responses"]["422"]["content"]["application/json"]["schema"],
    )
    item = _resolve(spec, s422["properties"]["detail"]["items"])
    documented = set(item["properties"])
    client = TestClient(app)
    resp = client.post(_PATH, content=b"{bad", headers={"Content-Type": "application/json"})
    assert resp.status_code == 422
    body = resp.json()
    assert set(body) == {"detail"}
    actual = set(body["detail"][0])
    assert {"type", "loc", "msg"} <= actual <= documented
    assert set(item["required"]) == {"loc", "msg", "type"}


def test_security_guards_still_precede_body_and_db() -> None:
    client = TestClient(_app("development", True))
    r = client.post(_PATH, content=b'{"handle":"admin"}')
    assert r.status_code == 415 and "set-cookie" not in r.headers
    r = client.post(
        _PATH,
        json={"handle": "admin"},
        headers={"Sec-Fetch-Site": "cross-site"},
    )
    assert r.status_code == 403 and "set-cookie" not in r.headers


@pytest.mark.parametrize(
    ("environment", "enabled"),
    [("development", False), ("production", False), ("", False), ("whatever", False)],
)
def test_disabled_has_no_test_auth_documentation(environment: str, enabled: bool) -> None:
    spec = _app(environment, enabled).openapi()
    schemas = spec["components"]["schemas"]
    assert _PATH not in spec["paths"]
    assert "TestAuthLoginRequest" not in schemas
    assert "ErrorDetail" not in schemas
    dumped = json.dumps(spec)
    assert "test-auth" not in dumped and "test_auth" not in dumped.replace("test_auth_enabled", "")
    assert "/api/auth/config" in spec["paths"]


def test_auth_config_schema_unchanged_in_both_modes() -> None:
    expected = AuthConfigResponse.model_json_schema()
    for enabled in (True, False):
        spec = _app("development", enabled).openapi()
        schema = spec["components"]["schemas"]["AuthConfigResponse"]
        assert schema == expected
        assert list(schema["properties"]) == ["test_auth_enabled"]
