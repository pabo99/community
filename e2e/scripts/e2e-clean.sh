#!/usr/bin/env bash
# Removes the artifacts of ONE run: e2e/{test-results,playwright-report,logs}/<id>.
# Usage: e2e-clean.sh <run id>      (make e2e-clean RUN=<run id>)
#
# Safety: strict run-id pattern; only the three fixed roots inside this e2e
# directory; the root and the run directory must be real directories (symlinks
# are refused, never followed); the resolved path must equal the expected one; a
# run whose Compose project still has containers is refused; entries owned by
# another user stop the cleanup (no sudo, no escalation).
set -euo pipefail

SCRIPT_DIR="$(cd -P -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
# shellcheck source=e2e-lib.sh
source "$SCRIPT_DIR/e2e-lib.sh"

die() {
  printf 'e2e-clean: %s\n' "$*" >&2
  exit 2
}

[[ $# -eq 1 ]] || die "usage: e2e-clean.sh <run id>"
id="$1"
e2e_validate_run_id "$id" || die "invalid run id (must match ${E2E_RUN_ID_PATTERN})."

me="$(id -u)"
targets=()
for root in "${E2E_ARTIFACT_ROOTS[@]}"; do
  dir="$(e2e_run_dir "$root" "$id")"
  if [[ -L "$dir" || -L "$(e2e_dir)/$root" ]]; then
    die "$root/$id (or its root) is a symbolic link; refusing to follow it."
  fi
  [[ -e "$dir" ]] || continue
  e2e_run_dir_is_safe "$root" "$id" || die "unsafe path for $root/$id; refusing."
  if [[ -n "$(find -P "$dir" ! -user "$me" -print -quit)" ]]; then
    die "$root/$id contains entries owned by another user; remove them as their owner (this script never escalates privileges)."
  fi
  targets+=("$dir")
done

# Refuse while the run's Compose project still has containers (best effort: only
# when Docker is reachable).
if command -v docker >/dev/null 2>&1; then
  E2E_RUN_ID="$id"
  E2E_UID="$me"
  E2E_GID="$(id -g)"
  e2e_init_env
  if [[ -n "$(e2e_project_containers 2>/dev/null || true)" ]]; then
    die "project $E2E_PROJECT still has containers; wait for it to finish or stop it first."
  fi
fi

if ((${#targets[@]} == 0)); then
  printf 'e2e-clean: nothing to remove for run %s\n' "$id"
  exit 0
fi
for dir in "${targets[@]}"; do
  rm -rf --one-file-system -- "$dir"
  printf 'e2e-clean: removed %s\n' "${dir#"$(e2e_dir)"/}"
done
