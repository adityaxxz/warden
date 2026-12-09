import { type Page, test } from "@playwright/test";

// Not a test: `SHOTS_DIR=... npx playwright test screenshots --project=desktop` saves screens.
const dir = process.env.SHOTS_DIR;
test.skip(!dir, "set SHOTS_DIR to capture screenshots");

// The sidebar is sticky, so a stitched full-page capture would show it mid-page: grow the window to
// the page's height instead, then take an ordinary screenshot.
async function shot(page: Page, name: string) {
  await page.setViewportSize({ width: 1280, height: 720 });
  const height = await page.evaluate(() => document.documentElement.scrollHeight);
  await page.setViewportSize({ width: 1280, height: Math.max(720, height) });
  await page.screenshot({ path: `${dir}/${name}.png` });
  await page.setViewportSize({ width: 1280, height: 720 });
}

test("capture screens", async ({ page, request }) => {
  await request.post("http://localhost:8001/__reset");
  await page.goto("/");
  await shot(page, "landing");
  // The recorded run is long (every gate decision): capture its top, where the story starts.
  await page.goto("/demo");
  await page.getByRole("heading", { name: /Approved by/ }).waitFor();
  await page.setViewportSize({ width: 1280, height: 1100 });
  await page.screenshot({ path: `${dir}/demo.png` });
  await page.setViewportSize({ width: 1280, height: 720 });
  await page.goto("/");
  await page.getByRole("link", { name: "Sign in with GitHub" }).first().click();
  await page.waitForURL(/\/repos$/);
  await page.getByRole("button", { name: "Show the policy for tester/app-a" }).click();
  await page.getByText("no-push-main").waitFor();
  await shot(page, "repos");
  await page.goto("/jobs");
  await page.getByRole("link", { name: "Review" }).waitFor();
  await shot(page, "jobs");
  await page.goto("/jobs/job-1");
  await page.getByText("src/errors.ts (modified)").click();
  await shot(page, "job");
  await page.goto("/settings");
  await page.getByRole("heading", { name: "Delete account" }).waitFor();
  await shot(page, "settings");
  await request.post("http://localhost:8001/__as-admin");
  await page.goto("/admin");
  await page.getByRole("row", { name: /newcomer/ }).waitFor();
  await shot(page, "admin");
});
