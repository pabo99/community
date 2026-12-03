import { expect, test } from "@playwright/test";

// Tooling smoke tests: prove that the pinned runner image, the Playwright
// package and the bundled Chromium work together, and that the execution policy
// is the approved one. They need NO application services and NO network.

test.describe("tooling", () => {
  test("the approved execution policy is in force", ({}, testInfo) => {
    expect(testInfo.config.workers).toBe(1);
    expect(testInfo.project.retries).toBe(0);
    expect(testInfo.config.projects.map((project) => project.name)).toEqual(["chromium"]);
    expect(testInfo.config.forbidOnly).toBe(Boolean(process.env.CI));
  });

  test("artifacts are written under a per-run directory", ({}, testInfo) => {
    const runId = process.env.E2E_RUN_ID ?? "local";
    expect(testInfo.project.outputDir).toContain(`test-results/${runId}`);
  });

  test("Chromium launches and renders a page without network access", async ({
    page,
    browserName,
  }) => {
    expect(browserName).toBe("chromium");
    await page.setContent(
      "<!doctype html><title>tooling</title><h1>Playwright runner OK</h1><button>Go</button>",
    );
    await expect(page).toHaveTitle("tooling");
    await expect(page.getByRole("heading", { name: "Playwright runner OK" })).toBeVisible();
    await page.getByRole("button", { name: "Go" }).click();
    const screenshot = await page.screenshot();
    expect(screenshot.byteLength).toBeGreaterThan(0);
  });
});
