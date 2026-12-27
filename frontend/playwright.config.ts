import { defineConfig } from "@playwright/test";
const baseURL = "http://127.0.0.1:18766";
export default defineConfig({
  testDir: "./e2e",
  workers: 1,
  use: { baseURL, viewport: { width: 1240, height: 800 } },
  webServer: [18766, 18767].flatMap((port) => {
    const apiPort = port + 1000;
    const origin = `http://127.0.0.1:${port}`;
    const api = {
      command: "uv run --locked python -m tests.preview",
      cwd: "..",
      env: {
        PREVIEW_PORT: String(apiPort),
        PREVIEW_FRONTEND_PORT: String(port),
        PREVIEW_FIXTURES: port === 18766 ? "1" : "0",
        PREVIEW_SITE: port === 18767 ? "1" : "0",
      },
      port: apiPort,
      timeout: 90000,
    };
    const frontend = {
      // pnpm runs scripts in a separate process group on Linux, outside Playwright's teardown.
      command: "node server/index.mjs",
      env: {
        PORT: String(port),
        PUBLIC_ORIGIN: origin,
        HOST: "127.0.0.1",
        API_ORIGIN: `http://127.0.0.1:${apiPort}`,
      },
      url: origin + "/readyz",
      timeout: 90000,
    };
    return [api, frontend];
  }),
});
