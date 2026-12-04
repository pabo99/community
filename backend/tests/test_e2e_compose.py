"""Text-level checks of the isolated E2E Compose stack (M1-14b, no YAML dependency).

The file-based checks need e2e/docker-compose.e2e.yml and e2e/e2e.env.
`make test-backend` mounts exactly those two single files read-only (at
/e2e/... in the test container); from a host checkout or CI
(`cd backend && uv run pytest`) they are found under ../e2e. A missing file FAILS
the tests so a broken mount cannot silently reduce coverage.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_COMPOSE = _ROOT / "e2e" / "docker-compose.e2e.yml"
_ENV = _ROOT / "e2e" / "e2e.env"
_DEV_COMPOSE = _ROOT / "docker-compose.yml"
_SERVICES = {"db", "migrate", "api", "frontend", "playwright"}
_ENV_KEYS = {"POSTGRES_DB", "POSTGRES_USER", "POSTGRES_PASSWORD"}


def _read(path: Path) -> str:
    if not path.is_file():
        pytest.fail(
            f"{path} not found. `make test-backend` must mount it read-only into the "
            "test container, or run the tests from a repository checkout (e.g. CI)."
        )
    return path.read_text()


def _compose() -> str:
    return _read(_COMPOSE)


def _code(text: str) -> str:
    """Compose text without comment lines (comments may mention forbidden words)."""
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


def _service_blocks() -> dict[str, str]:
    text = _code(_compose())
    match = re.search(r"^services:\n(.*?)(?=^\S)", text, re.S | re.M)
    assert match, "services section not found"
    parts = re.split(r"^  (\w+):\n", match.group(1), flags=re.M)
    return dict(zip(parts[1::2], parts[2::2], strict=True))


def _block(name: str) -> str:
    return _service_blocks()[name]


# --- Standalone stack, no dev coupling -----------------------------------------


def test_exact_service_set_without_worker_or_scheduler() -> None:
    assert set(_service_blocks()) == _SERVICES


def test_no_published_ports_anywhere() -> None:
    code = _code(_compose())
    assert not re.search(r"^\s*ports:", code, re.M)
    assert not re.search(r"^\s*expose:", code, re.M)


def test_standalone_no_include_extends_or_dev_compose_reference() -> None:
    code = _code(_compose())
    for forbidden in ("include:", "extends:", "docker-compose.yml", "db-data"):
        assert forbidden not in code
    assert not re.search(r"^\s*name:", code, re.M), "the project name must come from -p"
    assert not re.search(r"^\s*container_name:", code, re.M)
    assert not re.search(r"^volumes:", code, re.M), "no top-level (named) volumes"


def test_no_env_file_and_no_root_dotenv_reference() -> None:
    code = _code(_compose())
    assert not re.search(r"^\s*env_file:", code, re.M)
    # `.env` as a path component or file name; `e2e.env` and `.env.example` excepted.
    stripped = code.replace("e2e.env", "").replace(".env.example", "")
    assert not re.search(r"(^|[\s/'\"])\.env\b", stripped, re.M)


def test_dev_compose_does_not_reference_the_e2e_stack() -> None:
    dev = _read(_DEV_COMPOSE)
    for forbidden in ("e2e.env", "docker-compose.e2e", "community-e2e"):
        assert forbidden not in dev


# --- Database ------------------------------------------------------------------


def test_database_is_tmpfs_without_volumes_or_bind_mounts() -> None:
    db = _block("db")
    assert re.search(r"tmpfs:\n\s+- /var/lib/postgresql/data(:|\n)", db)
    assert not re.search(r"^\s*volumes:", db, re.M)
    assert "image: postgres:17" in db  # same major version as development
    assert not re.search(r"^\s*ports:", db, re.M)


def test_all_volumes_are_read_only_inputs_or_artifact_directories() -> None:
    allowed_read_only = {
        "../backend/alembic.ini:/app/alembic.ini:ro",
        "../backend/migrations:/app/migrations:ro",
    }
    artifact_mount = re.compile(
        r"\./(test-results|playwright-report)/\$\{E2E_RUN_ID:\?\}:"
        r"/e2e/(test-results|playwright-report)/\$\{E2E_RUN_ID:\?\}"
    )
    mounts: list[tuple[str, str]] = []
    for name, block in _service_blocks().items():
        match = re.search(r"^    volumes:\n((?:      - .*\n?)+)", block, re.M)
        if match:
            mounts += [(name, m.strip()) for m in re.findall(r"- (.*)", match.group(1))]
    assert {m for _, m in mounts if m.endswith(":ro")} == allowed_read_only
    for name, mount in mounts:
        if not mount.endswith(":ro"):
            assert name == "playwright"
            assert artifact_mount.fullmatch(mount), mount


def test_migrations_are_mounted_read_only_and_init_is_deterministic() -> None:
    migrate = _block("migrate")
    assert "- ../backend/alembic.ini:/app/alembic.ini:ro" in migrate
    assert "- ../backend/migrations:/app/migrations:ro" in migrate
    assert '"alembic upgrade head && python -m app.cli.seed"' in migrate
    assert 'restart: "no"' in migrate
    assert re.search(r"db:\n\s+condition: service_healthy", migrate)
    assert "ENVIRONMENT: test" in migrate
    assert "TEST_AUTH_ENABLED" not in migrate


def test_startup_ordering_uses_health_and_completion_conditions() -> None:
    api = _block("api")
    assert re.search(r"db:\n\s+condition: service_healthy", api)
    assert re.search(r"migrate:\n\s+condition: service_completed_successfully", api)
    assert re.search(r"api:\n\s+condition: service_healthy", _block("frontend"))
    assert re.search(r"frontend:\n\s+condition: service_healthy", _block("playwright"))
    for name in ("db", "api", "frontend"):
        block = _block(name)
        assert "healthcheck:" in block
        assert re.search(r"retries: \d+", block)  # bounded readiness wait


def test_api_dsn_targets_the_e2e_db_service_with_e2e_env_values() -> None:
    dsn = (
        "DATABASE_URL: postgresql+psycopg://${POSTGRES_USER:?}:${POSTGRES_PASSWORD:?}"
        "@db:5432/${POSTGRES_DB:?}"
    )
    assert dsn in _block("api")
    assert dsn in _block("migrate")


# --- Test authentication gate --------------------------------------------------


def test_test_auth_is_enabled_only_on_the_e2e_api_service() -> None:
    code = _code(_compose())
    assert code.count("TEST_AUTH_ENABLED") == 1
    assert 'TEST_AUTH_ENABLED: "true"' in _block("api")
    assert "ENVIRONMENT: test" in _block("api")
    assert len(re.findall(r"ENVIRONMENT: ", code)) == 2  # api and migrate, both "test"
    assert "ENVIRONMENT: test" in _block("migrate")
    assert not re.search(r"\$\{(ENVIRONMENT|TEST_AUTH_ENABLED)", code)


def test_api_runs_without_reload_or_bind_mounts() -> None:
    api = _block("api")
    assert "--reload" not in api
    assert not re.search(r"^\s*volumes:", api, re.M)
    assert not re.search(r"^\s*command:", api, re.M)  # default image command


# --- Frontend, runner and network isolation ------------------------------------


def test_frontend_serves_the_build_with_vite_preview_on_loopback() -> None:
    frontend = _block("frontend")
    assert "dockerfile: ../e2e/frontend.Dockerfile" in frontend
    assert "VITE_API_PROXY_TARGET: http://api:8000" in frontend
    assert "http://127.0.0.1:4173/api/auth/config" in frontend


def test_runner_shares_the_frontend_network_namespace() -> None:
    runner = _block("playwright")
    assert 'network_mode: "service:frontend"' in runner
    assert "E2E_BASE_URL: http://localhost:4173" in runner
    assert not re.search(r"^\s*networks:", runner, re.M)
    assert 'user: "${E2E_UID:?}:${E2E_GID:?}"' in runner
    assert "init: true" in runner


def test_single_internal_network_used_by_all_non_runner_services() -> None:
    code = _code(_compose())
    match = re.search(r"^networks:\n(.*)\Z", code, re.S | re.M)
    assert match
    assert re.search(r"^  e2e:\n    internal: true", match.group(1), re.M)
    assert len(re.findall(r"^  \w+:\n", match.group(1), re.M)) == 1
    for name in _SERVICES - {"playwright"}:
        assert "networks: [e2e]" in _block(name)


def test_no_privileged_host_namespaces_socket_or_sys_admin() -> None:
    code = _code(_compose())
    for forbidden in (
        "privileged",
        "network_mode: host",
        'network_mode: "host"',
        "ipc:",
        "pid:",
        "userns_mode",
        "docker.sock",
        "SYS_ADMIN",
        "cap_add",
        "seccomp",
        "devices:",
    ):
        assert forbidden not in code, forbidden


def test_runner_has_a_dedicated_shared_memory_allocation() -> None:
    match = re.search(r"shm_size: (\d+)(gb|g|mb|m)\b", _block("playwright"))
    assert match, "the runner needs a dedicated shm_size"
    size_mib = int(match.group(1)) * (1024 if match.group(2) in {"gb", "g"} else 1)
    assert size_mib >= 1024


def test_capabilities_dropped_on_every_application_service() -> None:
    for name in _SERVICES - {"db"}:
        block = _block(name)
        assert "cap_drop: [ALL]" in block, name
        assert 'security_opt: ["no-new-privileges:true"]' in block, name


# --- Images and project naming -------------------------------------------------


def test_images_are_tagged_per_run_and_never_latest() -> None:
    code = _code(_compose())
    assert "latest" not in code
    for service, image in {
        "api": "community-e2e-${E2E_RUN_ID:?}-api:${E2E_RUN_ID:?}",
        "frontend": "community-e2e-${E2E_RUN_ID:?}-frontend:${E2E_RUN_ID:?}",
        "playwright": "community-e2e-${E2E_RUN_ID:?}-runner:${E2E_RUN_ID:?}",
    }.items():
        assert f"image: {image}" in _block(service) or (
            service == "api" and f"&api-image {image}" in _block("migrate")
        )
    assert "image: *api-image" in _block("api")  # migrate and api use one image
    for service in ("migrate", "api", "frontend", "playwright"):
        assert "pull_policy: never" in _block(service)


def test_every_resource_carries_the_run_labels() -> None:
    code = _code(_compose())
    assert 'community.e2e: "true"' in code
    assert "community.e2e.run: ${E2E_RUN_ID:?}" in code
    for name in _SERVICES:
        assert "labels:" in _block(name), name


# --- E2E env file --------------------------------------------------------------


def _env_pairs() -> dict[str, str]:
    pairs: dict[str, str] = {}
    for line in _read(_ENV).splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            key, _, value = line.partition("=")
            pairs[key] = value
    return pairs


def test_env_file_has_only_the_allow_listed_synthetic_keys() -> None:
    assert set(_env_pairs()) == _ENV_KEYS
    for key, value in _env_pairs().items():
        assert value, key
        assert value.startswith(("community_e2e", "e2e-only")), key
        assert len(value) <= 32
        assert not re.search(r"ghp_|gho_|github_pat_|-----BEGIN|sk-|AKIA", value)


def test_env_file_shares_no_secret_with_env_example() -> None:
    example = _read(_ROOT / ".env.example")
    secret_values = {
        value
        for line in example.splitlines()
        if "=" in line and not line.startswith("#")
        for key, _, value in [line.partition("=")]
        if value and any(w in key for w in ("SECRET", "PASSWORD", "TOKEN", "KEY"))
    }
    assert secret_values.isdisjoint(_env_pairs().values())
    for key in _env_pairs():
        assert "GITHUB" not in key and "SUPERADMIN" not in key


def test_env_file_is_not_named_like_a_dotenv_file() -> None:
    """Meaningful only on a full checkout or CI.

    Under `make test-backend` only two E2E files are mounted, so `e2e/.env` can
    never exist there and the second assertion is trivially true. The name
    assertion is always effective.
    """
    assert _ENV.name == "e2e.env"
    assert not (_ROOT / "e2e" / ".env").exists()
