# Community platform — developer interface.
# Stable command vocabulary per docs/technical-design.md §12.
# Some targets delegate to tooling introduced by later M1 issues; they are
# defined now so the interface stays stable as services arrive.

COMPOSE := docker compose

.PHONY: up down logs logs-api logs-worker test test-backend test-frontend test-e2e \
        test-e2e-scripts e2e-clean e2e-prune \
        db-up test-db-create migrate migration lint format format-check db-shell \
        bootstrap-admins seed demo-job \
        scheduler-build scheduler-up scheduler-demo-up scheduler-second \
        scheduler-second-stop scheduler-logs scheduler-stop scheduler-down

# --- Stack lifecycle ---
# Start the development stack (database, API, frontend and job worker).
up:
	$(COMPOSE) up -d db api frontend worker

down:
	$(COMPOSE) down

logs:
	$(COMPOSE) logs -f

logs-api:
	$(COMPOSE) logs -f api

logs-worker:
	$(COMPOSE) logs -f worker

# --- Tests (implementations arrive with backend/frontend/e2e issues) ---
test: test-backend test-frontend

# Dev-only checks mount the full backend tree (tests are not baked into the
# image) and sync the dev dependency group into the image's virtualenv.
# --no-deps keeps lint/format from starting the database; the test target
# below starts a healthy db itself so developers never need `make up` first.
BACKEND_RUN := $(COMPOSE) run --rm --no-deps -v ./backend:/app -w /app api

# Start PostgreSQL and wait until it is healthy (used by test-backend).
db-up:
	$(COMPOSE) up -d --wait db

# Create the integration-test database (<POSTGRES_DB>_test) on the same service
# if it is missing. Uses the db container's own env, so Make does not need the
# value. Safe to run repeatedly; a pre-existing database is left untouched.
test-db-create: db-up
	$(COMPOSE) exec -T db sh -c \
	  'psql -U "$$POSTGRES_USER" -tc "SELECT 1 FROM pg_database WHERE datname = '\''$${POSTGRES_DB}_test'\''" | grep -q 1 \
	  || psql -U "$$POSTGRES_USER" -c "CREATE DATABASE $${POSTGRES_DB}_test"'

# Runs the full backend suite (unit + real-PostgreSQL integration). Ensures the
# database service is up/healthy and the test database exists first, so no
# `make up` is required beforehand. Joins the compose network to reach db.
# Compose/env-example configuration tests need docker-compose.yml, .env.example
# and the E2E stack definition: only those single files are mounted, read-only
# (.env is never mounted, nor the Docker socket or the whole repository).
test-backend: test-db-create
	$(COMPOSE) run --rm -v ./backend:/app -v ./docker-compose.yml:/docker-compose.yml:ro -v ./.env.example:/.env.example:ro \
	  -v ./e2e/docker-compose.e2e.yml:/e2e/docker-compose.e2e.yml:ro -v ./e2e/e2e.env:/e2e/e2e.env:ro -w /app api \
	  uv run --frozen --group dev pytest

# Runs the frontend unit suite once (not watch mode) in the frontend image.
# --no-deps avoids starting api/db just to run frontend unit tests.
FRONTEND_RUN := $(COMPOSE) run --rm --no-deps frontend

test-frontend:
	$(FRONTEND_RUN) npm run test:run

# Isolated E2E run (single entry point, M1-14b): builds run-tagged images, starts
# an isolated stack (own Compose project, internal network, tmpfs database, no
# published ports, scrubbed environment), runs Playwright in the pinned runner,
# preserves logs and reports under e2e/*/<run id>, and always tears the stack
# down. Never touches the development stack. Optional variables (read by the
# script, never interpolated by the shell here):
#   E2E_RUN_ID=<id>  E2E_RUN_TIMEOUT=<seconds>  E2E_ARGS="tests/stack.spec.ts"
test-e2e:
	@bash e2e/scripts/test-e2e.sh
# Remove the artifacts of ONE run: make e2e-clean RUN=<run id>
e2e-clean:
	@bash e2e/scripts/e2e-clean.sh "$$RUN"
# List leftover E2E projects (dry run); CONFIRM=1 removes them (project scoped).
e2e-prune:
	@bash e2e/scripts/e2e-prune.sh
# Offline behavioral tests of the E2E shell scripts (no network, read-only mount).
test-e2e-scripts:
	docker run --rm --network none --user "$$(id -u):$$(id -g)" -v ./e2e:/e2e:ro -w /e2e node:22-slim \
	  node --test scripts/e2e-scripts.test.mjs

# --- Database / migrations ---
# Apply all migrations up to head against the development database. Ensures the
# database is up/healthy first so a fresh checkout works without `make up`.
migrate: db-up
	$(COMPOSE) run --rm -v ./backend:/app -w /app api \
	  uv run --frozen alembic upgrade head

# Autogenerate a new revision: `make migration name="add something"`.
# Autogenerate compares models to the database; it produces an empty revision
# until domain models exist (M1-05 onward).
migration: db-up
	@test -n "$(name)" || (echo 'usage: make migration name="description"' && exit 1)
	$(COMPOSE) run --rm -v ./backend:/app -w /app api \
	  uv run --frozen alembic revision --autogenerate -m "$(name)"

# Open an interactive psql shell in the running development database.
db-shell:
	$(COMPOSE) exec db sh -c 'psql -U "$$POSTGRES_USER" -d "$$POSTGRES_DB"'

# --- Code quality ---
# lint: backend Ruff + mypy, frontend ESLint + vue-tsc.
lint:
	$(BACKEND_RUN) uv run --frozen --group dev ruff check
	$(BACKEND_RUN) uv run --frozen --group dev mypy
	$(FRONTEND_RUN) npm run lint
	$(FRONTEND_RUN) npm run type-check

# format: backend Ruff format, frontend Prettier (mutating).
format:
	$(BACKEND_RUN) uv run --frozen --group dev ruff format
	$(FRONTEND_RUN) npm run format

# format-check: non-mutating formatting verification for both packages,
# suitable for validation and future CI.
format-check:
	$(BACKEND_RUN) uv run --frozen --group dev ruff format --check
	$(FRONTEND_RUN) npm run format:check

# --- Authorization bootstrap ---
# Grant the platform superadmin role to the GitHub numeric ids configured in
# SUPERADMIN_GITHUB_IDS. Idempotent and safe to rerun. The target user must
# have signed in at least once so their Person/identity exists.
bootstrap-admins: db-up
	$(COMPOSE) run --rm -v ./backend:/app -w /app api \
	  uv run --frozen python -m app.cli.bootstrap_admins

# --- Data seeds ---
# Run all pending data seeds (e.g. the standard program catalog). Execution is
# tracked in seed_executions: idempotent, repeat-safe, concurrency-safe, and it
# never deletes business data. This is the documented deployment seed command.
seed: db-up
	$(COMPOSE) run --rm -v ./backend:/app -w /app api \
	  uv run --frozen python -m app.cli.seed

# --- Demo job ---
# Enqueue a deterministic demo job (the running worker executes it):
#   make demo-job scenario=success|flaky|always_fail [args="--max-attempts 2"]
# Assumes the development database is already running (no db-up, nothing is
# started or restarted besides this one-off CLI container). `args` is passed as
# extra CLI flags; the CLI validates them.
demo-job:
	@test -n "$(scenario)" || (echo 'usage: make demo-job scenario=success|flaky|always_fail [args="--max-attempts 2"]' && exit 1)
	$(COMPOSE) run --rm --no-deps -v ./backend:/app -w /app api \
	  uv run --frozen python -m app.cli.enqueue_demo --scenario "$(scenario)" $(args)
# --- Scheduler (optional profile; excluded from `make up`) ---
# All targets use --profile scheduler and --no-deps (or act on the scheduler
# container only): PostgreSQL and the other services are never started,
# restarted or removed, and nothing here runs migrations or deletes jobs.
# The scheduler is a job producer; the running worker executes the jobs.
# Demo interval in seconds for the scheduler-*demo*/second targets (10..86400).
interval ?= 30
SCHEDULER_COMPOSE := $(COMPOSE) --profile scheduler
SCHEDULER_SECOND_NAME := community-scheduler-second
# Build only the scheduler image (needed once so it contains apscheduler).
scheduler-build:
	$(SCHEDULER_COMPOSE) build scheduler
# Default configuration: no schedules enabled. Logs no_schedules_enabled and
# exits 0 (not restarted).
scheduler-up:
	$(SCHEDULER_COMPOSE) up -d --no-deps scheduler
# Enable the demo schedule for manual acceptance without editing .env:
#   make scheduler-demo-up interval=30
scheduler-demo-up:
	SCHEDULER_DEMO_ENABLED=true SCHEDULER_DEMO_INTERVAL_SECONDS="$(interval)" \
	  $(SCHEDULER_COMPOSE) up -d --no-deps scheduler
# Start a second, concurrent instance (duplicate-prevention check). Stop it
# with `make scheduler-second-stop`.
scheduler-second:
	SCHEDULER_DEMO_ENABLED=true SCHEDULER_DEMO_INTERVAL_SECONDS="$(interval)" \
	  $(SCHEDULER_COMPOSE) run -d --rm --no-deps --name $(SCHEDULER_SECOND_NAME) scheduler
# Gracefully stop the second instance (it is removed on exit via --rm).
scheduler-second-stop:
	docker stop -t 15 $(SCHEDULER_SECOND_NAME)
scheduler-logs:
	$(SCHEDULER_COMPOSE) logs -f scheduler
# Graceful stop (SIGTERM, 15s grace) of the compose-managed scheduler only.
scheduler-stop:
	$(SCHEDULER_COMPOSE) stop scheduler
# Remove only the scheduler container (stops it first if running).
scheduler-down:
	$(SCHEDULER_COMPOSE) rm -f -s scheduler
