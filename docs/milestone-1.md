# Milestone 1 — Foundation & First Edition

## Goal

> A developer can run the platform locally, sign in with GitHub, and an administrator can create and configure an edition.

This milestone proves the core architecture end-to-end without prematurely implementing the full contributor-program feature set.

## Definition of Done

A fresh developer checkout can complete this path:

```text
git clone
  ↓
cp .env.example .env
  ↓
make up
  ↓
database migrations
  ↓
WebApp loads
  ↓
Login with GitHub
  ↓
Admin area
  ↓
Create an edition
  ↓
Edition is persisted in PostgreSQL and reloads correctly
```

Additionally:

- API and frontend automated checks pass in CI.
- PostgreSQL migrations can build the current schema from an empty database.
- Worker/job infrastructure executes at least one deterministic job end-to-end.
- Health endpoints work.
- Seed/demo data is available for development.
- README contains working local setup instructions.

## Explicitly out of scope

Do not implement these in Milestone 1 unless a foundation task strictly requires a minimal abstraction:

- GitHub repository mirror/synchronization
- omegaUp scoreboard/scoreboardEvents synchronization
- Discord integration
- video-review workflow
- contribution qualification rules
- proposals/design-document review workflow
- announcements
- recognitions/+1
- mentor evaluation
- project-sensitive ranking
- full program-phase wizard
- production SOPS/secrets design
- Neon migration
- omegaUp GSoC ideas/editions API integration (product-design §21, technical-design §19)
- GitHub repository-permission verification for mentor eligibility (product-design §23.4, technical-design §18) — design only
- review recommendation engine, GitHub activity explorer, workload view, and the other items in `docs/feature-backlog.md`
- self-service mentor request/approval workflow (request form, pending inbox, approve/reject) — deferred to the feature backlog, dependent on GitHub permission verification; M1-07b is direct superadmin assignment only
- personalized dashboard and onboarding flow

## Proposed issues

### M1-01 — Bootstrap monorepo and developer tooling

Create the initial repository structure for backend, frontend, E2E, docs, Docker Compose, Makefile, `.env.example`, README, and AGENTS.md.

**Acceptance criteria**

- Repository structure follows `docs/technical-design.md`.
- `docker compose config` succeeds.
- `.env.example` contains safe development placeholders only.
- Real `.env` files are ignored.
- Makefile contains initial `up`, `down`, `logs`, and `test` entry points (commands may delegate to later tasks until services exist).
- README explains the intended local workflow.

**Dependencies:** none.

---

### M1-02 — Bootstrap FastAPI backend

Create the backend application with configuration loading, structured project layout, and development server.

**Acceptance criteria**

- FastAPI application starts in Docker.
- `GET /health/live` returns success.
- OpenAPI docs are available in development.
- Pydantic-based settings fail clearly for missing required configuration.
- Initial pytest setup exists and tests the liveness endpoint.
- Ruff and mypy configuration exists.

**Dependencies:** M1-01.

---

### M1-03 — Add PostgreSQL, SQLAlchemy, psycopg, and Alembic

Introduce PostgreSQL 17 and the backend persistence foundation.

**Acceptance criteria**

- PostgreSQL runs through Docker Compose and is not exposed publicly by default.
- SQLAlchemy 2.x session management is configured.
- psycopg 3 is used.
- Alembic is initialized and can migrate an empty DB to `head`.
- `GET /health/ready` verifies required DB readiness without checking external services.
- Integration test runs against PostgreSQL, not SQLite.
- Makefile provides migration and DB-shell commands.

**Dependencies:** M1-02.

---

### M1-04 — Bootstrap Vue 3 frontend

Create the Vue SPA foundation.

**Acceptance criteria**

- Vue 3 + TypeScript + Vite runs in Docker with HMR.
- Vue Router and Pinia are configured.
- PrimeVue and Tailwind CSS are configured and demonstrably usable.
- A basic application shell and unauthenticated landing/login view exist.
- Vitest + Vue Test Utils are configured with at least one meaningful test.
- ESLint and `vue-tsc` checks are configured.

**Dependencies:** M1-01.

---

### M1-05 — Establish Person and ExternalIdentity schema

Implement the minimum identity domain required for GitHub authentication.

**Acceptance criteria**

- `Person` and `ExternalIdentity` models exist.
- External identity records support provider, stable external identifier where available, username/display identifier, and verification metadata.
- A person can have multiple external identities.
- GitHub identity uniqueness invariants are enforced in PostgreSQL.
- Alembic migration is included and reviewed.
- Model/repository integration tests exist.

**Dependencies:** M1-03.

---

### M1-06 — Implement GitHub OAuth login and server-side sessions

Implement production GitHub authentication without introducing application JWTs in browser storage.

**Acceptance criteria**

- User can initiate GitHub OAuth and complete callback.
- Login finds/creates Person + GitHub ExternalIdentity.
- Server-side session is created.
- Browser uses an HttpOnly session cookie with environment-appropriate security settings.
- Logout invalidates the session.
- `GET /api/me` returns the authenticated user's safe profile.
- Anonymous access to authenticated endpoints returns `401`.
- OAuth/session secrets never appear in logs.
- Tests mock GitHub OAuth rather than calling GitHub live.

**Dependencies:** M1-05.

---

### M1-07 — Add authorization foundation and bootstrap admin

Introduce platform-level admin authorization while keeping ordinary authenticated users unprivileged.

**Acceptance criteria**

- Platform admin role/authorization model exists.
- Development/bootstrap mechanism can designate the initial admin without hardcoding a personal username in application logic.
- Backend dependency/policy enforces admin endpoints.
- Contributor/non-admin receives `403` for admin endpoints.
- Frontend can hide/guard admin navigation for UX, while backend remains authoritative.
- Authorization tests cover anonymous, authenticated non-admin, and admin cases.

**Dependencies:** M1-06.

**Status:** completed.

---

### M1-08 — Implement Program and Edition domain

Add the minimum reusable program/edition/project model.

**Acceptance criteria**

- Program, Edition, and Project relational models exist.
- Edition belongs to a Program; Project belongs to an Edition.
- Edition supports at least name/title, identifier/slug, lifecycle status, and relevant date boundaries needed by the initial admin screen.
- Project supports at least name/title and identifier/slug, scoped to its Edition. (Project is the scope that M1-07b mentor assignments attach to.)
- Domain does not hardcode GSoC as the only program type.
- Deletion preserves historical data: Program → Edition and Edition → Project use `ON DELETE RESTRICT` rather than cascading. No soft-deletion/archival workflow beyond the Edition lifecycle status.
- Alembic migration is included.
- Constraints and tests cover important invariants.

**Note:** the Edition model should anticipate a future source/provenance
distinction (Community-managed vs. omegaUp-projected) via a `source` field and
an optional stable `external_id`, so later omegaUp ideas/editions integration
does not require a disruptive schema change (product-design §21.4,
technical-design §19). Community-native editions must not require omegaUp
connectivity. M1-08 need not implement the integration — only avoid foreclosing
it. The GSoC *idea* concept is distinct from a Project and is not modeled in
M1-08 (no one-to-one assumption).

**Dependencies:** M1-03.

---

### M1-07b — Direct superadmin mentor assignment

Add minimal, auditable, project-scoped mentor assignments managed directly by
superadmins, building on the M1-07 authorization foundation and the
Program/Edition/Project model from M1-08. This issue was split out of the
originally-planned M1-07 scope; see product-design §23.

Mentorship is **not** a self-service feature. Because reliable GitHub
repository-permission verification is explicitly deferred (product-design
§23.1/§23.4, technical-design §18), M1-07b does **not** include a public mentor
request form, a request inbox, or an approval workflow. Mentors are assigned and
revoked directly by superadmins. The eligible-user mentor request workflow is
tracked in `docs/feature-backlog.md` and depends on reliable GitHub permission
verification.

**Acceptance criteria**

- Mentor assignments are scoped to the appropriate program/edition/project
  (never global platform administration), reusing the Project scope from M1-08.
- Superadmins can directly assign and revoke mentors.
- The model distinguishes shared-pool mentors (assisting the whole candidate
  pool during selection) from primary/secondary mentors assigned to selected
  projects/contributors (product-design §23.3), even if the UI for the latter is
  minimal.
- Database constraints prevent duplicate active mentor assignments for the same
  person/scope (partial unique index), verified under concurrency.
- Assignment and revocation are recorded with an auditable history (actor,
  action, timestamp, optional note), consistent with product-design §16 and §23.2.
- Minimal frontend: a superadmin can assign and revoke mentors from the
  administration area. No public request/approval UI.
- All state-changing endpoints are CSRF-protected and authorization-enforced
  server-side (401 anonymous, 403 non-admin/non-superadmin).
- Alembic migration included and reviewed (up/down coverage).
- Tests: authorization, assign/revoke behavior, duplicate/idempotency,
  concurrency, and migration up/down.

**Explicitly deferred from M1-07b**

- Self-service mentor request lifecycle (request form, pending inbox,
  approve/reject) — moved to `docs/feature-backlog.md`, dependent on reliable
  GitHub repository-permission verification (technical-design §18).
- GitHub repository-permission eligibility verification (GitHub App / elevated
  scope) — design only (technical-design §18).
- omegaUp GSoC ideas/editions integration (product-design §21, technical-design
  §19).
- Contribution-based mentor eligibility and the public "become a mentor"
  invitation.
- Full onboarding flow and personalized dashboard.

**Dependencies:** M1-07 and M1-08. (M1-08 is sequenced first so Program,
Edition, and Project are modeled before mentor assignments depend on them. Do
not introduce a temporary Project model inside M1-07b.)

---

### M1-10 redesign — simplified Program/Edition domain

After initial M1-08/M1-09/M1-10 implementation, product review simplified the
domain (see product-design §20.2.1). Changes, applied across schema, API,
bootstrap, and UI:

- Program: dropped the redundant `kind` enum; added a controlled `icon`
  identifier (CHECK allow-list) and an `is_standard` flag; slugs are generated
  from the name.
- Edition: identity is a calendar-period slug (`YYYY`/`YYYY-1`/`YYYY-2`) created
  from year + period; dates are now required and default from the period;
  removed the stored `status` enum in favor of a computed temporal status
  (`upcoming`/`active`/`finished`, UTC reference); `source`/`external_id`
  retained for future integration but the admin API always creates
  `source=community`.
- Idempotent, version-controlled seed runner (`make seed`) seeds the four
  standard programs and their initial 2026 editions, reusing existing records
  and never overwriting admin edits.
- Migration `2c7f1e9b4a30` evolves the schema and safely backfills existing
  edition dates from the slug period, failing clearly if an edition has missing
  dates and a slug that does not encode a period.

### M1-10 refinement set — seeding, deletion, and admin UX

A manual-review pass over the redesign tightened several behaviors (see
product-design §20.2.1 and §24, technical-design §20). Applied across schema,
API, CLI, and UI:

- **English-only UI.** All user-facing text is English; no i18n framework yet,
  strings kept inline and reasonably organized.
- **Seed execution tracking.** A `seed_executions` table records each seed by a
  stable id, so a seed runs at most once. The standard-catalog seed therefore
  never recreates a standard program an administrator later deleted. The runner
  takes a transaction-level advisory lock and commits data + execution record
  together (atomic, concurrency-safe, repeat-safe). `make seed` replaces the old
  `make bootstrap-programs`.
- **Empty-only deletion.** Superadmins delete programs/editions (standard
  included — no `is_standard`-based protection) only when empty: a program with
  no editions, an edition with no projects/participants/mentors. Enforced in
  backend transactions backed by `ON DELETE RESTRICT`; `409 Conflict` otherwise;
  never cascades business data. Exposed via `DELETE` endpoints and discreet
  Delete actions on the program row, program detail, and edition detail, each
  with a confirmation dialog.
- **Dev-only controlled cleanup.** `python -m app.cli.cleanup_dev_programs`
  removes only the exact obsolete dev rows (slugs `2026`, `internship`):
  inspect/dry-run by default, `--confirm` to act, refuses standard programs and
  anything with dependent data, and must never run in production, migrations,
  startup, or deployment.
- **Program detail form.** Permanently visible, read-only until Edit, then
  edit-in-place with Save/Cancel (Cancel restores saved values). Short fields in
  two columns, description and editions table full width, responsive, slug
  immutable.
- **Edition year dropdown.** Create uses a year `Select` (current year ±5,
  default current); period choices retained; slug and suggested dates derive
  from year + period; changing year/period refreshes suggested dates without
  overwriting dates the user customized. The year is the edition's identity, not
  a restriction on its operational dates.
- **Navigation.** A reusable admin layout with a left sidebar (Programs active;
  Users/Roles/Settings shown as disabled placeholders, no fake routes); the
  global top navigation lists workspaces (Administration gated on superadmin),
  with Programs moved out of the global bar into the admin sidebar. Backend
  guards unchanged.
- **Breadcrumbs.** `Administration / Programs / <program name> / <edition slug>`
  across admin screens, with working parent links, human-readable names (not
  UUIDs), and no separate "Edit edition" level.
- **Institutions.** Documented as a future direction only (product-design §24);
  not implemented in this set.

### M1-09 — Implement admin Program/Edition REST API

Expose the first real product-management API.

**Acceptance criteria**

- Admin can list/create/read/update Programs and Editions as required by the initial UI.
- Endpoints use explicit Pydantic request/response schemas rather than exposing ORM models.
- Non-admin access is forbidden.
- API validation produces useful errors.
- OpenAPI reflects the contracts.
- API tests cover happy paths, validation, authorization, and persistence.

**Dependencies:** M1-07, M1-08.

**Status:** completed. Admin endpoints (superadmin + CSRF) for Programs and
Editions: list/create/read/update (PATCH). No DELETE (M1-08 uses RESTRICT); no
lifecycle transition state machine; Project endpoints, frontend (M1-10), and
omegaUp synchronization deferred. Slugs are immutable; edition `source`/
`external_id` are immutable; `source=omegaup` is a manually-entered external
reference only (no synchronization).

---

### M1-10 — Implement Edition admin UI

Build the first end-to-end product workflow.

**Acceptance criteria**

- Admin can navigate to edition administration.
- Admin can create a Program/Edition through the WebApp.
- Admin can view and edit the initial Edition fields.
- Reloading the application shows persisted data from PostgreSQL.
- Non-admin users cannot use the admin UI and remain protected by backend authorization.
- Loading, empty, validation-error, and server-error states are handled.
- Frontend tests cover important behavior.

**Dependencies:** M1-04, M1-09.

---

### M1-11 — Add PostgreSQL-backed job infrastructure

Implement the minimal asynchronous job foundation without GitHub/omegaUp synchronization yet.

**Acceptance criteria**

- Persistent jobs table supports type, payload, status, attempts, scheduling timestamps, execution timestamps, and error information.
- Python worker runs as a separate Docker Compose service using the backend image/codebase.
- Worker claims jobs safely using PostgreSQL locking suitable for multiple workers (`FOR UPDATE SKIP LOCKED` or equivalent correct implementation).
- At least one deterministic demonstration job completes `PENDING → RUNNING → SUCCEEDED`.
- Recoverable failure/retry behavior has automated coverage.
- No Redis/RabbitMQ/Celery dependency is introduced.

**Dependencies:** M1-03.

**Status:** M1-11a/b/c/d done (queue, payload registry, worker process and Compose service, deterministic demonstration job and end-to-end validation).

**Acceptance evidence (M1-11d):**

- `demo.deterministic` completes `PENDING → RUNNING → SUCCEEDED` (`backend/tests/integration/test_demo_job_lifecycle.py`, real PostgreSQL and the production handler registry).
- Retry and terminal failure are covered: `flaky` retries within the backoff window then succeeds; `always_fail` retries twice and ends `failed` with `DEMO_PERSISTENT_FAILURE`, with persisted `started_at`/`finished_at` and cleared lock fields.
- Unit tests: `backend/tests/test_demo_job.py`, `backend/tests/test_enqueue_demo_cli.py`.
- Manual acceptance commands: README, "Worker" > "Demo job".

---

### M1-12 — Add scheduler foundation

Introduce APScheduler only as a producer of jobs, not as the executor of long-running integration work.

**Acceptance criteria**

- Scheduler can enqueue a deterministic periodic demonstration job.
- Job execution remains the worker's responsibility.
- Duplicate scheduling behavior is understood/prevented where required.
- Scheduler can be disabled cleanly in tests/development scenarios where appropriate.
- Automated tests cover scheduling behavior without depending on wall-clock sleeps.

**Dependencies:** M1-11.

**Status / split:** delivered in four commits. M1-12a (done): `jobs.dedup_key` and `JobQueue.enqueue_once` (database-backed idempotent enqueue). M1-12b (done): APScheduler dependency, code-defined schedule registry and enqueue-on-fire logic. M1-12c (done): scheduler runner and CLI (`python -m app.cli.scheduler`). M1-12d (done): lifecycle hardening, opt-in Compose `scheduler` service (profile `scheduler`), `make scheduler-*` targets and documentation. **Status: COMPLETED** (M1-12a, b, c, d implemented; maintainer manual functional acceptance performed). Procedure: README, "Scheduler" > "Manual acceptance".

**Acceptance evidence (maintainer-reported)**
- Tests: backend suite 543 passed, 0 skipped.
- Scheduler image built successfully.
- Default (disabled) configuration exits with code 0 and logs `no_schedules_enabled`.
- Automatic periodic enqueue at 30 s intervals (demo schedule enabled via shell variables, `.env` untouched); the worker processed the scheduled jobs.
- Two concurrent scheduler instances produced `job_enqueued` / `job_duplicate_skipped` outcomes for identical slots and job ids.
- Stop times (normal cooperative path): secondary 0.455 s; primary 0.518 s, exit code 0, `scheduler_stopped` logged. Both containers removed afterwards.
- PostgreSQL: 11 successful scheduled jobs, 0 duplicate dedup keys.
- Existing development jobs preserved; database and worker remained operational.

**Known limitations / not validated**
- The SIGKILL path (Docker forced termination after `stop_grace_period` with a blocked executor thread) was not manually validated. The blocked-thread behavior was shown only in a throwaway local experiment outside Docker. In-flight enqueue under SIGKILL is reasoning from PostgreSQL transaction semantics, not tested.
- `SCHEDULER_SHUTDOWN_TIMEOUT_SECONDS` bounds only cooperative shutdown, not process termination.
- Residual slot-attribution window: a callback suspended after APScheduler's misfire check may be attributed to the next slot.
- No catch-up: missed slots are never recovered.
- Deduplication is guaranteed only while job rows are retained; dedup rows accumulate with no retention policy.
- Scheduler settings are shared with the API `Settings`.
- The advisory lock protects only integration-test sessions.
- The worker CLI still echoes pydantic validation messages.

---

### M1-13 — Add seed/demo data and test authentication support

Make local UI/product development possible without real external credentials.

**Acceptance criteria**

- `make seed` creates deterministic development data including at least admin and ordinary-user scenarios plus a sample Program/Edition.
- Seed command is safe for development and documented.
- Test/E2E authentication mechanism is available only in explicit test/development configuration and cannot be accidentally enabled in production.
- Frontend development can exercise authenticated/admin screens without depending on live GitHub OAuth when test mode is selected.

**Dependencies:** M1-07, M1-08.

**Status: IN PROGRESS (M1-13 is NOT complete).**

- 13a (environment-restricted demo users seed `demo_users_v1`): implemented.
- 13b (environment-restricted backend test authentication: `POST /api/test-auth/login`, `GET /api/auth/config`, `TEST_AUTH_ENABLED` on the Compose `api` service): implemented.
- Hardening A (demo-session gating: demo sessions rejected with 401 while test auth is inactive, 8-hour demo TTL): implemented and manually accepted. Compose API/frontend ports bind to loopback by default (implemented, accepted).
- Hardening C (test-login CSRF: `Content-Type: application/json` required, `Sec-Fetch-Site` validation): implemented; manual acceptance pending.
- Vite CORS hardening (`server.cors: false` in `frontend/vite.config.ts`, with regression tests): implemented; manual acceptance pending. M1-13c and M1-13d remain pending, so M1-13 is NOT complete.
- 13c (development login UI): implemented; manual acceptance pending.
- 13d (docs/acceptance): pending. M1-13 is NOT complete.

---

### M1-14 — Establish critical E2E foundation

Configure Playwright and cover the milestone's core vertical path.

**Acceptance criteria**

- Playwright runs against the containerized test application.
- Critical E2E covers: authenticate as admin → open admin → create edition → reload/read persisted edition.
- E2E uses deterministic test authentication, not live GitHub OAuth.
- Test data isolation/reset strategy is documented.
- No blind retry policy is used to hide flaky behavior.

**Dependencies:** M1-10, M1-13.

---

### M1-15 — Add GitHub Actions CI

Make the milestone continuously verifiable.

**Acceptance criteria**

- Backend CI runs Ruff, mypy, pytest, PostgreSQL integration tests, and Alembic `upgrade head` from an empty DB.
- Frontend CI runs ESLint, `vue-tsc`, Vitest, and production Vite build.
- Docker images/builds are validated.
- Critical Playwright workflow runs in CI.
- Workflows use dependency caching appropriately and do not require production secrets.
- Required-check recommendations are documented for branch protection.

**Dependencies:** M1-02, M1-03, M1-04, M1-14.

---

### M1-16 — Add structured logging and request/job correlation

Implement the minimum observability foundation needed before deployment.

**Acceptance criteria**

- Backend/worker use structured logging rather than `print` for operational events.
- Production formatting can emit JSON to stdout/stderr.
- HTTP requests receive a request/correlation ID.
- Job logs include job ID and type.
- Sensitive headers/cookies/secrets are not logged.
- Logging behavior has focused automated coverage where practical.

**Dependencies:** M1-02, M1-11.

---

### M1-17 — Complete developer documentation and milestone smoke test

Validate the project from a clean-checkout perspective.

**Acceptance criteria**

- README documents prerequisites and the shortest supported setup path.
- `cp .env.example .env` + documented commands can start the development stack.
- Migration, seed, test, logs, and shutdown commands are documented.
- Architecture/product docs are linked from README.
- A clean environment can complete the Milestone Definition of Done path.
- Known deferred decisions (including production secret/SOPS strategy) are explicitly recorded rather than accidentally implemented ad hoc.

**Dependencies:** all other M1 issues.

## Recommended execution order

```text
M1-01
 ├─ M1-02 ─ M1-03 ─┬─ M1-05 ─ M1-06 ─ M1-07 ─┬─ M1-09 ─ M1-10 ─┐
 │                  │                           │                  │
 │                  ├─ M1-08 ──────────────────┘                  ├─ M1-14
 │                  │                                              │
 │                  └─ M1-11 ─ M1-12                              │
 │                           └─────────────── M1-16                 │
 │                                                                 │
 └─ M1-04 ──────────────────────────────────────── M1-10           │
                                                                    │
                    M1-13 ──────────────────────────────────────────┘
                                                                    │
                                                   M1-15 ───────────┤
                                                                    ▼
                                                                  M1-17
```

Parallelism is encouraged after the bootstrap, but schema/auth/security foundation changes should be reviewed before large dependent branches build on them.

## Kiro execution policy for M1

Do not ask Kiro to implement the entire milestone in one prompt.

For each issue:

1. Give Kiro the issue text and ask it to read `AGENTS.md`, `docs/product-design.md`, and `docs/technical-design.md` first.
2. For non-trivial issues, require a plan before implementation.
3. Review the plan for schema/auth/authorization/jobs changes.
4. Let Kiro implement and run tests.
5. Review the resulting diff/test summary.
6. Merge before beginning heavily dependent work.

This keeps the architecture adjustable while the foundation is still young.
