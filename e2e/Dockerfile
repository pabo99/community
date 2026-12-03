# syntax=docker/dockerfile:1
#
# Pinned runner image for the Community platform E2E suite (M1-14).
#
# The base image is the official Playwright image. Its tag MUST equal the
# @playwright/test version in package.json (exact version + explicit
# distribution + immutable digest); `scripts/check-versions.mjs` enforces it
# during the build. The image ships Node, system libraries and the browsers, but
# NOT the Playwright npm package, which is installed here from the lockfile.
#
# This image contains no application code and no secrets, and it is independent
# of the frontend and backend images.
#
# To upgrade Playwright, change all three together: package.json (exact version),
# the FROM line below (tag + digest) and package-lock.json; see e2e/README.md.
FROM mcr.microsoft.com/playwright:v1.65.2-noble@sha256:d25b33f3d4d72b7cdc149823ebe8ced8df5d9cd2ceb543cfc92e1bfac071d2e5

# The image already contains the browsers; never download any at install time.
# HOME is a writable location because the container normally runs as the host
# user's uid:gid (an arbitrary uid without a home directory), not as root.
ENV PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1 \
    HOME=/tmp \
    NPM_CONFIG_UPDATE_NOTIFIER=false

WORKDIR /e2e

# Reproducible installation: lockfile only, no lifecycle scripts.
COPY package.json package-lock.json .npmrc ./
RUN npm ci --ignore-scripts --no-audit --no-fund

COPY tsconfig.json playwright.config.ts ./
COPY scripts ./scripts
COPY tests ./tests

# Fallback output directories, writable by any uid so the image also works
# without bind mounts. With bind mounts, create the host directories first so
# they belong to the host user (see e2e/README.md).
RUN mkdir -p test-results playwright-report blob-report \
 && chmod 0777 test-results playwright-report blob-report

# Fail the build if package.json, the lockfile, this FROM line and the installed
# package disagree. The Dockerfile is bind-mounted for the check only.
RUN --mount=type=bind,source=Dockerfile,target=/tmp/e2e.Dockerfile \
    node scripts/check-versions.mjs --dockerfile /tmp/e2e.Dockerfile --installed \
 && npx playwright --version

CMD ["npx", "playwright", "test"]
