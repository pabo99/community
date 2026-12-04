import { statfs } from "node:fs/promises";
import { expect, test } from "@playwright/test";
// In-stack checks (M1-14b): they need the isolated Compose stack started by
// `make test-e2e` and prove the properties of the stack itself, not application
// behavior (journeys arrive with M1-14c and later). Nothing here prints cookies,
// headers or any other secret.
const ORIGIN = "http://localhost:4173";
test.describe("isolated E2E stack", () => {
  test("the runner shares the frontend namespace and its origin", async ({ page, request }) => {
    expect(process.env.E2E_BASE_URL).toBe(ORIGIN);
    const response = await request.get("/");
    expect(response.status()).toBe(200);
    await page.goto("/");
    expect(await page.evaluate(() => window.location.origin)).toBe(ORIGIN);
  });
  test("the built frontend proxies /api to the E2E API (same origin)", async ({ request }) => {
    const config = await request.get("/api/auth/config");
    expect(config.status()).toBe(200);
    expect(await config.json()).toEqual({ test_auth_enabled: true });
    expect((await request.get("/api/me")).status()).toBe(401);
  });
  test("test authentication works only through the isolated stack", async ({ request }) => {
    const login = await request.post("/api/test-auth/login", { data: { handle: "admin" } });
    expect(login.status()).toBe(204);
    const me = await request.get("/api/me");
    expect(me.status()).toBe(200);
  });
  test("external destinations are unreachable", async () => {
    const attempt = fetch("http://1.1.1.1/", { signal: AbortSignal.timeout(3_000) });
    await expect(attempt).rejects.toThrow();
  });
  test("the dedicated /dev/shm is at least 1 GiB", async () => {
    const stats = await statfs("/dev/shm");
    expect(stats.blocks * stats.bsize).toBeGreaterThanOrEqual(1024 ** 3);
  });
  test("Chromium renders the built application and takes a screenshot", async ({ page }) => {
    await page.goto("/");
    await expect(page.locator("#app")).toBeAttached();
    const shot = await page.screenshot({ fullPage: true });
    expect(shot.byteLength).toBeGreaterThan(1_000);
  });
});
