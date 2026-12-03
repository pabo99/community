import { fileURLToPath, URL } from "node:url";

import tailwindcss from "@tailwindcss/vite";
import vue from "@vitejs/plugin-vue";
import { defineConfig } from "vite";

// https://vite.dev/config/
export default defineConfig({
  plugins: [vue(), tailwindcss()],
  resolve: {
    alias: {
      "@": fileURLToPath(new URL("./src", import.meta.url)),
    },
  },
  server: {
    // Listen on all interfaces so the dev server is reachable from the host
    // when running inside the Docker Compose `frontend` container.
    host: true,
    port: 5173,
    // The app is same-origin through the /api proxy below, so CORS is not
    // needed. Vite's default would answer preflights itself for any
    // localhost/127.0.0.1/[::1] origin on any port. Disabling it means other
    // origins (Storybook, other local apps) cannot call this dev server via
    // browser CORS; such tools must use the proxy or an explicit override.
    cors: false,
    // Native file watching is used by default; HMR works through the bind
    // mount. If a host filesystem does not deliver change events into the
    // container, set CHOKIDAR_USEPOLLING=true to enable polling as a fallback.
    watch: {
      usePolling: process.env.CHOKIDAR_USEPOLLING === "true",
    },
    // Same-origin proxy: the browser always talks to the frontend origin and
    // calls /api/*, so session cookies stay first-party (SameSite=Lax works).
    // The target is configurable because the backend hostname differs between
    // Docker ("http://api:8000") and host-based dev ("http://localhost:8000").
    // Defaults to the Docker service name used by docker-compose.
    proxy: {
      "/api": {
        target: process.env.VITE_API_PROXY_TARGET ?? "http://api:8000",
        changeOrigin: true,
      },
    },
  },
});
