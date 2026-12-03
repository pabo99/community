# E2E workspace (Playwright)

Critical end-to-end suite for the Community platform. It is **independent of the
frontend and backend workspaces**: its own `package.json`, lockfile and Docker
image, and no application code or application image dependencies.

Status (M1-14a): workspace and pinned runner image only. The isolated application
stack (M1-14b), the harness and the first scenarios (M1-14c to M1-14e) and the
user documentation (M1-14f) come in later increments. The only test today is a
tooling smoke test that needs no application services and no network.

## Prerequisites

Docker. No Node.js, npm or browser is needed on the host.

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

`E2E_RUN_ID` (default `local`; lowercase letters, digits, `-`, `_`; at most 40
characters) separates runs: artifacts go to `test-results/<run id>/` and
`playwright-report/<run id>/`. Concurrent runs therefore never overwrite one
another, and a cleanup can target a single run.

`test-results/`, `playwright-report/`, `blob-report/` and `node_modules/` are
git-ignored. To remove the artifacts of one run, delete only
`e2e/test-results/<run id>` and `e2e/playwright-report/<run id>`; they belong to your
user.
