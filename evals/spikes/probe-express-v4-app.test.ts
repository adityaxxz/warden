import { test } from "vitest";
import request from "supertest";
import { createApp, allRoutes } from "../src/app";
import { record, save } from "./record";

const app = createApp(allRoutes);

async function resFields(res: request.Response) {
  return {
    status: res.status,
    body: res.body,
    text: res.text,
    location: res.header.location ?? null,
  };
}

test("probe", async () => {
  // Items routes
  await record("items-get-all", async () => {
    const res = await request(app).get("/items");
    return await resFields(res);
  });

  await record("items-post-typical", async () => {
    const res = await request(app).post("/items").send({ name: "monitor" });
    return await resFields(res);
  });

  await record("items-post-empty-body", async () => {
    const res = await request(app).post("/items").send({});
    return await resFields(res);
  });

  await record("items-post-extra-fields", async () => {
    const res = await request(app).post("/items").send({ name: "printer", price: 300, extra: true });
    return await resFields(res);
  });

  await record("items-delete-existing", async () => {
    const res = await request(app).delete("/items/1");
    return await resFields(res);
  });

  await record("items-delete-nonexistent", async () => {
    const res = await request(app).delete("/items/999");
    return await resFields(res);
  });

  await record("items-delete-invalid-type", async () => {
    const res = await request(app).delete("/items/abc");
    return await resFields(res);
  });

  // Search routes
  await record("search-no-query", async () => {
    const res = await request(app).get("/search");
    return await resFields(res);
  });

  await record("search-query-red", async () => {
    const res = await request(app).get("/search?q=red");
    return await resFields(res);
  });

  await record("search-query-empty", async () => {
    const res = await request(app).get("/search?q=");
    return await resFields(res);
  });

  await record("search-query-unusual", async () => {
    const res = await request(app).get("/search?q=%$#@!");
    return await resFields(res);
  });

  await record("search-query-extra", async () => {
    const res = await request(app).get("/search?q=shirt&limit=10");
    return await resFields(res);
  });

  // Greeting routes
  await record("greeting-default", async () => {
    const res = await request(app).get("/greeting");
    return await resFields(res);
  });

  await record("greeting-lang-fr", async () => {
    const res = await request(app).get("/greeting").set("Accept-Language", "fr");
    return await resFields(res);
  });

  await record("greeting-lang-de", async () => {
    const res = await request(app).get("/greeting").set("Accept-Language", "de");
    return await resFields(res);
  });

  await record("greeting-lang-unsupported", async () => {
    const res = await request(app).get("/greeting").set("Accept-Language", "jp");
    return await resFields(res);
  });

  // Reports routes
  await record("reports-no-year", async () => {
    const res = await request(app).get("/reports");
    return await resFields(res);
  });

  await record("reports-year-2023", async () => {
    const res = await request(app).get("/reports/2023");
    return await resFields(res);
  });

  await record("reports-year-empty-string", async () => {
    const res = await request(app).get("/reports/");
    return await resFields(res);
  });

  await record("reports-year-special", async () => {
    const res = await request(app).get("/reports/latest-v1");
    return await resFields(res);
  });

  // Orders routes
  await record("orders-numeric-id", async () => {
    const res = await request(app).get("/orders/42");
    return await resFields(res);
  });

  await record("orders-string-id", async () => {
    const res = await request(app).get("/orders/abc");
    return await resFields(res);
  });

  await record("orders-negative-id", async () => {
    const res = await request(app).get("/orders/-1");
    return await resFields(res);
  });

  await record("orders-zero-id", async () => {
    const res = await request(app).get("/orders/0");
    return await resFields(res);
  });

  // Files routes
  await record("files-wildcard-simple", async () => {
    const res = await request(app).get("/files/documents/resume.pdf");
    return await resFields(res);
  });

  await record("files-wildcard-empty", async () => {
    const res = await request(app).get("/files/");
    return await resFields(res);
  });

  await record("files-wildcard-special", async () => {
    const res = await request(app).get("/files/a/b/c/d.txt?download=true");
    return await resFields(res);
  });

  // Admin routes
  await record("admin-get-cache", async () => {
    const res = await request(app).get("/admin/cache");
    return await resFields(res);
  });

  await record("admin-del-cache", async () => {
    const res = await request(app).del("/admin/cache");
    return await resFields(res);
  });

  await record("admin-get-cache-after-clear", async () => {
    const res = await request(app).get("/admin/cache");
    return await resFields(res);
  });

  // Users routes
  await record("users-get-ada", async () => {
    const res = await request(app).get("/users/ada");
    return await resFields(res);
  });

  await record("users-get-alan", async () => {
    const res = await request(app).get("/users/alan");
    return await resFields(res);
  });

  await record("users-get-nonexistent", async () => {
    const res = await request(app).get("/users/unknown");
    return await resFields(res);
  });

  await record("users-get-empty", async () => {
    const res = await request(app).get("/users/");
    return await resFields(res);
  });

  // Export routes
  await record("export-default", async () => {
    const res = await request(app).get("/export");
    return await resFields(res);
  });

  await record("export-charset-iso", async () => {
    const res = await request(app).get("/export").set("Accept-Charset", "iso-8859-1");
    return await resFields(res);
  });

  await record("export-charset-unsupported", async () => {
    const res = await request(app).get("/export").set("Accept-Charset", "utf-16");
    return await resFields(res);
  });

  // Archive routes
  await record("archive-no-month", async () => {
    const res = await request(app).get("/archive");
    return await resFields(res);
  });

  await record("archive-month-january", async () => {
    const res = await request(app).get("/archive/january");
    return await resFields(res);
  });

  await record("archive-month-empty", async () => {
    const res = await request(app).get("/archive/");
    return await resFields(res);
  });

  // Invoices routes
  await record("invoices-valid-num", async () => {
    const res = await request(app).get("/invoices/1005");
    return await resFields(res);
  });

  await record("invoices-invalid-num-string", async () => {
    const res = await request(app).get("/invoices/inv-1");
    return await resFields(res);
  });

  await record("invoices-zero-num", async () => {
    const res = await request(app).get("/invoices/0");
    return await resFields(res);
  });

  // Feedback routes
  await record("feedback-post-message", async () => {
    const res = await request(app).post("/feedback").send({ message: "Great app!" });
    return await resFields(res);
  });

  await record("feedback-post-empty", async () => {
    const res = await request(app).post("/feedback").send({});
    return await resFields(res);
  });

  await record("feedback-post-wrong-type", async () => {
    const res = await request(app).post("/feedback").send({ message: 12345 });
    return await resFields(res);
  });

  // Tickets routes
  await record("tickets-get-all", async () => {
    const res = await request(app).get("/tickets");
    return await resFields(res);
  });

  await record("tickets-get-filter-open", async () => {
    const res = await request(app).get("/tickets?filter[status]=open");
    return await resFields(res);
  });

  await record("tickets-get-filter-closed", async () => {
    const res = await request(app).get("/tickets?filter[status]=closed");
    return await resFields(res);
  });

  await record("tickets-get-filter-unknown", async () => {
    const res = await request(app).get("/tickets?filter[status]=pending");
    return await resFields(res);
  });

  await record("tickets-get-malformed-query", async () => {
    const res = await request(app).get("/tickets?filter=open");
    return await resFields(res);
  });

  save();
}, 60000);
