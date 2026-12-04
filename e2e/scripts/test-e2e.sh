#!/usr/bin/env bash
# Single entry point of the isolated E2E run (`make test-e2e`), M1-14b.
#
#   E2E_RUN_ID=<id>      optional; generated when unset (strict pattern, see e2e-lib.sh)
#   E2E_RUN_TIMEOUT=<s>  optional, 60..3600 (default 900): bound of the runner phase
#   E2E_ARGS="<args>"    optional Playwright arguments (whitespace separated)
#
# Exit status: the Playwright runner's exit code; 2 for rejected inputs; 130/143
# after SIGINT/SIGTERM; otherwise the failing step's status (never 0 after a
# failure). Logs and diagnostics are written BEFORE the stack is torn down and
# the teardown always runs (EXIT trap), including after failures and signals.
set -euo pipefail

SCRIPT_DIR="$(cd -P -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
# shellcheck source=e2e-lib.sh
source "$SCRIPT_DIR/e2e-lib.sh"

BUILD_TIMEOUT=1500
TEARDOWN_TIMEOUT=10

die() {
  printf 'test-e2e: %s\n' "$*" >&2
  exit 2
}

# --- 1. Validate inputs (nothing is created before this passes) ---------------
if [[ "${1-}" == "--" ]]; then shift; fi
args=("$@")
if [[ -n "${E2E_ARGS-}" ]]; then
  read -r -a extra <<<"$E2E_ARGS"
  args+=("${extra[@]}")
fi

E2E_RUN_ID="${E2E_RUN_ID-}"
if [[ -z "$E2E_RUN_ID" ]]; then
  E2E_RUN_ID="$(e2e_generate_run_id)"
fi
e2e_validate_run_id "$E2E_RUN_ID" ||
  die "invalid E2E_RUN_ID: it must match ${E2E_RUN_ID_PATTERN} (lowercase letters, digits and '-', starting and ending with a letter or digit, at most 40 characters)."

RUN_TIMEOUT="${E2E_RUN_TIMEOUT-900}"
[[ "$RUN_TIMEOUT" =~ ^[0-9]{2,4}$ ]] && ((RUN_TIMEOUT >= 60 && RUN_TIMEOUT <= 3600)) ||
  die "invalid E2E_RUN_TIMEOUT: an integer between 60 and 3600 (seconds) is required."

E2E_UID="$(id -u)"
E2E_GID="$(id -g)"
e2e_init_env

[[ -f "$E2E_DIR/e2e.env" && -f "$E2E_DIR/docker-compose.e2e.yml" ]] ||
  die "e2e/e2e.env or e2e/docker-compose.e2e.yml is missing."
command -v docker >/dev/null 2>&1 || die "docker is not installed or not on PATH."
if [[ -n "${DOCKER_HOST-}" && "${DOCKER_HOST}" != unix://* ]]; then
  die "DOCKER_HOST must be a local unix:// socket; remote Docker endpoints are refused."
fi
endpoint="$(e2e_docker context inspect --format '{{.Endpoints.docker.Host}}' 2>/dev/null || true)"
[[ "$endpoint" == unix://* ]] ||
  die "the active Docker context is not a local unix:// endpoint; remote daemons are refused."

ignored="$(e2e_ignored_ambient_names | sort | tr '\n' ' ')"
if [[ -n "${ignored// /}" ]]; then
  printf 'test-e2e: ignoring ambient variables (names only, scrubbed): %s\n' "$ignored" >&2
fi

e2e_compose config -q || die "the E2E Compose configuration is invalid."

# --- 2. Artifact directories (created as the invoking user, never overwritten) ---
for root in "${E2E_ARTIFACT_ROOTS[@]}"; do
  base="$E2E_DIR/$root"
  [[ ! -L "$base" ]] || die "$root is a symbolic link; refusing."
  mkdir -p -- "$base"
  dir="$(e2e_run_dir "$root" "$E2E_RUN_ID")"
  if [[ -e "$dir" || -L "$dir" ]]; then
    die "artifact directory for run '$E2E_RUN_ID' already exists ($root/$E2E_RUN_ID); choose another E2E_RUN_ID or run 'make e2e-clean RUN=$E2E_RUN_ID'."
  fi
  mkdir -m 0755 -- "$dir"
  e2e_run_dir_is_safe "$root" "$E2E_RUN_ID" || die "unsafe artifact directory $root/$E2E_RUN_ID."
done
LOG_DIR="$(e2e_run_dir logs "$E2E_RUN_ID")"

# --- 3. Cleanup (installed BEFORE anything is built) ----------------------------
final_rc=0
child=0
finished=0
started_at="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
runner_rc=""

kill_child() {
  local i
  if ((child > 0)) && kill -0 "$child" 2>/dev/null; then
    kill -TERM "$child" 2>/dev/null || true
    for ((i = 0; i < 40; i++)); do
      kill -0 "$child" 2>/dev/null || break
      sleep 0.5
    done
    kill -KILL "$child" 2>/dev/null || true
  fi
}

collect_diagnostics() {
  local svc cid
  e2e_compose ps -a >"$LOG_DIR/ps.txt" 2>&1 || true
  for svc in db migrate api frontend playwright; do
    e2e_compose logs --no-color --timestamps "$svc" >"$LOG_DIR/$svc.log" 2>&1 || true
  done
  {
    printf 'run_id=%s\nproject=%s\nstarted_at=%s\nfinished_at=%s\nrunner_exit_code=%s\nscript_exit_code=%s\n' \
      "$E2E_RUN_ID" "$E2E_PROJECT" "$started_at" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "${runner_rc:-n/a}" "$final_rc"
    # Value-safe: service label, state and exit code only (never the environment).
    while IFS= read -r cid; do
      [[ -n "$cid" ]] || continue
      e2e_docker inspect --format 'container service={{index .Config.Labels "com.docker.compose.service"}} state={{.State.Status}} exit_code={{.State.ExitCode}} oom_killed={{.State.OOMKilled}}' "$cid" 2>/dev/null || true
    done < <(e2e_project_containers)
  } >"$LOG_DIR/result.txt" 2>&1 || true
}

report_failed_services() {
  printf 'test-e2e: service states of project %s:\n' "$E2E_PROJECT" >&2
  e2e_docker ps -a --filter "label=com.docker.compose.project=$E2E_PROJECT" \
    --format '  {{.Label "com.docker.compose.service"}}: {{.Status}}' >&2 || true
}

finish() {
  ((finished == 0)) || return 0
  finished=1
  set +e
  collect_diagnostics
  if ! e2e_teardown_project "$TEARDOWN_TIMEOUT"; then
    printf 'test-e2e: WARNING: resources of project %s may remain; list containers labelled com.docker.compose.project=%s\n' "$E2E_PROJECT" "$E2E_PROJECT" >&2
    ((final_rc != 0)) || final_rc=1
  fi
  local foreign
  foreign="$(find -P "$E2E_DIR/test-results/$E2E_RUN_ID" "$E2E_DIR/playwright-report/$E2E_RUN_ID" "$LOG_DIR" ! -user "$E2E_UID" -print -quit 2>/dev/null)"
  if [[ -n "$foreign" ]]; then
    printf 'test-e2e: WARNING: artifacts not owned by the current user exist under e2e/*/%s (no privilege escalation is attempted; remove them as their owner).\n' "$E2E_RUN_ID" >&2
  fi
  printf 'test-e2e: run %s finished with status %s; diagnostics in e2e/logs/%s\n' "$E2E_RUN_ID" "$final_rc" "$E2E_RUN_ID" >&2
}

trap 'rc=$?; ((final_rc != 0)) || final_rc=$rc; finish; exit "$final_rc"' EXIT
trap 'final_rc=130; kill_child; exit 130' INT
trap 'final_rc=143; kill_child; exit 143' TERM

# Runs a command in the background with its output teed into a log file, so a
# signal reaches the trap immediately; sets $child and returns its status.
run_logged() {
  local logfile="$1"
  shift
  "$@" > >(tee -a "$logfile") 2>&1 &
  child=$!
  local rc=0
  wait "$child" || rc=$?
  child=0
  return "$rc"
}

printf 'test-e2e: run=%s project=%s\n' "$E2E_RUN_ID" "$E2E_PROJECT" >&2

# --- 4. Build the project-tagged images -----------------------------------------
build_rc=0
run_logged "$LOG_DIR/build.log" timeout --kill-after=10 "$BUILD_TIMEOUT" \
  "${E2E_COMPOSE_CMD[@]}" build api frontend playwright || build_rc=$?
if ((build_rc != 0)); then
  printf 'test-e2e: image build failed (status %s); see e2e/logs/%s/build.log\n' "$build_rc" "$E2E_RUN_ID" >&2
  final_rc=$build_rc
  exit "$final_rc"
fi

# --- 5. Start the dependency chain and run the Playwright suite -------------------
# `run` honours service_healthy / service_completed_successfully for db, migrate,
# api and frontend before the runner starts; the runner's status is the result.
run_rc=0
run_logged "$LOG_DIR/runner.log" timeout --kill-after=10 "$RUN_TIMEOUT" \
  "${E2E_COMPOSE_CMD[@]}" run -T playwright npx playwright test "${args[@]}" || run_rc=$?
runner_rc=$run_rc
if ((run_rc != 0)); then
  if ((run_rc == 124 || run_rc == 137)); then
    printf 'test-e2e: the run exceeded E2E_RUN_TIMEOUT=%ss.\n' "$RUN_TIMEOUT" >&2
  fi
  report_failed_services
  final_rc=$run_rc
  exit "$final_rc"
fi
exit 0
