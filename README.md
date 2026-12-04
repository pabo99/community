# community

Community and contributor management platform for omegaUp.

A standalone platform for managing and supporting omegaUp contributors across
programs such as Google Summer of Code, internships, school residencies, and
volunteer initiatives. It complements GitHub and omegaUp rather than replacing
either: GitHub stays the source of truth for contribution work, and omegaUp
stays the source of truth for contest/test activity.

## Documentation

- [Product design](docs/product-design.md) — product scope, concepts, workflows, and the three product areas (personal dashboard, programs, administration).
- [Technical design](docs/technical-design.md) — architecture, stack, and repository shape.
- [Milestone 1](docs/milestone-1.md) — foundation and first-edition plan.
- [Feature backlog](docs/feature-backlog.md) — lightweight, non-committal idea backlog.
- [AGENTS.md](AGENTS.md) — core rules and conventions for contributors and agents.

## Repository structure

The repository follows the shape documented in
[technical-design.md §12](docs/technical-design.md). Directories are created as
each milestone issue delivers its part of the stack:

```text
community/
├── backend/    FastAPI app + worker (same image, different commands)
├── frontend/   Vue 3 + Vite SPA
├── e2e/        Playwright critical-path suite
├── docs/       product/technical/milestone docs
├── docker-compose.yml
├── Makefile
└── .env.example
```

## Local development

The official local environment is Docker Compose. The four-service topology
(`frontend`, `api`, `worker`, `db`) is started by `make up`.

Prerequisites: Docker with the Docker Compose plugin, and GNU Make.

Intended workflow:

```bash
git clone <repo-url>
cd community
cp .env.example .env   # adjust local values; never commit .env
make up                # start the development stack
make logs              # follow service logs
make down              # stop the stack
```

Other stable commands (`make test`, `make migrate`, `make seed`, ...) are
defined in the [Makefile](Makefile). Some delegate to tooling that arrives in
later milestone issues and currently print a short note indicating where that
behavior lands.

### Published ports (loopback by default)

`docker-compose.yml` publishes the API (`API_PORT`, 8000) and the frontend
(`FRONTEND_PORT`, 5173) on `127.0.0.1` only. `db`, `worker` and `scheduler` are
not published.

- Machines on the LAN or remote hosts can no longer reach 5173/8000. A browser on
  the same host (including Docker Desktop and WSL2) keeps working; HMR and the
  OAuth redirect URI `http://localhost:5173/...` are unchanged.
- The frontend port also exposes `/api` through the Vite proxy, so both ports must
  be restricted together.
- Explicit opt-in: set `FRONTEND_BIND_ADDRESS=0.0.0.0` and/or
  `API_BIND_ADDRESS=0.0.0.0` in the shell or `.env`, then recreate the containers
  (maintainer-run), e.g. `FRONTEND_BIND_ADDRESS=0.0.0.0 docker compose up -d --no-deps frontend`.
- **Warning:** with `TEST_AUTH_ENABLED=true`, a non-loopback bind exposes privileged
  demo authentication (the demo admin is a superadmin) to every client that can
  reach the host, also through the Vite proxy.
- This compose file is for development. Production uses its own deployment and
  reverse proxy, and `TEST_AUTH_ENABLED` cannot be enabled outside
  development/test. Loopback binding does not replace session gating: demo
  sessions are additionally rejected by the API itself while test
  authentication is inactive (see "Test authentication").

### End-to-end tests (isolated stack)
`make test-e2e` is the single entry point for the E2E suite. It builds run-tagged
images, starts a **separate** Compose project (`community-e2e-<run id>`) with its
own internal network and a `tmpfs` PostgreSQL, applies the migrations and seeds,
serves the built frontend with `vite preview`, runs Playwright in the pinned runner
image, keeps logs and reports under `e2e/logs/<run id>`, `e2e/test-results/<run id>`
and `e2e/playwright-report/<run id>`, and always tears the stack down. It publishes
no ports, never reads the root `.env`, and never touches the development stack or its
data, so it can run while `make up` is running. `E2E_RUN_ID=<id>` selects the run id
(generated when unset); `make e2e-clean RUN=<id>` removes the artifacts of one run.
The Compose text-level tests run in `make test-backend`; the script-level tests run
only in `make test-e2e-scripts`, which `make test-backend` does not include.
Details, isolation guarantees and limits: [e2e/README.md](e2e/README.md).

### Backend

The `api` service runs the FastAPI backend with hot reload in development.

- Liveness: `GET /health/live` returns `{"status": "alive"}` and never touches the database.
- Readiness: `GET /health/ready` returns `200` when PostgreSQL is reachable and `503` otherwise; it checks no external services.
- API docs: `/docs` (OpenAPI) are available in development and disabled in production.

Run backend checks through Compose: `make test-backend`, `make lint`,
`make format`. With `uv` installed locally you can also run `uv run pytest`
directly from `backend/`. `make test-backend` starts a healthy PostgreSQL and
creates the integration-test database automatically, so no `make up` is needed
first. The Compose configuration tests need `docker-compose.yml`: `make test-backend` mounts only that file and `.env.example` read-only (`.env` is never mounted), and a host checkout or CI running `cd backend && uv run pytest` finds it at `../docker-compose.yml`.

### Authentication

Sign-in uses GitHub OAuth with PostgreSQL-backed server-side sessions. The
browser holds only an opaque, HttpOnly session cookie; the database stores a
SHA-256 hash of the token.

Local setup:

1. Create a GitHub OAuth App (GitHub → Settings → Developer settings → OAuth Apps).
   - Homepage URL: `http://localhost:5173`
   - Authorization callback URL: `http://localhost:5173/api/auth/github/callback`
2. Put the client id/secret in your local `.env` (`GITHUB_OAUTH_CLIENT_ID`,
   `GITHUB_OAUTH_CLIENT_SECRET`). Never commit them.
3. `make up`, open `http://localhost:5173`, and click "Sign in with GitHub".

The frontend always calls the backend via same-origin `/api` paths. In
development, Vite proxies `/api` to the backend (`VITE_API_PROXY_TARGET`,
default `http://api:8000` for Docker; use `http://localhost:8000` for
host-based dev). **In production, a reverse proxy must serve the frontend and
backend under the same origin and route `/api` to the backend**, so the
`SameSite=Lax` session cookie remains first-party. Mutating requests must send
the double-submit CSRF token (from the readable CSRF cookie) in the
`X-CSRF-Token` header.

Authentication is optional for startup: health and non-auth routes work without
OAuth configured; auth endpoints return a clear error until credentials are set.

### Authorization and superadmin bootstrap

Platform roles are stored in the database (`platform_roles`); the only role at
this stage is `superadmin`. Authorization is enforced server-side (admin
endpoints return `401` when anonymous and `403` for authenticated non-admins);
frontend route guards are a UX convenience only.

To grant the initial superadmin:

1. The target user signs in with GitHub at least once (so their Person and
   verified GitHub identity exist).
2. Find their immutable GitHub numeric id: `https://api.github.com/users/<login>`.
3. Add it to `SUPERADMIN_GITHUB_IDS` in your local `.env` (comma-separated for
   multiple). Use numeric ids, never usernames.
4. Run `make bootstrap-admins`.

The command is idempotent and safe to rerun: it grants the role only to the
configured ids, skips ids that have not signed in yet, and never modifies other
roles or users.

### Seeding the standard program catalog

A fresh installation should have the standard program catalog available without
manual data entry. Run:

```bash
make seed
```

This runs the version-controlled seed runner, which applies any pending seeds
that have not yet executed. The standard-catalog seed (`standard_catalog_v1`)
ensures the four standard programs (Google Summer of Code, Professional
Internships, Professional Residencies, Volunteering) and their initial 2026
editions exist:

| Program                   | Slug           | Editions          |
| ------------------------- | -------------- | ----------------- |
| Google Summer of Code     | `gsoc`         | `2026` (annual)   |
| Professional Internships  | `internships`  | `2026-1`, `2026-2`|
| Professional Residencies  | `residencies`  | `2026-1`, `2026-2`|
| Volunteering              | `volunteering` | `2026` (annual)   |

**A seed is not a database reset mechanism.** `make seed` is safe to rerun and
never deletes anything: it inserts only what is missing and never overwrites
administrator-edited names, descriptions, icons, or dates. These are
administrative containers only — no participants, mentors, or projects are
created.

Execution is tracked once per seed in a `seed_executions` table. A seed that has
already executed is a no-op on later runs, so a standard program an administrator
later deletes is **not** silently recreated. Each run takes a PostgreSQL
transaction-level advisory lock and commits its data together with its execution
record, so concurrent `make seed` invocations are safe and a failure rolls the
whole run back (leaving nothing recorded, so it can be retried).

Edition status is a temporal value computed from the edition's dates against the
current UTC date (`upcoming`/`active`/`finished`); it is not stored or set
manually.

### Demo users seed (development/test only)

`make seed` also runs the demo seed `demo_users_v1`, but **only when
`ENVIRONMENT` is exactly `development` or `test`** (case-insensitive; a positive
allow-list). In any other environment (`production`, `staging`, empty, unknown)
the seed command prints `Demo seeds skipped: environment not allowed.`, exits 0,
and does **not** record the seed, so a later run in an allowed environment still
executes it. The seed also re-checks the environment itself and refuses to write.

It creates two synthetic people and nothing else (no programs, editions,
projects, jobs or sessions):

| Display name | Identity (`github`) | Role         |
| ------------ | ------------------- | ------------ |
| Demo Admin   | `demo-admin`        | `superadmin` |
| Demo User    | `demo-user`         | none         |

The identity model only allows the providers `github`, `omegaup` and `discord`
(a database CHECK), so a dedicated provider would need a migration. The demo
identities instead use provider `github` with the **non-numeric**
`provider_user_id` values `demo-admin` / `demo-user`. Real GitHub ids are always
numeric and OAuth login keys identities on that numeric id, so a real account can
never match them. They are recognizable by the `demo-` prefix, the fixed
usernames and the display names above. Ids and `verified_at` are fixed
constants (deterministic).

The seed is insert-only. If a row already exists for a demo id it is adopted only
when it is exactly the expected demo identity; any other state (the id owned by a
different person, extra identities, a role on `demo-user`, the demo username used
under another id) aborts with a conflict error, writes nothing and is not
recorded. It never grants a role to an unrelated person. Like every seed it runs
once (tracked in `seed_executions`) and never deletes data; to regenerate demo
data, add a new versioned seed id (for example `demo_users_v2`).

Seeding does **not** enable any login mechanism: it creates no sessions and does
not turn on test authentication (below). Real superadmins still come from
`SUPERADMIN_GITHUB_IDS` and `bootstrap-admins` (numeric GitHub ids, which never
match the demo ids).

### Test authentication (development/test only)

`TEST_AUTH_ENABLED` (default `false`) enables `POST /api/test-auth/login`, which
logs in as the seeded demo users without GitHub. It exists so the UI and the
future E2E suite can use authenticated and admin screens without live GitHub
OAuth. It is allowed **only** when `ENVIRONMENT` is exactly `development` or
`test` (same allow-list as the demo seed). Compose passes `TEST_AUTH_ENABLED`
(default `false`) to the `api` service only, not to the worker or scheduler.

#### Demo identities and session lifetime

The identities come from the `demo_users_v1` seed (see "Demo users seed" above):

| Handle  | Display name | Username (`github`) | `provider_user_id` | Role         |
| ------- | ------------ | ------------------- | ------------------ | ------------ |
| `admin` | Demo Admin   | `demo-admin`        | `demo-admin`       | `superadmin` |
| `user`  | Demo User    | `demo-user`         | `demo-user`        | none         |

Login resolves these exact identities and never creates users, identities or
roles. Demo sessions last **8 hours** (database `expires_at` and session/CSRF
cookie `Max-Age` 28800); OAuth sessions keep `SESSION_TTL_SECONDS`.

#### Enable (development/test only)

Prerequisites: migrations applied (`make migrate`) and the demo seed applied with
`make seed` (it runs `demo_users_v1` only in `development`/`test`; elsewhere it
skips the seed without recording it). The stack must be running on loopback (the
default, see "Published ports").

```bash
# Recreate ONLY the api container; the variable is passed to the api service only.
TEST_AUTH_ENABLED=true docker compose up -d --no-deps api
```

`.env` is not edited. Compose interpolates `${TEST_AUTH_ENABLED:-false}` from the
shell first and then from the project `.env`, so a shell value overrides `.env`;
if your own `.env` already sets the variable, that value applies whenever the
shell variable is unset (check the result with the verification step below).
Verify:

```bash
curl -s http://127.0.0.1:8000/api/auth/config   # {"test_auth_enabled":true}
curl -i -X POST http://127.0.0.1:8000/api/test-auth/login \
  -H 'Content-Type: application/json' -d '{"handle":"admin"}'   # 204 + cookies
```

Replace `8000` with `API_PORT` if you changed it. The landing page at
`http://localhost:5173` then shows the "Development login" section.

#### Disable

```bash
env -u TEST_AUTH_ENABLED docker compose up -d --no-deps api
```

Confirm `GET /api/auth/config` returns `{"test_auth_enabled":false}`, the login
endpoint returns `404` and the landing page no longer shows the section. If it is
still enabled, `TEST_AUTH_ENABLED` is set to `true` in `.env`. Existing demo
sessions then return `401`; they are not deleted (see the limitations below).

**Warnings**

- Never enable test authentication in production or staging: the API, worker and
  scheduler refuse to start with `TEST_AUTH_ENABLED=true` outside
  `development`/`test`.
- Never publish the ports beyond loopback while it is enabled (see "Published ports").
- The `demo-admin` person is a `superadmin` in any database that contains the
  seed. Never copy or restore a development database into production without
  first removing the `demo_users_v1` data.

#### Security controls

| Control | What it prevents | Where enforced |
| ------- | ---------------- | -------------- |
| Environment allow-list (`development`/`test`) and startup validator | Enabling test authentication in production, staging or an unknown environment | `Settings` (`backend/app/config.py`); shared by API, worker, scheduler and CLIs |
| Router not mounted when inactive | Exposing the login route (and its OpenAPI entry) when disabled | `create_app` (`backend/app/main.py`) |
| Request-time gate | A mounted router or overridden settings accepting logins while inactive (`404`) | `require_test_auth_enabled` (`backend/app/api/test_auth.py`) |
| Exact identity match | Logging in as, or granting a role to, an unrelated person (`404` missing, `409` inconsistent) | `backend/app/services/test_auth.py`, `backend/app/seeds/demo_users.py` |
| Demo-session gate | Existing demo sessions working while the gate is inactive (`401`, fail closed on inconsistent identities) | `get_current_session` (`backend/app/auth/dependencies.py`) |
| 8-hour TTL and cap | Long-lived privileged demo sessions, including those issued with an earlier longer TTL | `backend/app/auth/demo.py`, `get_current_session` |
| Loopback port binding | Reaching the demo login from the LAN | `docker-compose.yml` (`API_BIND_ADDRESS` / `FRONTEND_BIND_ADDRESS`) |
| `Content-Type: application/json` (`415`) and `Sec-Fetch-Site` (`403`) | Browser cross-site (login-CSRF) requests starting a demo session | `backend/app/api/test_auth.py`, `backend/app/auth/request_guards.py` |
| Vite `server.cors: false` | Other localhost origins getting CORS preflights approved by the dev server | `frontend/vite.config.ts` |
| Fixed error messages, no input echo | Leaking submitted values or secrets (such as `DATABASE_URL`) in errors | `parse_login_body`, `Settings` (`hide_input_in_errors`), `DevLoginPanel.vue` |
| OpenAPI absent when disabled | Advertising the login endpoint when it does not exist | Router mounting (above) |

#### Login request details

- **Request:** JSON `{"handle": "admin"}` or `{"handle": "user"}` only. Success
  returns `204 No Content` with the normal session and CSRF cookies (same flags as
  OAuth).
- **Header checks (hardening C):** `Content-Type` must be `application/json`
  (case-insensitive; the only accepted parameter is a single `charset=utf-8`,
  optionally quoted); anything else (missing, empty, `text/plain`, form types,
  `multipart/form-data`, `+json` types, several values, other charsets, unknown or
  repeated parameters) gets `415`. A `Sec-Fetch-Site` header other than
  `same-origin` or `none` (for example `cross-site`, `same-site`, empty, unknown)
  gets `403`. Clients that do not send `Sec-Fetch-Site` (curl, CI, test clients) are
  allowed. Precedence: gate `404`, then `403`, then `415`, then body `422`. A
  rejected request never reaches body parsing, identity lookup or session creation
  and sets no cookie. `422` bodies never echo submitted values.
- **Errors:** `404` if the gate is inactive or the demo seed has not been run;
  `409` if the demo identities are inconsistent (for example admin without
  `superadmin`, user with a role, extra identities). No session or cookie is issued.
- **OpenAPI:** while enabled, `/docs` documents the request body and the `204`,
  `403`, `404`, `409`, `415` and `422` responses. The request body is inline, not a
  named component.
- `GET /api/auth/config` is always available and returns only
  `{"test_auth_enabled": true|false}` (true only if enabled and allowed).

#### Demo session authorization

The same gate (`Settings.is_test_auth_active`: flag on **and** environment
`development`/`test`) governs existing demo sessions. A session whose person has
the exact `github` identity `demo-admin`/`demo-user` is answered `401` (identical
to an anonymous request) whenever the gate is inactive, for example after
disabling the flag and recreating the API. The rejection performs no writes:
cookies are not cleared and no session row is deleted, so logout with a demo
session also returns `401` while the gate is closed. Real GitHub OAuth sessions are
never affected. With the gate active, a demo session is capped at 8 hours from the
row's `created_at` (database clock; `expires_at` uses the application clock),
which also covers sessions issued earlier with the full session TTL (default 14 days), without modifying
rows, and is re-verified against the exact seed rules (`401` if inconsistent).
Rejections log one fixed `WARNING` on `app.auth`
(`demo_session_rejected reason=...`) with no identifiers.

#### Vite CORS disabled

`server.cors: false` in `frontend/vite.config.ts`. The app is same-origin through
the `/api` proxy, so pages or tools on other origins (other `localhost` ports,
Storybook, other local apps) can no longer get a CORS preflight approved by the dev
server. HMR, host binding, `allowedHosts` and the proxy are unchanged. Cross-origin
development tools must go through the proxy or use an explicit local `server.cors`
override. The change takes effect when the dev server restarts (Vite restarts itself
when `vite.config.ts` changes; otherwise restart the `frontend` container).

#### Development login UI

The landing page shows a "Development login" section (Demo Admin / Demo User) only
when `GET /api/auth/config` returns exactly `{"test_auth_enabled": true}` and the
visitor is not signed in. "Sign in with GitHub" remains the primary option. There is
no frontend flag: the backend is the sole source of truth, and any configuration
failure or malformed response hides the section silently. Only the two predefined
handles can be sent, and a second click is ignored while a login is pending.
Failures show a fixed message in the section (`404` seed missing, `409`
inconsistent demo accounts, `403`/`415`/`422` rejected, otherwise "could not sign
in") and the user stays signed out. After success the user stays on `/` with the
session refreshed; sign out uses the normal logout.

#### Limitations

- Loopback binding limits network reachability only. It does not stop a browser
  on the same machine from sending requests to `localhost`. Vite still proxies
  requests to an API that has no CORS/Origin check; browsers that send
  `Sec-Fetch-Site` are stopped by the header checks, and the JSON `Content-Type`
  requirement plus the disabled Vite CORS cover older browsers that do not send it
  (for example Safari before 16.4, Firefox before 90). Non-browser local processes
  (curl, scripts) can log in while the flag is on, and same-origin scripts (XSS)
  are out of scope. A possible follow-up, not implemented, is an API-side `Origin`
  check.
- Sessions rejected only because the gate was inactive are not revoked: if the gate
  is reopened they work again until they expire or exceed the 8-hour cap. There is
  no automatic cleanup of demo sessions.
- The demo seed runs once; deleted demo users are not recreated (add a new
  versioned seed id to regenerate).
- `Settings` is shared, so a disallowed `TEST_AUTH_ENABLED` also stops the worker
  and scheduler from starting.

#### Manual vs automated verification

Which parts of M1-13 were accepted manually by the maintainer and which are covered
only by automated tests is recorded in
[docs/milestone-1.md](docs/milestone-1.md#m1-13--add-seeddemo-data-and-test-authentication-support).

### Deleting programs and editions

Superadmins can delete programs and editions from the administration UI (a
discreet Delete action on each program row, the program detail screen, and the
edition detail screen) or via the admin API. Deletion is **empty-only** and
enforced in the backend inside a transaction:

- A program can be deleted only when it has **no editions** (standard programs
  included — there is no special permanent-protection rule; an empty standard
  program is deletable).
- An edition can be deleted only when it has **no projects, participants, or
  mentors**.

Attempting to delete a non-empty program/edition returns `409 Conflict` and the
UI shows the reason. Deletion never cascades business data. Because deletion is
tracked against the once-only seed execution record above, a deleted standard
program stays deleted even if `make seed` runs again.

### Development-only data cleanup

Early development left a couple of obsolete program rows behind. A **dev-only**,
tightly-scoped cleanup command can remove exactly those known records
(slugs `2026` and `internship`) and nothing else:

```bash
# Inspect what would be removed (default: dry run, deletes nothing)
docker compose exec api python -m app.cli.cleanup_dev_programs

# Actually delete, after reviewing the report
docker compose exec api python -m app.cli.cleanup_dev_programs --confirm
```

This command is a controlled maintenance tool, not part of normal operation. It
only ever targets the exact obsolete slugs, refuses to touch standard programs,
refuses to delete anything that has dependent business data, defaults to a dry
run, and requires `--confirm` to act. It must never run automatically — not at
startup, not in migrations, and not during deployment.

### Worker

The `worker` service runs `python -m app.cli.worker` from the backend image. It
polls the PostgreSQL `jobs` table, claims one job at a time, runs the handler
registered for its type, and records the result. Idle polling waits
`WORKER_POLL_INTERVAL_SECONDS` between checks. The production handler registry
contains the deterministic demo handler (see [Demo job](#demo-job)).

Optional configuration (all have defaults; see `.env.example`):

| Variable | Default | Meaning |
|---|---|---|
| `WORKER_ID` | `host:pid` | Identifier stored in `jobs.locked_by` and logs |
| `WORKER_POLL_INTERVAL_SECONDS` | `2.0` | Wait between polls when the queue is empty |
| `WORKER_RECOVERY_INTERVAL_SECONDS` | `60.0` | How often stale `running` jobs are recovered |
| `WORKER_DB_BACKOFF_BASE_SECONDS` | `1.0` | First delay after a database failure (doubles each time) |
| `WORKER_DB_BACKOFF_CAP_SECONDS` | `30.0` | Maximum database-failure delay |
| `WORKER_LOG_LEVEL` | `INFO` | Level of `app` loggers; logs go to stdout as `key=value` |

Invalid values stop the worker with exit code 2.

Operational semantics:

- **At-least-once.** A job can run more than once (worker crash, lease expiry,
  lost acknowledgement). Handlers must be idempotent.
- **Visibility timeout and recovery.** A `running` job whose lease is older
  than 300 seconds is requeued by recovery. Recovery runs between jobs in the
  same thread, never while a handler is executing, and there is no heartbeat.
  A handler running longer than 300 seconds may be re-run by another worker;
  the first worker's late result is then rejected (`job_ownership_lost`).
- **Failures.** A `JobExecutionError` or other handler exception is recorded
  through the retry policy with a controlled error code. A SQLAlchemy error
  raised inside a handler is treated as a database failure: nothing is
  recorded, the job stays `running` until lease expiry, and the worker backs
  off.
- **Unknown handlers.** A claimed job with no handler is failed as
  `UNKNOWN_JOB_TYPE` and follows the normal retry policy. During a rolling
  deployment, a worker running older code may consume retry attempts of jobs
  that a newer worker could run.
- **Result persistence.** The result write is attempted up to three times
  with bounded backoff; the handler is never re-run for this. If a commit
  raised an error and a later attempt finds the job no longer owned, the
  first commit may have succeeded or ownership was lost. This is logged as
  `ambiguous_or_lost`; either way idempotent handlers make it safe.
- **Shutdown.** On the first SIGTERM/SIGINT the worker stops claiming, finishes
  the job it already claimed, persists the result, and exits with code 0.
  A second signal terminates the process immediately; the job stays `running`
  until recovery. Compose allows 30 seconds (`stop_grace_period`).

Commands:

```bash
make logs-worker                 # follow worker logs
docker compose restart worker    # pick up backend code changes (no auto-reload)
```

#### Demo job

`demo.deterministic` is a diagnostic job with no external side effects. It is
always registered (no feature flag). Its outcome depends only on the persisted
attempt number and the payload, never on randomness or in-memory counters, and
it is idempotent. The scenario is part of the payload:

| Scenario | Behavior |
|---|---|
| `success` | Succeeds on the first attempt. |
| `flaky` | Fails with `DEMO_TRANSIENT_FAILURE` until attempt `succeed_on_attempt` (default 2), then succeeds. |
| `always_fail` | Fails every attempt with `DEMO_PERSISTENT_FAILURE`; the normal retry policy still retries until `max_attempts` is exhausted. |

Expected transitions (`max_attempts=3`, `flaky` with `succeed_on_attempt=2`):

| Scenario | Attempt | Result | Status after | `last_error` | `run_at` |
|---|---|---|---|---|---|
| `success` | 1 | OK | `succeeded` | none | unchanged |
| `flaky` | 1 | `DEMO_TRANSIENT_FAILURE` | `retrying` | `DEMO_TRANSIENT_FAILURE: attempt below threshold` | now + 10 s |
| `flaky` | 2 | OK | `succeeded` | none | unchanged |
| `always_fail` | 1 | `DEMO_PERSISTENT_FAILURE` | `retrying` | `DEMO_PERSISTENT_FAILURE: scenario always fails` | now + 10 s |
| `always_fail` | 2 | `DEMO_PERSISTENT_FAILURE` | `retrying` | same | now + 20 s |
| `always_fail` | 3 | `DEMO_PERSISTENT_FAILURE` | `failed` (terminal) | same | unchanged |

An invalid payload fails with `DEMO_INVALID_PAYLOAD`. Retries use the existing
backoff (10 s, 20 s, 40 s, ...), so `flaky` takes about 10 s to finish and
`always_fail` with 3 attempts about 30 s.

Enqueue with `make demo-job scenario=success|flaky|always_fail`. The target
assumes the development database is already running and starts only a one-off
CLI container. Extra CLI flags go in `args=`: `--succeed-on-attempt N` (1..10),
`--max-attempts N` (1..10; default 1 for `success`, otherwise 3) and
`--delay-seconds N` (finite, 0..3600). For example
`make demo-job scenario=flaky args="--max-attempts 2"`.

Manual acceptance. These are user-run steps and they change development data
(demo jobs only). Start the worker only if it is stopped; restart it only if it
is already running (it mounts `./backend/app`, so no image rebuild is needed):

```bash
docker compose up -d --no-deps worker      # worker stopped: start it
docker compose restart worker              # worker already running: pick up the new code
make logs-worker                           # other terminal: expect worker_started
make demo-job scenario=success
make demo-job scenario=flaky               # ~10 s
make demo-job scenario=always_fail         # ~30 s until failed
```

Read-only inspection (`make db-shell`, then in `psql`):

```sql
SELECT id, status, attempts, max_attempts, run_at, started_at, finished_at, locked_at, last_error
FROM jobs WHERE job_type = 'demo.deterministic' ORDER BY created_at DESC;
```

```bash
docker compose logs --since 5m worker | grep -E "job_(claimed|succeeded|failed)"
```

Optional cleanup is never run automatically. If you want it, run it yourself
using only the IDs printed by `make demo-job`, limited to finished demo jobs:

```sql
DELETE FROM jobs
WHERE id IN ('<uuid>', '<uuid>')
  AND job_type = 'demo.deterministic'
  AND status IN ('succeeded', 'failed');
```

### Scheduler

The optional `scheduler` service runs `python -m app.cli.scheduler` from the
backend image. It is a **job producer only**: one APScheduler 3.11
`BackgroundScheduler` (UTC, in-memory job store) calls `JobQueue.enqueue_once`
for each enabled schedule, and the `worker` executes the jobs. It never runs
handlers.

It sits behind the Compose profile `scheduler`, so `make up` does **not** start
it. By default no schedule is enabled: the process logs `no_schedules_enabled`
and exits with code 0. The only schedule today is the demo
(`demo.deterministic.periodic`), disabled unless explicitly enabled.

Make targets (all use `--profile scheduler` and `--no-deps`; they never touch
PostgreSQL or other services, run migrations or delete jobs):

| Target | Effect |
| --- | --- |
| `make scheduler-build` | Build only the scheduler image |
| `make scheduler-up` | Start with the default config (no schedules, exits 0) |
| `make scheduler-demo-up interval=30` | Start with the demo enabled (shell variables, `.env` untouched) |
| `make scheduler-second interval=30` | Start a second concurrent instance named `community-scheduler-second` |
| `make scheduler-second-stop` | Gracefully stop the second instance (removed on exit) |
| `make scheduler-logs` | Follow scheduler logs |
| `make scheduler-stop` | Graceful stop (SIGTERM) of the compose-managed scheduler |
| `make scheduler-down` | Remove only the scheduler container |

Configuration (defaults; the Compose service reads `.env` but its
`environment:` block overrides the first three from **shell variables**):

| Variable | Default | Notes |
| --- | --- | --- |
| `SCHEDULER_DEMO_ENABLED` | `false` | Compose default `false` |
| `SCHEDULER_DEMO_INTERVAL_SECONDS` | `60` | Valid range 10..86400 |
| `SCHEDULER_SHUTDOWN_TIMEOUT_SECONDS` | `8` (Compose) / `10.0` (Settings) | Cooperative shutdown budget |
| `SCHEDULER_ENQUEUE_MAX_ATTEMPTS` | `5` | Database retries per slot |
| `SCHEDULER_DB_RETRY_BASE_SECONDS` / `_CAP_SECONDS` | `1.0` / `10.0` | Retry backoff |
| `SCHEDULER_LOG_LEVEL` | `INFO` | |

Logs are `key=value` events without payloads, URLs or exception messages:
`scheduler_started`, `schedule_registered`, `job_enqueued`,
`job_duplicate_skipped`, `job_missed_by_scheduler`, `job_skipped_max_instances`,
`job_callback_error`, `scheduler_stopping`, `scheduler_stopped`,
`scheduler_shutdown_timeout`, `scheduler_startup_failed`, `no_schedules_enabled`.

Behavior:

- **Exit codes.** `0` graceful stop or no schedules; `2` invalid settings;
  `1` unrecoverable startup failure. Compose uses `restart: on-failure`: exit 0
  is not restarted, nonzero exits are restarted with Docker's backoff.
- **Shutdown.** SIGTERM/SIGINT sets a stop event, pending database retry waits
  are interrupted, and the scheduler shuts down cooperatively. The timeout
  (Compose default 8 s) bounds only that cooperative sequence, **not** process
  exit: a thread blocked in a database call can keep the interpreter alive.
  CPython joins executor worker threads at interpreter exit without a timeout;
  this was shown with a throwaway local experiment outside Docker (see the
  investigation notes), not in a container acceptance run. In that case the
  effective bound is Docker's `stop_grace_period: 15s` followed by SIGKILL
  (standard Docker behavior). The 7 s difference to the 8 s timeout is only
  the intended safety margin for cleanup on the normal path. The SIGKILL path
  was **not** manually validated. For an in-flight enqueue killed by SIGKILL,
  the expected outcome is reasoning from PostgreSQL transaction semantics, not
  a tested result: an uncommitted transaction is rolled back when the
  connection drops, a committed row persists, the unique dedup key prevents
  duplicates, and a rolled-back slot is lost (no catch-up). The engine is
  disposed on the timeout path as well: `Engine.dispose` does not affect
  checked-out connections (`tests/integration/test_scheduler_engine_dispose.py`,
  real PostgreSQL).
- **Images and code.** The scheduler image needs `apscheduler`; images built
  earlier do not contain it, so run `make scheduler-build`. Source is
  bind-mounted without reload: restart the scheduler after code changes and
  rebuild after dependency changes. The api/worker images do not need
  apscheduler.
- **Limitations.** No catch-up: missed slots are never recovered. A callback
  suspended after APScheduler's misfire check may be attributed to the next
  slot, suppressing that slot's enqueue through deduplication (see
  `docs/technical-design.md` section 9). Deduplication is guaranteed only
  while the job row is retained. There is no job retention yet: the demo adds
  about 1440 rows/day at 60 s (2880 at 30 s), which is why it is opt-in.

#### Manual acceptance (maintainer-run, performed)

The maintainer performed the functional acceptance below; the steps remain
the reproducible procedure. Results are in "Acceptance results" at the end of
this subsection. Nothing here deletes existing jobs or edits `.env`. SQL is read-only
via `make db-shell`.

0. Prerequisites (affects dev services): database healthy, migration
   `5f9b2e7c3a41` applied, worker running current code.
   ```bash
   docker compose up -d --no-deps worker     # or: docker compose restart worker
   docker compose ps
   ```
1. Rebuild only the scheduler image (api/worker do not need apscheduler; to
   rebuild them anyway: `docker compose build api worker`).
   ```bash
   make scheduler-build
   ```
2. Default, no schedules: logs `no_schedules_enabled`, exit code 0, no restart.
   ```bash
   make scheduler-up
   make scheduler-logs        # Ctrl+C to leave
   docker compose --profile scheduler ps -a scheduler
   docker inspect -f '{{.State.ExitCode}} {{.State.Status}} {{.RestartCount}}' "$(docker compose --profile scheduler ps -a -q scheduler)"   # 0 exited 0
   ```
3. Enable the demo with a short valid interval (`.env` untouched).
   ```bash
   make scheduler-demo-up interval=30
   ```
4. Observe enqueue (`scheduler_started`, `schedule_registered`, one
   `job_enqueued` per ~30 s slot) and worker execution.
   ```bash
   make scheduler-logs
   docker compose logs --since 5m worker | grep -E "job_(claimed|succeeded)"
   ```
5. Verify persisted keys and terminal states (expect `succeeded`, attempts 1,
   keys `demo.deterministic.periodic:YYYYMMDDTHHMMSSZ` on the 30 s grid).
   ```bash
   make db-shell
   ```
   ```sql
   SELECT id, status, attempts, dedup_key, run_at, started_at, finished_at, last_error
   FROM jobs WHERE dedup_key LIKE 'demo.deterministic.periodic:%'
   ORDER BY created_at DESC LIMIT 10;
   ```
6. Deduplication with two instances: start a second one, wait at least two
   slots (over 60 s), then check.
   ```bash
   make scheduler-second interval=30
   docker logs community-scheduler-second | grep -E "job_(enqueued|duplicate_skipped)"
   make scheduler-logs
   ```
   ```sql
   SELECT dedup_key, count(*) FROM jobs
   WHERE dedup_key LIKE 'demo.deterministic.periodic:%'
   GROUP BY 1 HAVING count(*) > 1;   -- must return zero rows
   ```
   For a slot, one instance logs `job_enqueued` and the other
   `job_duplicate_skipped` (or one instance wins every slot). Then stop it:
   ```bash
   make scheduler-second-stop
   ```
7. Graceful shutdown: expect exit code 0, `scheduler_stopping` then
   `scheduler_stopped` in the logs, and a stop time well under 15 s.
   ```bash
   time make scheduler-stop
   docker inspect -f '{{.State.ExitCode}}' "$(docker compose --profile scheduler ps -a -q scheduler)"
   make scheduler-logs
   ```
8. Return to the default disabled configuration, and confirm `.env` was never
   edited.
   ```bash
   make scheduler-down
   make scheduler-up          # optional: default exits 0 with no schedules
   make scheduler-down
   ```
   Optional cleanup of demo jobs, only by explicitly selected ids of terminal
   demo jobs (never by `LIKE` or blanket deletes; run by the maintainer):
   ```sql
   -- first list candidates, then put the chosen ids below
   DELETE FROM jobs
   WHERE id IN (/* explicit ids */)
     AND job_type = 'demo.deterministic'
     AND status IN ('succeeded', 'failed');
   ```

##### Acceptance results (maintainer-reported)
- Scheduler image built successfully.
- Default (disabled) configuration: exit code 0 and `no_schedules_enabled` logged.
- Automatic periodic enqueue at 30 s intervals (demo enabled through shell
  variables, `.env` untouched); the worker processed the scheduled jobs.
- Two concurrent scheduler instances produced `job_enqueued` and
  `job_duplicate_skipped` outcomes for identical slots and job ids.
- Secondary scheduler stopped in 0.455 s; primary in 0.518 s with exit code 0
  and `scheduler_stopped` logged. Both containers were removed afterwards.
- PostgreSQL held 11 successful scheduled jobs and zero duplicate dedup keys;
  existing development jobs were preserved; database and worker stayed up.
- Backend suite: 543 passed, 0 skipped.
- **Not validated manually:** the SIGKILL path (forced termination after
  `stop_grace_period` with a blocked executor thread) and in-flight enqueue
  behavior under SIGKILL. The stop times above are the normal cooperative
  shutdown path only.
### Database

PostgreSQL schema changes are managed with Alembic.

- `make migrate` applies all migrations to `head` against the development database.
- `make migration name="description"` autogenerates a new revision.
- `make db-shell` opens an interactive `psql` shell in the running database.

Integration tests run against a separate `*_test` database on the same
PostgreSQL service, configured via `TEST_DATABASE_URL`; they never use SQLite
and refuse to run if `TEST_DATABASE_URL` resolves to the same database as
`DATABASE_URL`.

Integration pytest sessions are serialized on the shared test database: each
session holds a PostgreSQL session-level advisory lock (on a dedicated
connection to the test database) for its whole run, so a second concurrent
session waits instead of corrupting shared state. Run one integration session
at a time. The wait is bounded (default 300 s, override with
`TEST_DATABASE_LOCK_TIMEOUT_SECONDS`); on timeout the session fails with a
message naming the cause. Unit tests outside `tests/integration` do not take
the lock.

### Configuration

Deployment configuration is provided through environment variables.
`.env.example` holds safe development placeholders only; copy it to `.env` for
local use. Real `.env` files are git-ignored and must never be committed.

PostgreSQL 17 runs as the `db` service with a named persistent volume and is
**not** published to the host by default.

### User interface language

All user-facing interface text is in English. There is no internationalization
(i18n) framework yet; UI strings live inline in the Vue components and are kept
reasonably organized. Introducing i18n infrastructure is a future decision, not
a Milestone 1 concern.
