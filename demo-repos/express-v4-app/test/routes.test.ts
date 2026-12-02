import request from "supertest";
import { describe, expect, it } from "vitest";

import { createApp } from "../src/app";
import { registerFiles } from "../src/routes/files";
import { registerGreeting } from "../src/routes/greeting";
import { registerItems } from "../src/routes/items";
import { registerOrders } from "../src/routes/orders";
import { registerReports } from "../src/routes/reports";
import { registerSearch } from "../src/routes/search";

describe("items", () => {
  it("[E1] lists, creates and deletes items", async () => {
    const app = createApp([registerItems]);
    const created = await request(app).post("/items").send({ name: "monitor" });
    expect(created.status).toBe(201);
    expect((await request(app).delete(`/items/${created.body.id}`)).status).toBe(204);
    expect((await request(app).delete("/items/999")).status).toBe(404);
    const list = await request(app).get("/items");
    expect(list.body.map((i: { name: string }) => i.name)).toEqual(["keyboard", "mouse"]);
  });
});

describe("search", () => {
  it("[E2] filters the catalog by the q query parameter", async () => {
    const res = await request(createApp([registerSearch])).get("/search?q=red");
    expect(res.status).toBe(200);
    expect(res.body).toEqual({ q: "red", results: ["red shirt", "red hat"] });
  });
});

describe("greeting", () => {
  it("[E3] answers in the best accepted language", async () => {
    const app = createApp([registerGreeting]);
    const fr = await request(app).get("/greeting").set("Accept-Language", "fr");
    expect(fr.body).toEqual({ lang: "fr", text: "Bonjour" });
    const other = await request(app).get("/greeting").set("Accept-Language", "ja");
    expect(other.body).toEqual({ lang: "en", text: "Hello" });
  });
});

describe("reports", () => {
  it("[E4] year is optional", async () => {
    const app = createApp([registerReports]);
    expect((await request(app).get("/reports")).body).toEqual({ year: "all" });
    expect((await request(app).get("/reports/2024")).body).toEqual({ year: "2024" });
  });
});

describe("orders", () => {
  it("[E5] numeric order IDs only", async () => {
    const app = createApp([registerOrders]);
    expect((await request(app).get("/orders/42")).body).toEqual({ id: 42, status: "shipped" });
    expect((await request(app).get("/orders/latest")).status).toBe(404);
  });
});

describe("files", () => {
  it("[E6] wildcard captures the nested path", async () => {
    const res = await request(createApp([registerFiles])).get("/files/docs/2024/plan.txt");
    expect(res.body).toEqual({ path: "docs/2024/plan.txt" });
  });
});
