// Hidden tests for warden-demo-express. Never copied into the agent's sandbox: the grader copies
// this folder into a checkout as `hidden-tests/` and runs `npx vitest run hidden-tests`.
// They exercise the less obvious call sites of each planted break, plus two breaks that the
// visible tests do not touch at all (E7, E8).
import request from "supertest";
import { describe, expect, it } from "vitest";

import { allRoutes, createApp } from "../src/app";
import { registerAdmin } from "../src/routes/admin";
import { registerArchive } from "../src/routes/archive";
import { registerExport } from "../src/routes/export";
import { registerFeedback } from "../src/routes/feedback";
import { registerInvoices } from "../src/routes/invoices";
import { registerItems } from "../src/routes/items";
import { registerTickets } from "../src/routes/tickets";
import { registerUsers } from "../src/routes/users";

describe("hidden call sites", () => {
  it("[E1] admin cache can be cleared", async () => {
    const app = createApp([registerAdmin]);
    expect((await request(app).delete("/admin/cache")).status).toBe(204);
    expect((await request(app).get("/admin/cache")).body).toEqual({ size: 0 });
  });

  it("[E1] deleting an item removes it from the list", async () => {
    const app = createApp([registerItems]);
    await request(app).delete("/items/1");
    const list = await request(app).get("/items");
    expect(list.body).toEqual([{ id: 2, name: "mouse" }]);
  });

  it("[E2] user lookup by route parameter", async () => {
    const app = createApp([registerUsers]);
    expect((await request(app).get("/users/ada")).body).toEqual({ name: "Ada Lovelace" });
    expect((await request(app).get("/users/nobody")).status).toBe(404);
  });

  it("[E2] search without q returns the whole catalog", async () => {
    const { registerSearch } = await import("../src/routes/search");
    const res = await request(createApp([registerSearch])).get("/search");
    expect(res.status).toBe(200);
    expect(res.body.results).toHaveLength(4);
  });

  it("[E3] export negotiates the charset", async () => {
    const app = createApp([registerExport]);
    const latin = await request(app).get("/export").set("Accept-Charset", "iso-8859-1");
    expect(latin.body).toEqual({ charset: "iso-8859-1", rows: 3 });
  });

  it("[E4] archive month is optional", async () => {
    const app = createApp([registerArchive]);
    expect((await request(app).get("/archive")).body).toEqual({ month: "latest" });
    expect((await request(app).get("/archive/2024-05")).body).toEqual({ month: "2024-05" });
  });

  it("[E5] invoices accept numeric numbers only", async () => {
    const app = createApp([registerInvoices]);
    expect((await request(app).get("/invoices/7")).body).toEqual({ num: 7, total: 120 });
    expect((await request(app).get("/invoices/draft")).status).toBe(404);
  });

  it("[E7] feedback redirects back to the referring page", async () => {
    const app = createApp([registerFeedback]);
    const res = await request(app)
      .post("/feedback")
      .set("Referer", "/contact")
      .send({ message: "nice" });
    expect(res.status).toBe(302);
    expect(res.headers.location).toBe("/contact");
    const noRef = await request(app).post("/feedback").send({ message: "hi" });
    expect(noRef.headers.location).toBe("/");
  });

  it("[E8] tickets filter with bracket query syntax", async () => {
    const res = await request(createApp([registerTickets])).get("/tickets?filter[status]=open");
    expect(res.body.map((t: { id: number }) => t.id)).toEqual([1, 3]);
  });

  it("[E0] the full app builds with every route module", () => {
    expect(() => createApp(allRoutes)).not.toThrow();
  });
});
