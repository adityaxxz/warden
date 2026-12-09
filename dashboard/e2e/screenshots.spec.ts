import { test } from "@playwright/test";

// Not a test: `SHOTS_DIR=... npx playwright test screenshots --project=desktop` saves screens.
const dir = process.env.SHOTS_DIR;
test.skip(!dir, "set SHOTS_DIR to capture screenshots");

test("capture screens", async ({ page, request }) => {
  await request.post("http://localhost:8001/__reset");
  await page.goto("/");
  await page.screenshot({ path: `${dir}/landing.png`, fullPage: true });
  await page.getByRole("link", { name: "Sign in with GitHub" }).first().click();
  await page.waitForURL(/\/repos$/);
  await page.getByRole("button", { name: "Show the policy for tester/app-a" }).click();
  await page.getByText("# Warden preset").waitFor();
  await page.screenshot({ path: `${dir}/repos.png`, fullPage: true });
  await page.goto("/jobs");
  await page.getByRole("link", { name: "Review" }).waitFor();
  await page.screenshot({ path: `${dir}/jobs.png`, fullPage: true });
  await page.goto("/jobs/job-1");
  await page.getByText("src/errors.ts (modified)").click();
  await page.screenshot({ path: `${dir}/job.png`, fullPage: true });
  await page.goto("/settings");
  await page.getByRole("heading", { name: "Delete account" }).waitFor();
  await page.screenshot({ path: `${dir}/settings.png`, fullPage: true });
});
