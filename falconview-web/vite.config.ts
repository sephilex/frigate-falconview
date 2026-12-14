/// <reference types="vitest/config" />
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { defineConfig, type Plugin } from "vite";
import react from "@vitejs/plugin-react-swc";

const rootDir = path.dirname(fileURLToPath(import.meta.url));
const proxyHost = process.env.PROXY_HOST || "localhost:5000";

// Shared dictionaries live in the classic UI. During local development they
// are served read-only from ../web/public/locales so the new UI can use them
// without a backend. Set FV_LOCALES_FROM_PROXY=1 to fetch them from
// PROXY_HOST instead.
const sharedLocalesDir = path.resolve(rootDir, "../web/public/locales");
const useLocalesProxy = process.env.FV_LOCALES_FROM_PROXY === "1";

function sharedLocales(): Plugin {
  return {
    name: "fv-shared-locales",
    apply: "serve",
    configureServer(server) {
      server.middlewares.use("/locales/", (req, res, next) => {
        const rel = decodeURIComponent((req.url ?? "").split("?")[0]);
        const file = path.resolve(sharedLocalesDir, `.${rel}`);
        if (
          !file.startsWith(sharedLocalesDir + path.sep) ||
          !file.endsWith(".json") ||
          !fs.existsSync(file)
        ) {
          next();
          return;
        }
        res.setHeader("Content-Type", "application/json");
        fs.createReadStream(file).pipe(res);
      });
    },
  };
}

function loginDevEntry(): Plugin {
  return {
    name: "fv-login-dev-entry",
    apply: "serve",
    configureServer(server) {
      server.middlewares.use((req, _res, next) => {
        const rawUrl = req.url ?? "";
        const qIndex = rawUrl.indexOf("?");
        const pathname = qIndex === -1 ? rawUrl : rawUrl.slice(0, qIndex);
        if (pathname === "/fv/login") {
          const query = qIndex === -1 ? "" : rawUrl.slice(qIndex);
          req.url = `/fv/login.html${query}`;
        }
        next();
      });
    },
  };
}

// https://vitejs.dev/config/
export default defineConfig({
  // The production base is passed on the command line
  // (--base=/BASE_PATH/fv/) and rewritten by nginx at request time.
  base: "/fv/",
  build: {
    rollupOptions: {
      input: {
        main: path.resolve(rootDir, "index.html"),
        login: path.resolve(rootDir, "login.html"),
      },
    },
  },
  server: {
    proxy: {
      "/api": {
        target: `http://${proxyHost}`,
        ws: true,
      },
      "/vod": {
        target: `http://${proxyHost}`,
      },
      "/clips": {
        target: `http://${proxyHost}`,
      },
      "/exports": {
        target: `http://${proxyHost}`,
      },
      "/ws": {
        target: `ws://${proxyHost}`,
        ws: true,
      },
      "/live": {
        target: `ws://${proxyHost}`,
        changeOrigin: true,
        ws: true,
      },
      ...(useLocalesProxy
        ? { "/locales": { target: `http://${proxyHost}` } }
        : {}),
    },
  },
  plugins: [
    react(),
    loginDevEntry(),
    ...(useLocalesProxy ? [] : [sharedLocales()]),
  ],
  resolve: {
    alias: {
      "@": path.resolve(rootDir, "./src"),
    },
  },
  test: {
    environment: "jsdom",
    include: ["src/**/*.test.{ts,tsx}"],
    setupFiles: ["./src/test/setup.ts"],
    restoreMocks: true,
  },
});
