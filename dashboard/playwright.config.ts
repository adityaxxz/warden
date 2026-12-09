import { defineConfig, devices } from "@playwright/test";

// The dashboard against a fake Warden API (e2e/fake-api.mjs): no real API, database or GitHub.
const DASHBOARD = "http://localhost:3100";
const API = "http://localhost:8001";

export default defineConfig({
  testDir: "./e2e",
  timeout: 60_000,
  retries: process.env.CI ? 1 : 0,
  use: { baseURL: DASHBOARD, trace: "retain-on-failure" },
  projects: [
    { name: "desktop", use: { ...devices["Desktop Chrome"] } },
    { name: "phone", use: { ...devices["Pixel 7"] } },
  ],
  workers: 1, // one fake API with shared state
  webServer: [
    {
      command: "node e2e/fake-api.mjs",
      url: `${API}/health`,
      env: { FAKE_API_PORT: "8001", DASHBOARD_ORIGIN: DASHBOARD },
      reuseExistingServer: false,
    },
    {
      command: "npx next dev --port 3100",
      url: DASHBOARD,
      env: { API_URL: API, NEXT_PUBLIC_API_URL: API },
      timeout: 120_000,
      reuseExistingServer: false,
    },
  ],
});
