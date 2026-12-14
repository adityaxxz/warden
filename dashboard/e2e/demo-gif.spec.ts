import { type Page, test } from "@playwright/test";

// Not a test: `GIF_DIR=... npx playwright test demo-gif --project=desktop` records the README demo
// video. The dashboard part runs on the fake API's test data; it ends on /demo, a real recorded job
// whose fix PR opened. To GIF (under 5 MB so GitHub shows it inline):
//   V="fps=7,scale=800:-1:flags=lanczos"
//   ffmpeg -i demo.webm -vf "$V,palettegen=max_colors=96:stats_mode=diff" pal.png
//   ffmpeg -i demo.webm -i pal.png -lavfi "$V[x];[x][1:v]paletteuse=dither=none:diff_mode=rectangle" demo.gif
const dir = process.env.GIF_DIR;
test.skip(!dir, "set GIF_DIR to record the demo video");

test.use({
  viewport: { width: 1280, height: 720 },
  video: { mode: "on", size: { width: 1280, height: 720 } },
});

// Recorded video has no mouse pointer: draw one that follows the mouse.
const CURSOR = `
  window.addEventListener("DOMContentLoaded", () => {
    const c = document.createElement("div");
    c.style.cssText = "position:fixed;z-index:99999;width:18px;height:18px;border-radius:50%;" +
      "background:rgba(37,99,235,.55);border:2px solid #fff;box-shadow:0 0 0 1px rgba(0,0,0,.3);" +
      "pointer-events:none;transform:translate(-50%,-50%);left:-40px;top:-40px;transition:transform .1s";
    document.body.appendChild(c);
    const hide = document.createElement("style"); // the Next.js dev badge is not part of the product
    hide.textContent = "nextjs-portal{display:none!important}";
    document.head.appendChild(hide);
    addEventListener("mousemove", (e) => { c.style.left = e.clientX + "px"; c.style.top = e.clientY + "px"; }, true);
    addEventListener("mousedown", () => { c.style.transform = "translate(-50%,-50%) scale(.7)"; }, true);
    addEventListener("mouseup", () => { c.style.transform = "translate(-50%,-50%)"; }, true);
  });
`;

const pause = (page: Page, ms: number) => page.waitForTimeout(ms);

async function glide(page: Page, target: ReturnType<Page["locator"]>) {
  const box = await target.boundingBox();
  if (box) await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2, { steps: 20 });
  await pause(page, 300);
}

async function click(page: Page, target: ReturnType<Page["locator"]>) {
  await target.scrollIntoViewIfNeeded();
  await glide(page, target);
  await target.click();
}

async function scroll(page: Page, by: number) {
  for (let i = 0; i < 10; i++) {
    await page.mouse.wheel(0, by / 10);
    await pause(page, 60);
  }
}

test("record the demo", async ({ page, request }) => {
  test.setTimeout(180_000);
  await request.post("http://localhost:8001/__reset");
  await page.addInitScript(CURSOR);

  await page.goto("/");
  await pause(page, 2500);
  await click(page, page.getByRole("link", { name: "Sign in with GitHub" }).first());
  await page.waitForURL(/\/repos$/);
  await pause(page, 1500);

  await click(page, page.getByRole("switch", { name: "Watch tester/app-b" }));
  await page.getByRole("row", { name: /tester\/app-b/ }).getByText("Watching", { exact: true }).waitFor();
  await pause(page, 1200);
  await click(page, page.getByRole("button", { name: "Show the policy for tester/app-a" }));
  await page.getByText("no-push-main").first().waitFor();
  await pause(page, 1000);
  await scroll(page, 400);
  await pause(page, 2500);

  await page.goto("/jobs");
  await pause(page, 1500);
  await click(page, page.getByRole("link", { name: "Review" }));
  await page.getByRole("heading", { name: "Warden is waiting for your approval" }).waitFor();
  await pause(page, 2500);
  await scroll(page, 500);
  await pause(page, 2000);
  await scroll(page, -500);
  const note = page.getByLabel("Note (optional)");
  await click(page, note);
  await note.pressSequentially("looks right", { delay: 80 });
  await pause(page, 500);
  await click(page, page.getByRole("button", { name: "Approve" }));
  await page.getByRole("heading", { name: /Approved by tester/ }).waitFor();
  await pause(page, 2500);

  await page.goto("/demo");
  await page.getByRole("heading", { name: /Approved by/ }).waitFor();
  await pause(page, 2500);
  await glide(page, page.getByRole("link", { name: "Fix PR" }));
  await pause(page, 2000);
  await scroll(page, 700);
  await pause(page, 2000);
  await scroll(page, 900);
  await pause(page, 2500);
  // The video is saved when the page closes; Playwright copies it into GIF_DIR below.
  await page.close();
  await page.video()?.saveAs(`${dir}/demo.webm`);
});
