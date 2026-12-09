import { expect, test } from "@playwright/test";

test.beforeEach(async ({ request }) => {
  await request.post("http://localhost:8001/__reset"); // each test starts from the same state
});

const signIn = async (page: import("@playwright/test").Page) => {
  await page.goto("/");
  await page.getByRole("link", { name: "Sign in with GitHub" }).first().click();
  await expect(page).toHaveURL(/\/repos$/);
};

test("signed out goes to the landing page, and signing in lands on repositories", async ({ page }) => {
  await page.goto("/jobs");
  await expect(page).toHaveURL(/\/$/);
  await expect(page.getByRole("heading", { level: 1 })).toContainText("Major upgrades");
  await signIn(page);
  await expect(page.getByRole("heading", { name: "Repositories" })).toBeVisible();
  await expect(page.getByText("Private repos can't be enabled during the beta")).toBeVisible();
});

test("the sidebar shows today's jobs and the high-demand notice", async ({ page, request }) => {
  await signIn(page);
  await expect(page.getByRole("status").filter({ hasText: "High demand" })).toHaveCount(0);
  await request.post("http://localhost:8001/__high-demand");
  await page.reload();
  const card = page.getByRole("region", { name: "Jobs today" });
  await expect(card).toContainText("Jobs today: 1 of 1");
  await expect(card).toContainText("Resets 10 Dec");
  await expect(page.getByRole("status").filter({ hasText: "High demand" })).toBeVisible();
});

test("a repository can be enabled and its effective policy shown", async ({ page }) => {
  await signIn(page);
  const row = page.getByRole("row", { name: /tester\/app-b/ });
  await expect(row.getByText("Paused")).toBeVisible();
  await page.getByRole("button", { name: "Enable tester/app-b" }).click();
  await expect(row.getByText("Watching")).toBeVisible();
  await page.getByRole("button", { name: "Show the policy for tester/app-a" }).click();
  await expect(page.getByText("# Warden preset: standard")).toBeVisible();
});

test("a pending approval is approved from the job page", async ({ page }) => {
  await signIn(page);
  await page.goto("/jobs");
  await expect(page.getByText(/waiting for your approval/).first()).toBeVisible();
  await page.getByRole("link", { name: "Review" }).click();
  await expect(page.getByRole("heading", { name: "Warden is waiting for your approval" })).toBeVisible();
  await expect(page.getByText("no-push-main")).toBeVisible(); // the denied push is on the timeline
  await page.getByLabel("Note (optional)").fill("looks right");
  await page.getByRole("button", { name: "Approve" }).click();
  await expect(page.getByRole("heading", { name: /Approved by tester/ })).toBeVisible();
  await page.getByText("src/errors.ts (modified)").click();
  await expect(page.getByText("+x = err.issues")).toBeVisible();
});

test("deleting the account needs the login typed and says what is erased", async ({ page }) => {
  await signIn(page);
  await page.goto("/settings");
  await expect(page.getByText("This cannot be undone")).toBeVisible();
  await page.getByRole("button", { name: "Delete account" }).click();
  const confirm = page.getByRole("button", { name: "Delete my account and its data" });
  await expect(confirm).toBeDisabled();
  await page.getByLabel(/Type your GitHub login/).fill("someone-else");
  await expect(confirm).toBeDisabled();
  await page.getByLabel(/Type your GitHub login/).fill("tester");
  await confirm.click();
  await expect(page).toHaveURL(/\/$/);
});
