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

test("coming back while signed in opens the jobs, and an ended session shows the landing page", async ({ page, context }) => {
  await signIn(page);
  await page.goto("/");
  await expect(page).toHaveURL(/\/jobs$/);
  await expect(page.getByRole("heading", { name: "Jobs", exact: true })).toBeVisible();
  // the cookie is still there, but the API no longer knows it: no redirect loop
  await context.addCookies([{ name: "warden_session", value: "ended", url: "http://localhost:3100" }]);
  await page.goto("/");
  await expect(page).toHaveURL(/3100\/$/);
  await expect(page.getByRole("link", { name: "Sign in with GitHub" }).first()).toBeVisible();
  await page.goto("/jobs");
  await expect(page).toHaveURL(/3100\/$/);
});

test("signing out goes to the landing page and stays there", async ({ page }) => {
  await signIn(page);
  await page.goto("/settings");
  await page.getByRole("button", { name: "Sign out", exact: true }).click();
  await expect(page).toHaveURL(/3100\/$/);
  await page.goto("/");
  await expect(page).toHaveURL(/3100\/$/);
  await expect(page.getByRole("link", { name: "Sign in with GitHub" }).first()).toBeVisible();
});

test("the sidebar shows today's jobs and the high-demand notice", async ({ page, request }) => {
  await signIn(page);
  await expect(page.getByRole("status").filter({ hasText: "High demand" })).toHaveCount(0);
  await request.post("http://localhost:8001/__high-demand");
  await page.reload();
  const card = page.getByRole("region", { name: "Jobs today" });
  await expect(card).toContainText("Jobs today: 1 of 1");
  await expect(card).toContainText("Resets 10 Dec, 13:30 IST"); // 08:00 UTC shown in IST
  await expect(page.getByRole("status").filter({ hasText: "High demand" })).toBeVisible();
});

test("everything clickable shows the pointer cursor; disabled controls do not", async ({ page }) => {
  await signIn(page);
  const cursor = (loc: import("@playwright/test").Locator) => loc.evaluate((el) => getComputedStyle(el).cursor);
  expect(await cursor(page.getByRole("switch", { name: "Watch tester/app-b" }))).toBe("pointer");
  expect(await cursor(page.getByRole("button", { name: "Show the policy for tester/app-b" }))).toBe("pointer");
  expect(await cursor(page.getByRole("button", { name: /Policy preset for tester\/app-a/ }))).toBe("pointer");
  expect(await cursor(page.getByText("View the YAML"))).toBe("pointer");
  expect(await cursor(page.getByRole("button", { name: /Policy preset for tester\/secret/ }))).toBe("not-allowed");
});

test("the policy preset dropdown works with the mouse and the keyboard", async ({ page }) => {
  await signIn(page);
  const trigger = page.getByRole("button", { name: "Policy preset for tester/app-b: Standard" });
  await trigger.click();
  const menu = page.getByRole("listbox", { name: "Policy preset for tester/app-b" });
  await expect(menu.getByRole("option", { name: /^Standard/ })).toHaveAttribute("aria-selected", "true");
  await expect(menu.getByText("Everything in Standard, plus a person approves every push.")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(menu).toHaveCount(0);
  await expect(trigger).toBeFocused(); // focus goes back to the button

  await page.keyboard.press("ArrowDown"); // opens the menu from the button
  await page.keyboard.press("ArrowDown");
  await page.keyboard.press("Enter");
  const strict = page.getByRole("button", { name: "Policy preset for tester/app-b: Strict" });
  await expect(strict).toBeVisible();

  await strict.click();
  await page.mouse.click(5, 5); // a click outside closes it without a change
  await expect(page.getByRole("listbox")).toHaveCount(0);
  await strict.click();
  await page.getByRole("option", { name: /^Standard/ }).click();
  await expect(page.getByRole("button", { name: "Policy preset for tester/app-b: Standard" })).toBeVisible();
  await expect(page.getByRole("button", { name: /Policy preset for tester\/secret/ })).toBeDisabled(); // private
});

test("saving a preset leaves the watch switch alone (no blink on a slow save)", async ({ page }) => {
  await signIn(page);
  // Production saves take a moment; hold the PATCH so the saving state is visible.
  let release = () => {};
  const held = new Promise<void>((r) => (release = r));
  await page.route(/\/repos\/\d+$/, async (route) => {
    if (route.request().method() === "PATCH") await held;
    await route.continue();
  });
  const watch = page.getByRole("switch", { name: "Watch tester/app-a" });
  await page.getByRole("button", { name: "Policy preset for tester/app-a: Standard" }).click();
  await page.getByRole("option", { name: /^Strict/ }).click();
  // While the preset saves, only the dropdown shows it: the switch keeps its look.
  await expect(page.getByRole("button", { name: /Policy preset for tester\/app-a/ })).toBeDisabled();
  await expect(watch).toBeEnabled();
  await expect(watch).toHaveAttribute("aria-checked", "true");
  release();
  await expect(page.getByRole("button", { name: "Policy preset for tester/app-a: Strict" })).toBeEnabled();
  await expect(watch).toHaveAttribute("aria-checked", "true");
});

test("a repository can be enabled and its effective policy shown", async ({ page }) => {
  await signIn(page);
  // New users see a policy without clicking: the first watched repo's, marked on its row.
  await expect(page.getByText("Effective policy for tester/app-a")).toBeVisible();
  await expect(page.getByRole("button", { name: "Show the policy for tester/app-a" })).toHaveAttribute("aria-pressed", "true");
  await page.getByRole("button", { name: "Show the policy for tester/app-b" }).click();
  await expect(page.getByText("Effective policy for tester/app-b")).toBeVisible();
  await expect(page.getByRole("button", { name: "Show the policy for tester/app-b" })).toHaveAttribute("aria-pressed", "true");
  const row = page.getByRole("row", { name: /tester\/app-b/ });
  const watch = page.getByRole("switch", { name: "Watch tester/app-b" });
  await expect(row.getByText("Paused", { exact: true })).toBeVisible();
  await expect(watch).toHaveAttribute("aria-checked", "false");
  await watch.click();
  await expect(row.getByText("Watching", { exact: true })).toBeVisible();
  await expect(watch).toHaveAttribute("aria-checked", "true");
  await page.getByRole("button", { name: "Show the policy for tester/app-a" }).click();
  const never = page.getByRole("region", { name: "Never" });
  await expect(never.getByText("no-push-main")).toBeVisible();
  await expect(never.getByText("when branch main, master")).toBeVisible();
  await expect(page.getByRole("region", { name: "Ask a person first" }).getByText("approve-major-pr")).toBeVisible();
  await expect(page.getByText("Standard preset")).toBeVisible();
  await page.getByText("View the YAML").click();
  await expect(page.getByText("# Warden preset: standard")).toBeVisible();
});

test("the job summary answers did it work, is it safe, how big, how long", async ({ page }) => {
  await signIn(page);
  await page.goto("/jobs/job-1");
  const summary = page.locator("section").filter({ has: page.getByRole("heading", { name: "Summary" }) });
  const cell = (label: string) => summary.locator("dl > div").filter({ has: page.getByText(label, { exact: true }) });
  await expect(cell("Outcome")).toContainText("Waiting for you");
  await expect(cell("Type errors")).toContainText("3 → 0");
  await expect(cell("Type errors")).toContainText("were in 2 files");
  await expect(cell("Tests")).toContainText("Failing → Passing");
  await expect(cell("Tests")).toContainText("2 runs");
  await expect(cell("CI on the fix")).toContainText("Passed");
  await expect(cell("CI on the fix")).toContainText("warden/zod-v4");
  await expect(cell("Code changed")).toContainText("1 file");
  await expect(cell("Code changed")).toContainText("+1 −1");
  await expect(cell("Running for")).toContainText("waiting for approval since 15:30");
  // The internal numbers sit in a closed "Run details" line.
  await expect(summary.getByText(/LLM requests/)).toBeHidden();
  await summary.getByText("Run details").click();
  await expect(summary.getByText(/9 LLM requests · 72,000 tokens · 9 agent steps/)).toBeVisible();
  // Users never see which model runs the job.
  await expect(page.getByText(/gemini|flash-lite/i)).toHaveCount(0);
});

test("the dark mode switch works on public pages and in the app, and is remembered", async ({ page }) => {
  const html = page.locator("html");
  await page.goto("/");
  await expect(html).toHaveAttribute("data-theme", "light");
  await page.getByRole("button", { name: "Dark mode" }).click();
  await expect(html).toHaveAttribute("data-theme", "dark");
  await expect(page.getByRole("button", { name: "Dark mode" })).toHaveAttribute("aria-pressed", "true");
  await page.reload();
  await expect(html).toHaveAttribute("data-theme", "dark");
  await page.goto("/benchmarks");
  await expect(html).toHaveAttribute("data-theme", "dark");
  await signIn(page);
  await expect(html).toHaveAttribute("data-theme", "dark");
  const sidebarSwitch = page.getByRole("button", { name: "Dark mode" });
  await expect(sidebarSwitch).toHaveAttribute("aria-pressed", "true"); // hydrated: set only in the browser
  await sidebarSwitch.click();
  await expect(html).toHaveAttribute("data-theme", "light");
  await page.goto("/jobs");
  await expect(html).toHaveAttribute("data-theme", "light");
});

test.describe("with the system set to dark", () => {
  test.use({ colorScheme: "dark" });
  test("a first visit starts light anyway", async ({ page }) => {
    await page.goto("/");
    await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
  });
});

test("the back button on a job page returns to the jobs list", async ({ page }) => {
  await signIn(page);
  await page.goto("/jobs/job-1");
  // The facts under the title: the policy in words (fingerprint on hover), no model name.
  await expect(page.getByText("Standard preset")).toBeVisible();
  await expect(page.getByText("Standard preset")).toHaveAttribute("title", /Fingerprint 3f9a0c1d2e/);
  await expect(page.getByRole("link", { name: "#7" })).toHaveAttribute("href", /pull\/7$/);
  await expect(page.getByText(/^Model /)).toHaveCount(0);
  await page.getByRole("link", { name: "Back to all jobs" }).click();
  await expect(page).toHaveURL(/\/jobs$/);
  await expect(page.getByRole("heading", { name: "Jobs", level: 1 })).toBeVisible();
});

test("the timeline reads as events: grouped routine steps, highlights and a key-events filter", async ({ page }) => {
  await signIn(page);
  await page.goto("/jobs/job-1");
  await expect(page.getByText("Blocked: push")).toBeVisible();
  await expect(page.getByText("no-push-main")).toBeVisible();
  await expect(page.getByText("Edited 2 files: src/errors.ts, src/parse.ts")).toBeVisible(); // folded
  await expect(page.getByText("Read 2 files")).toBeVisible();
  await expect(page.getByText("Pushed the fix to warden/zod-v4")).toBeVisible();
  await expect(page.getByText("Asked to open the pull request")).toBeVisible();
  await expect(page.getByText("TypeScript errors: 3 in 2 files (tests did not run):", { exact: true })).toBeVisible();
  await expect(page.getByRole("list", { name: "Timeline totals" })).toContainText("2 test runs, last passed");
  await page.getByText("Key events only").click();
  await expect(page.getByText("Read 2 files")).toHaveCount(0);
  await expect(page.getByText("Blocked: push")).toBeVisible();
  // A one-line result is the summary itself: no "Show output" repeating it.
  const codemod = page.getByRole("listitem").filter({ hasText: "Ran the official codemod" });
  await expect(codemod.getByText("exit 0; changed 2 files under src/")).toBeVisible();
  await expect(codemod.getByText("Show output")).toHaveCount(0);
  await page.getByText("Key events only").click();
  await page.getByText("Show output").first().click();
  await expect(page.getByText("Property 'errors' does not exist")).toBeVisible();
  // the summary line shown above is not repeated inside the output
  const output = page.locator("pre").filter({ hasText: "Property 'errors' does not exist" });
  await expect(output).toContainText("FAILED (exit code 1)");
  await expect(output).not.toContainText("TypeScript errors: 3 in 2 files");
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

test("the admin page is a 404 for users and manages accounts for admins", async ({ page, request }) => {
  await signIn(page);
  await expect(page.getByRole("link", { name: "Admin" })).toHaveCount(0);
  // Streaming fixes the status at 200 (Next 16 Cache Components), so the page shows the same
  // not-found screen as any missing page, marked noindex; the API itself 404s every /admin route.
  await page.goto("/admin");
  await expect(page.getByRole("heading", { name: "Not found" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Pause user jobs" })).toHaveCount(0);

  await request.post("http://localhost:8001/__as-admin");
  await page.goto("/admin");
  await expect(page.getByRole("link", { name: "Admin" })).toBeVisible();
  const row = page.getByRole("row", { name: /newcomer/ });
  await expect(row.getByText("Waitlist", { exact: true })).toBeVisible();
  await page.getByRole("tab", { name: /Waitlisted/ }).click();
  await expect(page.getByRole("table", { name: "Accounts" }).getByRole("row", { name: /tester/ })).toHaveCount(0);
  await page.getByRole("tab", { name: /All/ }).click();
  await page.getByRole("button", { name: "Allow newcomer" }).click();
  await expect(row.getByText("Allowed", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Sign out newcomer everywhere" }).click();
  await expect(page.getByText("newcomer: ended 2 session(s).")).toBeVisible();
  await expect(page.getByRole("button", { name: "Allow tester" })).toHaveCount(0); // admins have no status actions
  await page.getByRole("button", { name: "Pause user jobs" }).click();
  await expect(page.getByRole("button", { name: "Resume user jobs" })).toBeVisible();
});

test("the sidebar stays put while the page scrolls", async ({ page }, info) => {
  test.skip(info.project.name !== "desktop", "the sidebar stacks above the content on a phone");
  await signIn(page);
  await page.goto("/jobs/job-1");
  const nav = page.getByRole("navigation", { name: "Main" });
  const before = await nav.boundingBox();
  await page.mouse.wheel(0, 2000);
  await expect.poll(async () => (await nav.boundingBox())?.y).toBe(before?.y);
  // and the summary comes before the timeline on the job page
  const order = await page.locator("h2").allTextContents();
  expect(order.indexOf("Summary")).toBeLessThan(order.indexOf("Timeline"));
});

test("the recorded run plays signed out, from the landing page, with no API calls", async ({ page }) => {
  const apiCalls: string[] = [];
  page.on("request", (r) => {
    if (r.url().startsWith("http://localhost:8001")) apiCalls.push(r.url());
  });
  await page.goto("/");
  await page.getByRole("link", { name: "Watch a recorded run" }).click();
  await expect(page).toHaveURL(/\/demo$/);
  await expect(page.getByRole("heading", { name: "A recorded run" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Approved by adityaxxz" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Timeline" })).toBeVisible();
  await expect(page.getByText("approve-major-pr").first()).toBeVisible();
  await expect(page.getByText("src/admin.ts").first()).toBeVisible();
  expect(apiCalls).toEqual([]); // D-34: a static snapshot
});

test("benchmarks show the measured results signed out, with no API calls", async ({ page }) => {
  const apiCalls: string[] = [];
  page.on("request", (r) => {
    if (r.url().startsWith("http://localhost:8001")) apiCalls.push(r.url());
  });
  await page.goto("/");
  await page.getByRole("link", { name: "All results" }).click();
  await expect(page).toHaveURL(/\/benchmarks$/);
  await expect(page.getByRole("heading", { name: "Upgrade agent: breaking changes fixed" })).toBeVisible();
  const lru = page.getByRole("row", { name: /lru-cache 6 to 11/ }).first();
  await expect(lru).toContainText("6, 11, 11");
  await expect(lru).toContainText("no codemod exists");
  // 4.2: the real-world results, with the plain-agent caveat and the held-out label
  await expect(page.getByRole("heading", { name: "Upgrade agent on real projects" })).toBeVisible();
  await expect(page.getByText(/never got started/).first()).toBeVisible();
  await expect(page.getByRole("row", { name: /martian/ })).toContainText("held out (never tuned on)");
  await expect(page.getByText("0 duplicate side effects").first()).toBeVisible();
  expect(apiCalls).toEqual([]);
});

test("an MCP token is shown once, listed by its prefix, and revoked", async ({ page }) => {
  await signIn(page);
  await page.goto("/settings");
  await page.getByLabel("Token name").fill("Claude on my laptop");
  await page.getByRole("button", { name: "Create token" }).click();
  await expect(page.getByTestId("new-token")).toHaveText(/^wdn_/);
  await expect(page.getByText("/mcp/").first()).toBeVisible();
  await page.getByRole("button", { name: "Done" }).click();
  await expect(page.getByTestId("new-token")).toHaveCount(0);
  const row = page.getByRole("listitem").filter({ hasText: "Claude on my laptop" });
  await expect(row).toContainText("never used");
  await row.getByRole("button", { name: "Revoke" }).click();
  await expect(page.getByText("No tokens yet.")).toBeVisible();
});

test("the admin overview shows quota, sandbox credit and eval progress; a retry needs a confirm", async ({ page, request }) => {
  await request.post("http://localhost:8001/__as-admin");
  await signIn(page);
  await page.goto("/admin");
  await expect(page.getByRole("meter", { name: "Evals and dev" })).toHaveAttribute("aria-valuenow", "612");
  await expect(page.getByText("$93.88")).toBeVisible();
  await expect(page.getByText("Plain-agent arm is ON (D-46).")).toBeVisible();
  const row = page.getByRole("row", { name: /pilot1/ });
  await expect(row).toContainText("22 / 48");
  await expect(row).toContainText("~1.1 days");
  await row.getByRole("button", { name: "Retry errored" }).click();
  const confirm = page.getByRole("alertdialog", { name: "Confirm the retry" });
  await expect(confirm).toContainText("83 Gemini requests");
  await confirm.getByRole("button", { name: "Confirm and queue" }).click();
  await expect(page.getByRole("status").filter({ hasText: "Queued 2 episodes" })).toContainText("as batch pilot1-retry");
});

test("no page is wider than the screen (a phone would zoom out and misplace taps)", async ({ page, request }) => {
  await request.post("http://localhost:8001/__as-admin");
  await signIn(page);
  for (const path of ["/", "/demo", "/benchmarks", "/repos", "/jobs", "/jobs/job-1", "/settings", "/admin"]) {
    await page.goto(path);
    await page.waitForLoadState("networkidle");
    const [inner, scroll] = await page.evaluate(() => [innerWidth, document.documentElement.scrollWidth]);
    expect(scroll, path).toBeLessThanOrEqual(inner);
  }
});

test("a committed policy file shows as Custom; presets that cannot apply are dimmed", async ({ page }) => {
  await signIn(page);
  // the file applies: Custom is selected, the presets are visible but cannot be picked
  const fileRepo = page.getByRole("button", { name: "Policy preset for tester/app-file: Custom" });
  await expect(fileRepo).toBeVisible();
  await fileRepo.click();
  const menu = page.getByRole("listbox", { name: "Policy preset for tester/app-file" });
  await expect(menu.getByRole("option", { name: /Custom/ })).toHaveAttribute("aria-selected", "true");
  for (const name of [/Standard/, /Strict/]) {
    await expect(menu.getByRole("option", { name })).toHaveAttribute("aria-disabled", "true");
  }
  await expect(menu.getByText("Not used while .warden/policy.yaml is committed.").first()).toBeVisible();
  await menu.getByRole("option", { name: /Strict/ }).click({ force: true }); // dimmed: nothing changes
  await expect(menu).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(fileRepo).toBeVisible();
  // no file: the presets work and Custom is the dimmed one
  await page.getByRole("button", { name: "Policy preset for tester/app-b: Standard" }).click();
  const other = page.getByRole("listbox", { name: "Policy preset for tester/app-b" });
  await expect(other.getByRole("option", { name: /Custom/ })).toHaveAttribute("aria-disabled", "true");
  await expect(other.getByRole("option", { name: /Strict/ })).toHaveAttribute("aria-disabled", "false");
  await page.keyboard.press("Escape");
  await page.getByRole("button", { name: "Show the policy for tester/app-file" }).click();
  await expect(page.getByText("From the file committed on the default branch; it replaces the preset.")).toBeVisible();
});

test("the policy in use is right on the first paint, without waiting for the browser", async ({ page }) => {
  // The browser may not ask for any policy: what the table shows must come from the server.
  await page.route(/\/repos\/\d+\/policy$/, (route) => route.abort());
  await signIn(page);
  await expect(page.getByRole("button", { name: "Policy preset for tester/app-file: Custom" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Policy preset for tester/app-b: Standard" })).toBeVisible();
  await expect(page.getByText("Effective policy for tester/app-a")).toBeVisible(); // card filled by the server too
});
