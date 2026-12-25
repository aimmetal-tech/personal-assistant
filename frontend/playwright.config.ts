import { defineConfig } from "@playwright/test";
const baseURL = "http://127.0.0.1:18766";
export default defineConfig({
  testDir: "./e2e",
  workers: 1,
  use: { baseURL, viewport: { width: 1240, height: 800 } },
  webServer: [
    {
      command: "uv run --locked python -m tests.preview",
      cwd: "..",
      env: { PREVIEW_PORT: "18766", PREVIEW_FIXTURES: "1" },
      url: baseURL + "/readyz",
      timeout: 90000,
    },
    {
      command: "uv run --locked python -m tests.preview",
      cwd: "..",
      env: { PREVIEW_PORT: "18767", PREVIEW_SITE: "1" },
      url: "http://127.0.0.1:18767/readyz",
      timeout: 90000,
    },
  ],
});
