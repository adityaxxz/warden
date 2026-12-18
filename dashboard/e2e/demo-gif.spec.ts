import { mkdirSync, writeFileSync } from "node:fs";

import { type Locator, type Page, test } from "@playwright/test";

// Not a test: `GIF_DIR=... npx playwright test demo-gif --project=desktop` records the README demo.
// The dashboard part runs on the fake API's test data; it ends on /demo, a real recorded job whose
// fix PR opened. Frames come straight from Chrome (2x pixel density, near-lossless JPEG) with their
// timestamps, not from Playwright's compressed video; `node e2e/demo-gif.build.mjs <GIF_DIR>` turns
// them into demo.mp4 and demo.gif. A "camera" zooms into the key moments by scaling the page itself,
// so text stays sharp while zoomed.
const dir = process.env.GIF_DIR;
test.skip(!dir, "set GIF_DIR to record the demo");

test.use({ viewport: { width: 1280, height: 720 }, deviceScaleFactor: 2 });

// Recorded frames have no mouse pointer: draw one that follows the mouse. It hangs off <html>, so
// the camera, which scales the page's wrapper inside <body>, never moves it.
const CURSOR = `
  window.addEventListener("DOMContentLoaded", () => {
    const c = document.createElement("div");
    c.style.cssText = "position:fixed;z-index:99999;width:18px;height:18px;border-radius:50%;" +
      "background:rgba(37,99,235,.55);border:2px solid #fff;box-shadow:0 0 0 1px rgba(0,0,0,.3);" +
      "pointer-events:none;transform:translate(-50%,-50%);left:-40px;top:-40px;transition:transform .1s";
    document.documentElement.appendChild(c);
    const style = document.createElement("style");
    // The Next.js dev badge is not part of the product; the camera eases in and out.
    style.textContent = "nextjs-portal{display:none!important}" +
      // <body> clips the zoomed wrapper, so the window never gets wider and focus cannot scroll it.
      "html{overflow-x:hidden}body{overflow-x:clip}[data-camera]{transform-origin:0 0;transition:transform .9s cubic-bezier(.65,0,.35,1)}";
    document.head.appendChild(style);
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

type Shot = { most?: number; width?: number; height?: number };

/** Zoom the camera onto a target (at most `most` times), or back out with no target. `width` and
 * `height` focus on the target's top-left part when it is too big to zoom into whole. Always zoom
 * out before zooming into something else. */
async function camera(page: Page, target?: Locator, { most = 1.7, width, height }: Shot = {}) {
  const found = target ? await target.boundingBox() : null;
  const box = found
    ? { ...found, width: Math.min(found.width, width ?? found.width), height: Math.min(found.height, height ?? found.height) }
    : null;
  const shot = await page.evaluate(
    ({ box, most }) => {
      // The camera moves the page's wrapper: the first tall element in <body>.
      const stage = [...document.body.children].find(
        (e): e is HTMLElement => e instanceof HTMLElement && e.offsetHeight > 200,
      );
      if (!stage) return null;
      stage.dataset.camera = "";
      if (!box) {
        stage.style.transform = "";
        return null;
      }
      const W = innerWidth;
      const H = innerHeight;
      // The sidebar is either wholly in frame or wholly out: a clipped edge of it looks broken.
      const nav = document.querySelector('nav[aria-label="Main"]');
      const side = nav && nav.getBoundingClientRect().height >= H * 0.9 ? nav.getBoundingClientRect().right : 0;
      let s = Math.min(most, (0.95 * W) / box.width, (0.85 * H) / box.height);
      if (side > 0 && (W / (W - side)) * box.width <= W) s = Math.max(s, W / (W - side) + 0.01);
      s = Math.max(1, s);
      const cx = box.x + scrollX + box.width / 2;
      const cy = box.y + scrollY + box.height / 2;
      // Put the target in the middle, but never show past the page's edges.
      let tx = W / 2 + scrollX - s * cx;
      let ty = H / 2 + scrollY - s * cy;
      // Leave a margin left of the target, unless that would bring the sidebar back.
      tx = Math.max(tx, scrollX + 32 - s * (box.x + scrollX));
      if (side > 0) tx = Math.min(tx, scrollX - s * (side + 4));
      tx = Math.min(scrollX, Math.max(scrollX + W - s * stage.offsetWidth, tx));
      ty = Math.min(scrollY, Math.max(scrollY + H - s * stage.offsetHeight, ty));
      stage.style.transform = `translate(${tx}px, ${ty}px) scale(${s})`;
      return { s: Math.round(s * 100) / 100, tx: Math.round(tx), side };
    },
    { box, most },
  );
  if (process.env.CAMERA_DEBUG && shot) console.log("camera", JSON.stringify(shot));
  await pause(page, 1000);
}

/** Record every frame Chrome paints, with its timestamp, until the returned stop() is called. */
async function recordFrames(page: Page, out: string) {
  mkdirSync(out, { recursive: true });
  const cdp = await page.context().newCDPSession(page);
  const frames: { file: string; t: number }[] = [];
  cdp.on("Page.screencastFrame", (f) => {
    const file = `f${String(frames.length).padStart(5, "0")}.jpg`;
    writeFileSync(`${out}/${file}`, Buffer.from(f.data, "base64"));
    frames.push({ file, t: f.metadata.timestamp ?? Date.now() / 1000 });
    void cdp.send("Page.screencastFrameAck", { sessionId: f.sessionId }).catch(() => undefined);
  });
  // One screencast covers every page the tab loads.
  await cdp.send("Page.startScreencast", { format: "jpeg", quality: 95, maxWidth: 2560, maxHeight: 1440 });
  return {
    stop: async () => {
      await cdp.send("Page.stopScreencast");
      writeFileSync(`${out}/frames.json`, JSON.stringify({ frames, end: Date.now() / 1000 }));
    },
  };
}

test("record the demo", async ({ page, request }) => {
  test.setTimeout(240_000);
  await request.post("http://localhost:8001/__reset");
  await page.addInitScript(CURSOR);
  await page.goto("/");
  await page.getByRole("link", { name: "Sign in with GitHub" }).first().waitFor();
  const rec = await recordFrames(page, `${dir}/frames`);

  // Landing: the pitch, then sign in.
  await pause(page, 2000);
  await click(page, page.getByRole("link", { name: "Sign in with GitHub" }).first());
  await page.waitForURL(/\/repos$/);
  await pause(page, 1500);

  // Repositories: switch a repo on, close up.
  const row = page.getByRole("row", { name: /tester\/app-b/ });
  await camera(page, row, { width: 560 });
  await click(page, page.getByRole("switch", { name: "Watch tester/app-b" }));
  await row.getByText("Watching", { exact: true }).waitFor();
  await pause(page, 1400);
  await camera(page);
  // The policy that applies, in plain words.
  await click(page, page.getByRole("button", { name: "Show the policy for tester/app-a" }));
  await page.getByText("no-push-main").first().waitFor();
  await pause(page, 800);
  await scroll(page, 400);
  await pause(page, 800);
  await camera(page, page.locator("section").filter({ hasText: "Effective policy for" }).last(), { height: 330 });
  await pause(page, 1700);
  await camera(page);

  // Jobs: one is waiting for approval.
  await page.goto("/jobs");
  await pause(page, 1000);
  await click(page, page.getByRole("link", { name: "Review" }));
  await page.getByRole("heading", { name: "Warden is waiting for your approval" }).waitFor();
  await pause(page, 1200);
  // The job at a glance: repository, PR, start, the policy it runs under.
  await camera(page, page.locator("dl").first());
  await pause(page, 1500);
  await camera(page);
  // Approve with a note, close up on the card.
  const card = page.getByRole("heading", { name: "Warden is waiting for your approval" }).locator("xpath=..");
  const note = page.getByLabel("Note (optional)");
  await camera(page, card, { width: 620, height: 330 });
  await click(page, note);
  await note.pressSequentially("looks right", { delay: 90 });
  await pause(page, 500);
  await click(page, page.getByRole("button", { name: "Approve" }));
  await page.getByRole("heading", { name: /Approved by tester/ }).waitFor();
  await pause(page, 1500);
  await camera(page);
  await scroll(page, 600);
  await pause(page, 1700);

  // The recorded run: a real job whose fix PR opened.
  await page.goto("/demo");
  await page.getByRole("heading", { name: /Approved by/ }).waitFor();
  await pause(page, 1700);
  await camera(page, page.locator("dl").first());
  // exact: the summary's "Fix PR opened" link matches "Fix PR" too
  await glide(page, page.getByRole("link", { name: "Fix PR", exact: true }));
  await pause(page, 1300);
  await camera(page);
  await scroll(page, 700);
  await pause(page, 1500);
  await scroll(page, 900);
  await pause(page, 2000);
  await rec.stop();
});
