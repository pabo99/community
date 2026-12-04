import { defineConfig, devices } from "@playwright/test";

// Run identifier. Artifacts of one run live under <dir>/<runId>/, so concurrent
// runs never overwrite each other and cleanup can target a single run. The
// same value is intended to name the Compose project (M1-14b), which is why it
// is restricted to a conservative, Compose-safe alphabet.
const RUN_ID_PATTERN = /^[a-z0-9]([a-z0-9-]{0,38}[a-z0-9])?$/;
const runId = process.env.E2E_RUN_ID ?? "local";
if (!RUN_ID_PATTERN.test(runId)) {
  throw new Error(
    `E2E_RUN_ID must match ${RUN_ID_PATTERN} (lowercase letters, digits and "-", starting and ending with a letter or digit, max 40 characters).`,
  );
}

// Deliberately NO default: tests must never silently fall back to a
// development URL. The application guard that validates this value arrives with
// the harness (M1-14c); the tooling smoke test needs no application at all.
const baseURL = process.env.E2E_BASE_URL || undefined;

export default defineConfig({
  testDir: "./tests",
  outputDir: `./test-results/${runId}`,

  // Determinism over speed for the small critical suite (decision D7).
  fullyParallel: false,
  workers: 1,
  // No blind retries: a failing test is a bug to fix, not noise to hide.
  retries: 0,
  forbidOnly: Boolean(process.env.CI),

  timeout: 30_000,
  expect: { timeout: 5_000 },
  globalTimeout: 10 * 60_000,

  reporter: [
    ["list"],
    ["html", { outputFolder: `./playwright-report/${runId}`, open: "never" }],
  ],

  use: {
    baseURL,
    actionTimeout: 10_000,
    navigationTimeout: 15_000,
    // Failure diagnostics: kept only for failed tests.
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
    video: "off",
    reducedMotion: "reduce",
  },

  // Chromium only for the critical suite; other browsers belong to the nightly
  // extended suite.
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
});
