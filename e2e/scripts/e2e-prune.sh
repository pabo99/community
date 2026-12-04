#!/usr/bin/env bash
# Lists (default) or removes leftover E2E projects, e.g. after a killed run.
#   e2e-prune.sh               dry run: list candidate projects
#   CONFIRM=1 e2e-prune.sh     tear them down (project-scoped `down` + the run's
#                              exact images); artifacts are NOT removed (use
#                              e2e-clean.sh per run)
# A candidate is a project whose name is community-e2e-<valid run id> AND that
# has containers or a network labelled community.e2e=true. The development
# project (`community`) can never match. No global Docker prune is ever used.
set -euo pipefail

SCRIPT_DIR="$(cd -P -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
# shellcheck source=e2e-lib.sh
source "$SCRIPT_DIR/e2e-lib.sh"

command -v docker >/dev/null 2>&1 || {
  echo "e2e-prune: docker is not installed." >&2
  exit 2
}
E2E_UID="$(id -u)"
E2E_GID="$(id -g)"
# A syntactically valid placeholder only to build the scrubbed Docker prefix.
E2E_RUN_ID="probe"
e2e_init_env

projects="$(
  {
    e2e_docker ps -a --filter label=community.e2e=true --format '{{.Label "com.docker.compose.project"}}'
    e2e_docker network ls --filter label=community.e2e=true --format '{{.Label "com.docker.compose.project"}}'
  } | sort -u
)"

found=0
while IFS= read -r project; do
  [[ "$project" == "${E2E_PROJECT_PREFIX}"* ]] || continue
  id="${project#"$E2E_PROJECT_PREFIX"}"
  e2e_validate_run_id "$id" || continue
  found=1
  if [[ "${CONFIRM-}" != "1" ]]; then
    printf 'e2e-prune: would remove project %s (CONFIRM=1 to proceed)\n' "$project"
    continue
  fi
  E2E_RUN_ID="$id"
  e2e_init_env
  if e2e_teardown_project 10; then
    printf 'e2e-prune: removed project %s\n' "$project"
  else
    printf 'e2e-prune: WARNING: resources of %s may remain\n' "$project" >&2
  fi
done <<<"$projects"

((found == 1)) || echo "e2e-prune: no leftover E2E projects."
