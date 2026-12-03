// @vitest-environment node
import { createServer, loadConfigFromFile, type ViteDevServer, type UserConfig } from "vite";
import http from "node:http";
import type { AddressInfo } from "node:net";
import { fileURLToPath } from "node:url";
import { afterAll, beforeAll, describe, expect, it } from "vitest";

const CONFIG_FILE = fileURLToPath(new URL("../../vite.config.ts", import.meta.url));
const COOKIE = "community_session=abc; Path=/; HttpOnly";

async function loadRealConfig(): Promise<UserConfig> {
  const loaded = await loadConfigFromFile({ command: "serve", mode: "development" }, CONFIG_FILE);
  if (!loaded) throw new Error("vite.config.ts not found");
  return loaded.config;
}

describe("vite.config.ts (static)", () => {
  const saved = process.env.VITE_API_PROXY_TARGET;
  afterAll(() => {
    if (saved === undefined) delete process.env.VITE_API_PROXY_TARGET;
    else process.env.VITE_API_PROXY_TARGET = saved;
  });

  it("disables CORS and keeps host, proxy and allowedHosts defaults", async () => {
    delete process.env.VITE_API_PROXY_TARGET;
    const server = (await loadRealConfig()).server!;
    expect(server.cors).toBe(false);
    expect(server.host).toBe(true);
    expect(server.port).toBe(5173);
    expect(server).not.toHaveProperty("allowedHosts");
    const proxy = server.proxy as Record<string, { target: string; changeOrigin: boolean }>;
    expect(proxy["/api"].changeOrigin).toBe(true);
    expect(proxy["/api"].target).toBe("http://api:8000");
  });
});

interface Recorded {
  method: string;
  url: string;
  origin?: string;
  contentType?: string;
}

interface Reply {
  status: number;
  headers: http.IncomingHttpHeaders;
  body: string;
}

function request(
  port: number,
  method: string,
  path: string,
  headers: Record<string, string> = {},
  body?: string,
): Promise<Reply> {
  return new Promise((resolve, reject) => {
    const req = http.request(
      { host: "127.0.0.1", port, method, path, headers, timeout: 10_000 },
      (res) => {
        let data = "";
        res.on("data", (c) => (data += c));
        res.on("end", () => resolve({ status: res.statusCode!, headers: res.headers, body: data }));
      },
    );
    req.on("timeout", () => req.destroy(new Error("request timeout")));
    req.on("error", reject);
    if (body !== undefined) req.write(body);
    req.end();
  });
}

describe("Vite dev server CORS (behavioral)", () => {
  const saved = process.env.VITE_API_PROXY_TARGET;
  const received: Recorded[] = [];
  let backend: http.Server;
  let vite: ViteDevServer;
  let vitePort: number;

  beforeAll(async () => {
    backend = http.createServer((req, res) => {
      received.push({
        method: req.method!,
        url: req.url!,
        origin: req.headers.origin,
        contentType: req.headers["content-type"],
      });
      req.resume();
      if (req.method === "OPTIONS") {
        res.writeHead(405, { "x-backend": "yes" });
      } else if (req.method === "GET") {
        res.writeHead(200, {
          "content-type": "application/json",
          "x-backend": "yes",
        });
        res.end('{"test_auth_enabled":false}');
        return;
      } else {
        res.writeHead(204, { "set-cookie": COOKIE, "x-backend": "yes" });
      }
      res.end();
    });
    await new Promise<void>((r) => backend.listen(0, "127.0.0.1", r));
    process.env.VITE_API_PROXY_TARGET = `http://127.0.0.1:${(backend.address() as AddressInfo).port}`;

    vite = await createServer({
      configFile: CONFIG_FILE,
      root: fileURLToPath(new URL("../../", import.meta.url)),
      logLevel: "silent",
      clearScreen: false,
      server: { port: 0, host: "127.0.0.1", hmr: false, watch: null },
    });
    await vite.listen();
    vitePort = (vite.httpServer!.address() as AddressInfo).port;
  }, 60_000);

  afterAll(async () => {
    await vite?.close();
    await new Promise<void>((r) => (backend ? backend.close(() => r()) : r()));
    if (saved === undefined) delete process.env.VITE_API_PROXY_TARGET;
    else process.env.VITE_API_PROXY_TARGET = saved;
  }, 30_000);

  it("uses the real config (cors disabled)", () => {
    expect(vite.config.server.cors).toBe(false);
  });

  it.each(["http://localhost:3000", "http://127.0.0.1:4000", "http://evil.example"])(
    "preflight from %s gets no CORS headers and is answered by the backend",
    async (origin) => {
      const before = received.length;
      const res = await request(vitePort, "OPTIONS", "/api/test-auth/login", {
        Origin: origin,
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "content-type",
      });
      expect(res.status).toBe(405);
      expect(res.headers["x-backend"]).toBe("yes");
      for (const h of [
        "access-control-allow-origin",
        "access-control-allow-methods",
        "access-control-allow-headers",
        "access-control-allow-credentials",
      ]) {
        expect(res.headers[h]).toBeUndefined();
      }
      expect(received.length).toBe(before + 1);
      expect(received.at(-1)).toMatchObject({ method: "OPTIONS", origin });
    },
  );

  it("foreign-origin POST has no ACAO", async () => {
    const res = await request(
      vitePort,
      "POST",
      "/api/test-auth/login",
      { Origin: "http://evil.example", "Content-Type": "application/json" },
      '{"handle":"admin"}',
    );
    expect(res.headers["access-control-allow-origin"]).toBeUndefined();
  });

  it("same-origin GET and POST pass through the proxy", async () => {
    const get = await request(vitePort, "GET", "/api/auth/config");
    expect(get.status).toBe(200);
    expect(JSON.parse(get.body)).toEqual({ test_auth_enabled: false });
    expect(get.headers["access-control-allow-origin"]).toBeUndefined();

    const post = await request(
      vitePort,
      "POST",
      "/api/test-auth/login",
      {
        "Content-Type": "application/json",
        Origin: `http://127.0.0.1:${vitePort}`,
      },
      '{"handle":"admin"}',
    );
    expect(post.status).toBe(204);
    expect(post.headers["set-cookie"]).toEqual([COOKIE]);
    expect(received.at(-1)).toMatchObject({
      method: "POST",
      url: "/api/test-auth/login",
      contentType: "application/json",
    });
  });
});
