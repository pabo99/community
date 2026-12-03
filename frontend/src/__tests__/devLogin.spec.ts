import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import PrimeVue from "primevue/config";
import { readFileSync } from "node:fs";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useAuthStore } from "@/stores/auth";
import LandingView from "@/views/LandingView.vue";
type Reply = { status: number; body?: unknown; json?: () => Promise<unknown> } | Error;
const profile = (admin: boolean) => ({
  id: "p1",
  display_name: "Demo",
  github_username: admin ? "demo-admin" : "demo-user",
  is_superadmin: admin,
});
function res(r: Exclude<Reply, Error>) {
  return {
    ok: r.status >= 200 && r.status < 300,
    status: r.status,
    headers: { get: () => "application/json" },
    json: r.json ?? (async () => r.body ?? {}),
  };
}
// Routes fetch calls by "METHOD path"; handlers may return promises.
function stubFetch(routes: Record<string, Reply | (() => Reply | Promise<Reply>)>) {
  const mock = vi.fn(async (path: string, init?: RequestInit) => {
    const key = `${init?.method ?? "GET"} ${path}`;
    const h = routes[key];
    if (h === undefined) throw new Error(`unrouted ${key}`);
    const r = typeof h === "function" ? await h() : h;
    if (r instanceof Error) throw r;
    return res(r);
  });
  vi.stubGlobal("fetch", mock);
  return mock;
}
const callsTo = (m: ReturnType<typeof vi.fn>, key: string) =>
  m.mock.calls.filter(([p, i]) => `${(i as RequestInit)?.method ?? "GET"} ${p}` === key);
const ANON = { status: 401 };
const CONFIG = "GET /api/auth/config";
const LOGIN = "POST /api/test-auth/login";
const mountView = () => mount(LandingView, { global: { plugins: [PrimeVue] } });
const demoButtons = (w: ReturnType<typeof mountView>) =>
  w.findAll("button").filter((b) => /Demo (Admin|User)/.test(b.text()));
describe("auth store: config and test login", () => {
  beforeEach(() => setActivePinia(createPinia()));
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });
  it.each([
    ["true", { status: 200, body: { test_auth_enabled: true } }, true],
    ["extra keys", { status: 200, body: { test_auth_enabled: true, x: 1 } }, true],
    ["false", { status: 200, body: { test_auth_enabled: false } }, false],
    ["404", { status: 404 }, false],
    ["500", { status: 500 }, false],
    ["401", { status: 401 }, false],
    ["null", { status: 200, body: null }, false],
    ["array", { status: 200, body: [true] }, false],
    ["string", { status: 200, body: "true" }, false],
    ["empty object", { status: 200, body: {} }, false],
    ["string true", { status: 200, body: { test_auth_enabled: "true" } }, false],
    ["number 1", { status: 200, body: { test_auth_enabled: 1 } }, false],
    ["null flag", { status: 200, body: { test_auth_enabled: null } }, false],
    [
      "invalid json",
      {
        status: 200,
        json: async () => {
          throw new SyntaxError("bad");
        },
      },
      false,
    ],
    ["network error", new TypeError("network"), false],
  ] as [string, Reply, boolean][])("fetchAuthConfig: %s", async (_n, reply, expected) => {
    stubFetch({ [CONFIG]: reply });
    const auth = useAuthStore();
    await expect(auth.fetchAuthConfig()).resolves.toBeUndefined();
    expect(auth.testAuthEnabled).toBe(expected);
  });
  it("resets to disabled after a later failure", async () => {
    const auth = useAuthStore();
    stubFetch({ [CONFIG]: { status: 200, body: { test_auth_enabled: true } } });
    await auth.fetchAuthConfig();
    expect(auth.testAuthEnabled).toBe(true);
    stubFetch({ [CONFIG]: { status: 500 } });
    await auth.fetchAuthConfig();
    expect(auth.testAuthEnabled).toBe(false);
  });
  it("testLogin posts the handle then refreshes the session", async () => {
    document.cookie = "community_csrf=tok";
    const fetchMock = stubFetch({
      [LOGIN]: { status: 204 },
      "GET /api/me": { status: 200, body: profile(true) },
    });
    const auth = useAuthStore();
    await auth.testLogin("admin");
    const [login] = callsTo(fetchMock, LOGIN);
    const init = login[1] as RequestInit;
    expect(init.body).toBe('{"handle":"admin"}');
    expect(init.credentials).toBe("include");
    const headers = init.headers as Record<string, string>;
    expect(headers["Content-Type"]).toBe("application/json");
    expect(headers["X-CSRF-Token"]).toBe("tok");
    expect(auth.isSuperadmin()).toBe(true);
    expect(auth.testLoginError).toBeNull();
    document.cookie = "community_csrf=; Max-Age=0";
  });
  it("testLogin user yields a non-superadmin session", async () => {
    stubFetch({
      [LOGIN]: { status: 204 },
      "GET /api/me": { status: 200, body: profile(false) },
    });
    const auth = useAuthStore();
    await auth.testLogin("user");
    expect(auth.isAuthenticated()).toBe(true);
    expect(auth.isSuperadmin()).toBe(false);
  });
  it("ignores a concurrent testLogin while one is pending", async () => {
    let release!: () => void;
    const gate = new Promise<void>((r) => (release = r));
    const fetchMock = stubFetch({
      [LOGIN]: async () => {
        await gate;
        return { status: 204 };
      },
      "GET /api/me": { status: 200, body: profile(true) },
    });
    const auth = useAuthStore();
    const first = auth.testLogin("admin");
    const second = auth.testLogin("user");
    void second;
    expect(auth.testLoginPending).toBe("admin");
    release();
    await Promise.all([first, second]);
    expect(callsTo(fetchMock, LOGIN)).toHaveLength(1);
    expect(auth.testLoginPending).toBeNull();
  });
});
describe("LandingView development login", () => {
  beforeEach(() => setActivePinia(createPinia()));
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });
  const enabled = { status: 200, body: { test_auth_enabled: true } };
  it("shows the section with exactly two buttons when enabled", async () => {
    stubFetch({ "GET /api/me": ANON, [CONFIG]: enabled });
    const w = mountView();
    await flushPromises();
    expect(w.text()).toContain("Development login");
    expect(w.text()).toContain("For local development only");
    expect(demoButtons(w).map((b) => b.text())).toEqual(["Demo Admin", "Demo User"]);
    expect(w.findAll("button")[0].text()).toContain("Sign in with GitHub");
    expect(w.findAll("button")).toHaveLength(3);
    expect(w.find("input, select").exists()).toBe(false);
  });
  it.each([
    ["disabled", { status: 200, body: { test_auth_enabled: false } }],
    ["404", { status: 404 }],
    ["500", { status: 500 }],
    ["401", { status: 401 }],
    ["network", new TypeError("x")],
    ["null", { status: 200, body: null }],
    ["string flag", { status: 200, body: { test_auth_enabled: "true" } }],
  ] as [string, Reply][])("hides the section silently: %s", async (_n, reply) => {
    stubFetch({ "GET /api/me": ANON, [CONFIG]: reply });
    const w = mountView();
    await flushPromises();
    expect(w.text()).not.toContain("Development login");
    expect(w.find("[role=alert]").exists()).toBe(false);
    expect(w.findAll("button")).toHaveLength(1);
    expect(w.get("button").text()).toContain("Sign in with GitHub");
  });
  it("GitHub sign-in still redirects", async () => {
    const assign = vi.fn();
    vi.stubGlobal("location", { assign } as unknown as Location);
    stubFetch({ "GET /api/me": ANON, [CONFIG]: enabled });
    const w = mountView();
    await flushPromises();
    await w.get("button").trigger("click");
    expect(assign).toHaveBeenCalledWith("/api/auth/github/login");
  });
  it("does not request config or show the section when authenticated", async () => {
    const fetchMock = stubFetch({ "GET /api/me": { status: 200, body: profile(false) } });
    const w = mountView();
    await flushPromises();
    expect(callsTo(fetchMock, CONFIG)).toHaveLength(0);
    expect(w.text()).not.toContain("Development login");
    expect(w.text()).toContain("Sign out");
  });
  it("Demo Admin signs in and shows the signed-in state", async () => {
    let signedIn = false;
    const fetchMock = stubFetch({
      "GET /api/me": () => (signedIn ? { status: 200, body: profile(true) } : ANON),
      [CONFIG]: enabled,
      [LOGIN]: () => {
        signedIn = true;
        return { status: 204 };
      },
    });
    const w = mountView();
    await flushPromises();
    await demoButtons(w)[0].trigger("click");
    await flushPromises();
    expect(callsTo(fetchMock, LOGIN)).toHaveLength(1);
    expect((callsTo(fetchMock, LOGIN)[0][1] as RequestInit).body).toBe('{"handle":"admin"}');
    expect(w.text()).toContain("Signed in as");
    expect(w.text()).toContain("demo-admin");
    expect(w.text()).not.toContain("Development login");
    expect(useAuthStore().isSuperadmin()).toBe(true);
  });
  it("Demo User sends the user handle", async () => {
    let signedIn = false;
    const fetchMock = stubFetch({
      "GET /api/me": () => (signedIn ? { status: 200, body: profile(false) } : ANON),
      [CONFIG]: enabled,
      [LOGIN]: () => {
        signedIn = true;
        return { status: 204 };
      },
    });
    const w = mountView();
    await flushPromises();
    await demoButtons(w)[1].trigger("click");
    await flushPromises();
    expect((callsTo(fetchMock, LOGIN)[0][1] as RequestInit).body).toBe('{"handle":"user"}');
    expect(useAuthStore().isSuperadmin()).toBe(false);
    expect(useAuthStore().isAuthenticated()).toBe(true);
  });
  it("prevents duplicate submissions and shows a loading state", async () => {
    let release!: () => void;
    const gate = new Promise<void>((r) => (release = r));
    const fetchMock = stubFetch({
      "GET /api/me": ANON,
      [CONFIG]: enabled,
      [LOGIN]: async () => {
        await gate;
        return { status: 500 };
      },
    });
    const w = mountView();
    await flushPromises();
    const [admin, user] = demoButtons(w);
    await admin.trigger("click");
    await user.trigger("click");
    await admin.trigger("click");
    expect(admin.attributes("disabled")).toBeDefined();
    expect(user.attributes("disabled")).toBeDefined();
    expect(admin.find(".p-button-loading-icon, .pi-spinner").exists()).toBe(true);
    expect(user.find(".p-button-loading-icon, .pi-spinner").exists()).toBe(false);
    expect(callsTo(fetchMock, LOGIN)).toHaveLength(1);
    release();
    await flushPromises();
    expect(callsTo(fetchMock, LOGIN)).toHaveLength(1);
    const [a2, u2] = demoButtons(w);
    expect(a2.attributes("disabled")).toBeUndefined();
    expect(u2.attributes("disabled")).toBeUndefined();
  });
  const SENTINEL = "SERVER-SECRET-TEXT";
  it.each([
    [404, "Demo accounts are not available"],
    [409, "Demo accounts are inconsistent"],
    [403, "The sign-in request was rejected"],
    [415, "The sign-in request was rejected"],
    [422, "The sign-in request was rejected"],
    [500, "Could not sign in"],
  ])("shows a fixed message for HTTP %i", async (status, text) => {
    stubFetch({
      "GET /api/me": ANON,
      [CONFIG]: enabled,
      [LOGIN]: { status, body: { detail: SENTINEL } },
    });
    const w = mountView();
    await flushPromises();
    await demoButtons(w)[0].trigger("click");
    await flushPromises();
    const alert = w.get("[role=alert]");
    expect(alert.text()).toContain(text);
    expect(w.text()).not.toContain(SENTINEL);
    expect(useAuthStore().isAuthenticated()).toBe(false);
    expect(demoButtons(w).every((b) => b.attributes("disabled") === undefined)).toBe(true);
  });
  it("shows the generic message on a network failure", async () => {
    stubFetch({ "GET /api/me": ANON, [CONFIG]: enabled, [LOGIN]: new TypeError("net") });
    const w = mountView();
    await flushPromises();
    await demoButtons(w)[1].trigger("click");
    await flushPromises();
    expect(w.get("[role=alert]").text()).toContain("Could not sign in");
    expect(useAuthStore().isAuthenticated()).toBe(false);
  });
  it("shows the generic message when /api/me stays unauthenticated after 204", async () => {
    stubFetch({ "GET /api/me": ANON, [CONFIG]: enabled, [LOGIN]: { status: 204 } });
    const w = mountView();
    await flushPromises();
    await demoButtons(w)[0].trigger("click");
    await flushPromises();
    expect(w.get("[role=alert]").text()).toContain("Could not sign in");
    expect(useAuthStore().isAuthenticated()).toBe(false);
  });
  it("shows the generic message when /api/me fails after 204", async () => {
    stubFetch({ "GET /api/me": ANON, [CONFIG]: enabled, [LOGIN]: { status: 204 } });
    const w = mountView();
    await flushPromises();
    stubFetch({ [LOGIN]: { status: 204 }, "GET /api/me": { status: 500 } });
    await demoButtons(w)[0].trigger("click");
    await flushPromises();
    expect(w.get("[role=alert]").text()).toContain("Could not sign in");
    expect(useAuthStore().isAuthenticated()).toBe(false);
  });
  it("clears the error on the next attempt", async () => {
    let release!: () => void;
    const gate = new Promise<void>((r) => (release = r));
    let n = 0;
    stubFetch({
      "GET /api/me": ANON,
      [CONFIG]: enabled,
      [LOGIN]: async () => {
        if (n++ === 0) return { status: 404 };
        await gate;
        return { status: 404 };
      },
    });
    const w = mountView();
    await flushPromises();
    await demoButtons(w)[0].trigger("click");
    await flushPromises();
    expect(w.find("[role=alert]").exists()).toBe(true);
    await demoButtons(w)[0].trigger("click");
    expect(w.find("[role=alert]").exists()).toBe(false);
    release();
    await flushPromises();
  });
  it("does not use Vite environment flags", () => {
    for (const f of [
      "src/stores/auth.ts",
      "src/components/DevLoginPanel.vue",
      "src/views/LandingView.vue",
    ]) {
      const src = readFileSync(f, "utf8");
      expect(src).not.toMatch(/import\.meta\.env|VITE_/);
    }
  });
});
