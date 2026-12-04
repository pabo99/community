# E2E workspace (Playwright)

Critical end-to-end suite for the Community platform. It is **independent of the
frontend and backend workspaces**: its own `package.json`, lockfile and Docker
image, and no application code or application image dependencies.

Status: M1-14a (workspace and pinned runner image) and M1-14b (isolated Compose
stack and `make test-e2e`) are implemented. The harness, guards and the first
journeys (M1-14c to M1-14e) and the user documentation (M1-14f) come later. The
specs today are the tooling smoke test and `tests/stack.spec.ts`, which only prove
properties of the isolated stack (no application journeys yet).

## Prerequisites

Docker (with the Compose plugin), GNU Make and Bash. No Node.js, npm or browser is needed on the host.

## Pinned runner image

`Dockerfile` starts from the official Playwright image, pinned by **exact version,
explicit distribution tag and immutable digest**
(`mcr.microsoft.com/playwright:v<version>-noble@sha256:<digest>`). The image ships Node,
system libraries and the browsers, but not the Playwright npm package, which is
installed from `package-lock.json` with `npm ci --ignore-scripts`.

| Item | Value |
| --- | --- |
| `@playwright/test` | `1.65.2` (exact) |
| Base image | `mcr.microsoft.com/playwright:v1.65.2-noble` (Ubuntu 24.04, `linux/amd64` and `linux/arm64`) |
| Browsers used | Chromium only (the image also contains Firefox and WebKit, unused here) |
| Image size | about 2.6 GB (the base is about 2.6 GB; the E2E layer adds about 54 MB) |

### Version coupling

Playwright needs the browser build that matches its npm version. `scripts/check-versions.mjs`
fails the image build, with a clear message, unless all of these agree: exact
versions in `package.json`, the `FROM` line (version + distribution + digest), the
lockfile entries for `@playwright/test`, `playwright` and `playwright-core`, and the
installed package. Its logic is covered by `scripts/check-versions.test.mjs`.

### Upgrading Playwright

Change these together, then rebuild:

1. `package.json`: the exact `@playwright/test` version.
2. `Dockerfile`: the `FROM` tag (`v<same version>-noble`) and its digest
   (`curl -sI -H 'Accept: application/vnd.oci.image.index.v1+json' https://mcr.microsoft.com/v2/playwright/manifests/v<version>-noble`, header `docker-content-digest`).
3. `package-lock.json`: regenerate inside the pinned image (commands below).

## Execution policy

Chromium only; `workers: 1`; `retries: 0` (no blind retries: a failing test is a bug
to fix); `forbidOnly` in CI. Failure diagnostics: trace and screenshot are kept only
for failed tests, video is off, HTML report is written without opening. `baseURL`
comes only from `E2E_BASE_URL` and has **no default**, so tests can never silently
fall back to a development URL.

## Commands (manual acceptance)

All commands run from the repository root. The container runs as **your own uid:gid**,
so every artifact it writes belongs to you and no `sudo` is ever needed.

```bash
# Build the runner (runs the version-coupling check)
docker build -t community-e2e-runner:local e2e

# Create the artifact directories as yourself BEFORE mounting them. If Docker
# creates a missing bind-mount source it is owned by root.
mkdir -p e2e/test-results e2e/playwright-report

run() {
  docker run --rm --init --ipc=host --user "$(id -u):$(id -g)" \
    -v "$PWD/e2e/test-results:/e2e/test-results" \
    -v "$PWD/e2e/playwright-report:/e2e/playwright-report" "$@"
}

run community-e2e-runner:local npm run typecheck        # tsc --noEmit
run community-e2e-runner:local npm run test:scripts     # version-check unit tests
run -v "$PWD/e2e/Dockerfile:/e2e/Dockerfile:ro" \
    community-e2e-runner:local npm run check:versions    # coupling check
run --network none community-e2e-runner:local npm test   # tooling smoke test, no network
```

Regenerate the lockfile inside the pinned image (never with a host npm):

```bash
docker run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp -v "$PWD/e2e:/work" -w /work \
  "$(sed -n 's/^FROM \(.*\)$/\1/p' e2e/Dockerfile)" \
  npm install --package-lock-only --ignore-scripts --no-audit --no-fund
```

## Artifacts

`E2E_RUN_ID` (default `local`; lowercase letters, digits and `-`; starting and ending with a letter or digit; at most 40
characters) separates runs: artifacts go to `test-results/<run id>/` and
`playwright-report/<run id>/`. Concurrent runs therefore never overwrite one
another, and a cleanup can target a single run.

`test-results/`, `playwright-report/`, `blob-report/` and `node_modules/` are
git-ignored. To remove the artifacts of one run, delete only
`e2e/test-results/<run id>` and `e2e/playwright-report/<run id>`; they belong to your
user.

## Running the isolated E2E stack (`make test-e2e`)
```bash
make test-e2e                                   # generated run id
make test-e2e E2E_RUN_ID=my-run                 # explicit run id
make test-e2e E2E_ARGS="tests/tooling.spec.ts"  # Playwright arguments
make e2e-clean RUN=my-run                       # remove the artifacts of ONE run
make e2e-prune                                  # list leftover E2E projects (dry run)
make e2e-prune CONFIRM=1                        # tear them down (project scoped)
make test-e2e-scripts                           # offline tests of the shell scripts (not part of make test-backend)
```
Test split: `make test-backend` runs only the Compose text-level tests
(`backend/tests/test_e2e_compose.py`). The script-level assertions live in
`e2e/scripts/e2e-scripts.test.mjs` and run with `make test-e2e-scripts`, which
`make test-backend` does not include.

`make test-e2e` is the single entry point and works while the development stack is
running. It needs only Docker and Make: no `.env`, no secrets and no published ports.
The exit code is the Playwright runner's exit code (2 for rejected inputs, 130/143
after SIGINT/SIGTERM). Optional inputs: `E2E_RUN_ID`, `E2E_RUN_TIMEOUT` (60 to 3600
seconds, default 900, bounds the runner phase) and `E2E_ARGS`.

### What it does
1. Validates the run id (`^[a-z0-9]([a-z0-9-]{0,38}[a-z0-9])?$`; generated as UTC timestamp plus
   six hex digits when unset), refuses remote Docker endpoints and an already used run id,
   and checks the Compose file with `config -q`.
2. Creates `e2e/test-results/<id>`, `e2e/playwright-report/<id>` and `e2e/logs/<id>` as
   your user (mode 0755), then installs the cleanup trap.
3. Builds the three images with per-run tags: `community-e2e-<id>-api:<id>`,
   `community-e2e-<id>-frontend:<id>`, `community-e2e-<id>-runner:<id>`.
4. Runs the dependency chain and the suite with `docker compose run`.
5. Writes `docker compose logs` per service, `ps -a` and exit codes to `e2e/logs/<id>`,
   then runs `down --volumes --remove-orphans` for that project only and removes only
   those three image references. This also happens after failures, timeouts and signals.

### Stack
| Service | Role |
| --- | --- |
| `db` | `postgres:17` on `tmpfs` (256 MiB), throwaway credentials from `e2e.env`, healthcheck `pg_isready` |
| `migrate` | one shot: `alembic upgrade head && python -m app.cli.seed`; only `alembic.ini` and `migrations/` mounted read-only |
| `api` | backend image, no reload, no bind mounts, `ENVIRONMENT=test`, `TEST_AUTH_ENABLED=true` (this service only), read-only root file system, healthcheck `/health/ready` |
| `frontend` | production build served by `vite preview` on `127.0.0.1:4173`; `/api` proxied to `api` (same origin); healthcheck goes through the proxy and requires `test_auth_enabled: true` |
| `playwright` | pinned runner image; shares the frontend network namespace so the origin is exactly `http://localhost:4173`; runs as your uid:gid; dedicated 1 GiB `shm_size` |
Order: `db` healthy, `migrate` completed successfully, `api` healthy, `frontend`
healthy, runner. There is no worker and no scheduler.

### Isolation guarantees
- `docker-compose.e2e.yml` is standalone: it does not include or extend the development
  file and shares none of its services, networks, volumes or ports. The project name is
  never written in the file; it is always `community-e2e-<run id>`.
- No `ports:`. One `internal` network, so containers (and Chromium) have no external
  egress. No privileged mode, host network, host IPC, Docker socket or `SYS_ADMIN`;
  capabilities are dropped and `no-new-privileges` is set; Docker's default seccomp profile applies.
- Variables come only from the versioned, synthetic `e2e.env` (database name, user and
  password that exist for one run). The root `.env` is never loaded: every Compose call
  passes `--project-directory`, `-f`, `--env-file` and `-p` explicitly, and the project
  directory contains no `.env`.
- **Environment scrub:** every Docker call runs under `env -i` with an allow-list
  (`PATH`, `HOME`, `DOCKER_HOST`/`DOCKER_CONTEXT`/`DOCKER_CONFIG`/`XDG_RUNTIME_DIR` if set,
  and `E2E_RUN_ID`, `E2E_UID`, `E2E_GID`). Ambient `COMPOSE_*`, `DATABASE_URL`,
  `POSTGRES_*`, `TEST_AUTH_ENABLED`, `ENVIRONMENT`, `VITE_*`, `*_BIND_ADDRESS` and
  similar variables are ignored; the script prints only their names. Docker CLI
  configuration files (for example proxy settings) still apply.
- Test authentication is enabled only on the E2E `api`; the application refuses it
  outside `development`/`test`.

### Concurrency
Each run owns one Compose project, one network, one database, three image tags and
three artifact directories, all derived from its run id. Concurrent runs with different
ids do not interfere, and cleaning one never touches another. Two runs must not share
an id (the second is refused).

### Artifacts and cleanup
| Path | Content |
| --- | --- |
| `e2e/logs/<id>/` | `build.log`, `runner.log`, one log per service, `ps.txt`, `result.txt` (exit codes, no environment) |
| `e2e/test-results/<id>/` | traces and screenshots of failed tests |
| `e2e/playwright-report/<id>/` | HTML report |
All three are git-ignored and owned by your user (the runner runs as your uid:gid; no `sudo`
anywhere). `make e2e-clean RUN=<id>` removes exactly those three directories: the id is
validated, symbolic links are never followed (a symlinked run directory or root is refused),
foreign-owned entries stop the cleanup, and a run whose containers still exist is refused.
`make e2e-prune` only lists or tears down projects named `community-e2e-<valid id>` that
carry the `community.e2e` label; the development project can never match. No global
Docker prune is used anywhere.

### Shared memory
The runner has a dedicated `shm_size: 1gb` (no `ipc: host`). `tests/stack.spec.ts` asserts the
size and checks that Chromium loads and screenshots the built application with it. It does not
show that a smaller allocation would fail.

### Not covered yet
Application journeys, the Playwright global guard, test-data fixtures and teardown
(M1-14c to M1-14e), user-facing documentation (M1-14f), CI caching and artifact upload
(M1-15). `vite preview` is a preview server used for tests only.
