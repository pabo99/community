#!/usr/bin/env bash
# Shared, side-effect-free helpers for the E2E scripts (M1-14b). Source it; do not
# execute it. Nothing here touches Docker or the file system until a function is
# called.
#
# Rules enforced by tests (e2e-scripts.test.mjs and backend/tests/test_e2e_compose.py):
#  - every Docker call runs under `env -i` with an explicit allow-list;
#  - every Compose call carries --project-directory, -f, --env-file and -p;
#  - cleanup is scoped to one exact project name and exact image references.

E2E_RUN_ID_PATTERN='^[a-z0-9]([a-z0-9-]{0,38}[a-z0-9])?$'
E2E_PROJECT_PREFIX='community-e2e-'
E2E_ARTIFACT_ROOTS=(test-results playwright-report logs)

# Directory that contains the compose file (the parent of scripts/), resolved.
e2e_dir() {
  local here
  here="$(cd -P -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
  printf '%s\n' "$here"
}

# Succeeds only for a strictly valid run id (also a valid Compose project suffix
# and image tag): 1-40 chars, [a-z0-9-], starting and ending with [a-z0-9]
# (no "_", so every derived Docker image repository name is valid).
e2e_validate_run_id() {
  [[ $# -eq 1 && -n "$1" && "$1" =~ $E2E_RUN_ID_PATTERN ]]
}

# UTC timestamp + 6 random hex characters, e.g. 20261203t141500-a1b2c3 (22 chars).
e2e_generate_run_id() {
  local stamp rnd
  stamp="$(date -u +%Y%m%dt%H%M%S)"
  rnd="$(LC_ALL=C od -An -N3 -tx1 /dev/urandom | tr -d ' \n')"
  printf '%s-%s\n' "$stamp" "$rnd"
}

e2e_project_name() {
  e2e_validate_run_id "$1" || return 2
  printf '%s%s\n' "$E2E_PROJECT_PREFIX" "$1"
}

# Exact image references of one run: <repo>:<tag> with the run id as the tag.
e2e_image_refs() {
  e2e_validate_run_id "$1" || return 2
  local svc
  for svc in api frontend runner; do
    printf 'community-e2e-%s-%s:%s\n' "$1" "$svc" "$1"
  done
}

# Prepares E2E_ENV_ARGS, the ONLY environment any Docker process receives. The
# caller's environment is dropped entirely (COMPOSE_*, DATABASE_URL, POSTGRES_*,
# TEST_AUTH_ENABLED, ENVIRONMENT, VITE_*, *_BIND_ADDRESS, GITHUB_OAUTH_*, proxies,
# BUILDX_*, ...); only what the Docker CLI needs to find the daemon is kept.
# Requires E2E_RUN_ID, E2E_UID and E2E_GID to be set by the caller.
e2e_init_env() {
  E2E_ENV_ARGS=("PATH=${PATH}" "HOME=${HOME:-/tmp}"
    "E2E_RUN_ID=${E2E_RUN_ID:?}" "E2E_UID=${E2E_UID:?}" "E2E_GID=${E2E_GID:?}")
  local name
  for name in DOCKER_HOST DOCKER_CONTEXT DOCKER_CONFIG XDG_RUNTIME_DIR; do
    if [[ -n "${!name-}" ]]; then
      E2E_ENV_ARGS+=("${name}=${!name}")
    fi
  done
  E2E_DIR="$(e2e_dir)"
  E2E_PROJECT="$(e2e_project_name "$E2E_RUN_ID")"
  # Complete Compose prefix; callers append the subcommand.
  E2E_COMPOSE_CMD=(env -i "${E2E_ENV_ARGS[@]}" docker compose
    --project-directory "$E2E_DIR"
    -f "$E2E_DIR/docker-compose.e2e.yml"
    --env-file "$E2E_DIR/e2e.env"
    -p "$E2E_PROJECT")
}

e2e_docker() {
  env -i "${E2E_ENV_ARGS[@]}" docker "$@"
}

e2e_compose() {
  "${E2E_COMPOSE_CMD[@]}" "$@"
}

# Names of ambient variables that are ignored (never printed with values).
e2e_ignored_ambient_names() {
  local name
  for name in $(compgen -e); do
    case "$name" in
      COMPOSE_* | DATABASE_URL | TEST_DATABASE_URL | POSTGRES_* | SUPERADMIN_* | \
        TEST_AUTH_ENABLED | ENVIRONMENT | API_PORT | FRONTEND_PORT | *_BIND_ADDRESS | \
        VITE_* | GITHUB_OAUTH_* | DOCKER_BUILDKIT | BUILDX_* | BUILDKIT_*)
        printf '%s\n' "$name"
        ;;
    esac
  done
}

# Resolved artifact directory of one run under one root, e.g. test-results/<id>.
e2e_run_dir() {
  local root="$1" id="$2"
  e2e_validate_run_id "$id" || return 2
  case "$root" in test-results | playwright-report | logs) ;; *) return 2 ;; esac
  printf '%s/%s/%s\n' "$(e2e_dir)" "$root" "$id"
}

# Succeeds when the run directory exists, is a real directory (not a symlink),
# its root is a real directory too, and its resolved path is exactly the
# expected one (no symlinked ancestor inside e2e/).
e2e_run_dir_is_safe() {
  local root="$1" id="$2" dir base resolved
  dir="$(e2e_run_dir "$root" "$id")" || return 1
  base="$(e2e_dir)/$root"
  [[ -d "$base" && ! -L "$base" ]] || return 1
  [[ -d "$dir" && ! -L "$dir" ]] || return 1
  resolved="$(cd -P -- "$dir" && pwd -P)" || return 1
  [[ "$resolved" == "$dir" ]]
}

# Labels-scoped listings for ONE exact project (never a prefix or pattern).
e2e_project_containers() {
  e2e_docker ps -a -q --filter "label=com.docker.compose.project=$E2E_PROJECT"
}
e2e_project_networks() {
  e2e_docker network ls -q --filter "label=com.docker.compose.project=$E2E_PROJECT"
}
e2e_project_volumes() {
  e2e_docker volume ls -q --filter "label=com.docker.compose.project=$E2E_PROJECT"
}

# Removes only the three exact image references of the run, and only if they
# carry the label community.e2e.run=<id> (so a foreign image with a colliding
# name is never removed).
e2e_remove_images() {
  local ref label rc=0
  while IFS= read -r ref; do
    label="$(e2e_docker image inspect --format '{{index .Config.Labels "community.e2e.run"}}' "$ref" 2>/dev/null || true)"
    if [[ "$label" == "$E2E_RUN_ID" ]]; then
      e2e_docker image rm "$ref" >/dev/null || rc=1
    fi
  done < <(e2e_image_refs "$E2E_RUN_ID")
  return "$rc"
}

# Stops and removes the containers, network and volumes of the project, then the
# run's images. Idempotent. Returns non-zero if anything of the project remains.
e2e_teardown_project() {
  local timeout_s="${1:-10}" rc=0
  e2e_compose down --volumes --remove-orphans --timeout "$timeout_s" >/dev/null 2>&1 || true
  e2e_remove_images || rc=1
  if [[ -n "$(e2e_project_containers)" || -n "$(e2e_project_networks)" || -n "$(e2e_project_volumes)" ]]; then
    # One more scoped attempt before reporting residue.
    e2e_compose down --volumes --remove-orphans --timeout "$timeout_s" >/dev/null 2>&1 || true
    if [[ -n "$(e2e_project_containers)" || -n "$(e2e_project_networks)" || -n "$(e2e_project_volumes)" ]]; then
      rc=1
    fi
  fi
  return "$rc"
}
