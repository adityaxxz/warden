import { test } from "vitest";
import request from "supertest";
import { record, save } from "./record";
import { createApp, allRoutes } from "../src/app";
import { registerAdmin } from "../src/routes/admin";
import { registerArchive } from "../src/routes/archive";
import { registerExport } from "../src/routes/export";
import { registerFeedback } from "../src/routes/feedback";
import { registerFiles } from "../src/routes/files";
import { registerGreeting } from "../src/routes/greeting";
import { registerInvoices } from "../src/routes/invoices";
import { registerItems } from "../src/routes/items";
import { registerOrders } from "../src/routes/orders";
import { registerReports } from "../src/routes/reports";
import { registerSearch } from "../src/routes/search";
import { registerTickets } from "../src/routes/tickets";
import { registerUsers } from "../src/routes/users";

test("probe", async () => {
  const fullApp = createApp(allRoutes);
  const adminApp = createApp([registerAdmin]);
  const archiveApp = createApp([registerArchive]);
  const exportApp = createApp([registerExport]);
  const feedbackApp = createApp([registerFeedback]);
  const filesApp = createApp([registerFiles]);
  const greetingApp = createApp([registerGreeting]);
  const invoicesApp = createApp([registerInvoices]);
  const itemsApp = createApp([registerItems]);
  const ordersApp = createApp([registerOrders]);
  const reportsApp = createApp([registerReports]);
  const searchApp = createApp([registerSearch]);
  const ticketsApp = createApp([registerTickets]);
  const usersApp = createApp([registerUsers]);

  const helperResponse = (res: any) => ({
    status: res.status,
    body: res.body,
    text: res.text,
    location: res.headers.location,
  });

  // Admin routes
  await record("admin-cache-get", async () => {
    const res = await request(adminApp).get("/admin/cache");
    return helperResponse(res);
  });

  await record("admin-cache-del", async () => {
    const res = await request(adminApp).del("/admin/cache");
    return helperResponse(res);
  });

  await record("admin-cache-get-after-del", async () => {
    await request(adminApp).del("/admin/cache");
    const res = await request(adminApp).get("/admin/cache");
    return helperResponse(res);
  });

  // Archive routes
  await record("archive-get-empty", async () => {
    const res = await request(archiveApp).get("/archive");
    return helperResponse(res);
  });

  await record("archive-get-month", async () => {
    const res = await request(archiveApp).get("/archive/january");
    return helperResponse(res);
  });

  await record("archive-get-unusual", async () => {
    const res = await request(archiveApp).get("/archive/2026-05");
    return helperResponse(res);
  });

  // Export routes
  await record("export-get-default", async () => {
    const res = await request(exportApp).get("/export");
    return helperResponse(res);
  });

  await record("export-get-charset-utf8", async () => {
    const res = await request(exportApp).get("/export").set("Accept-Charset", "utf-8");
    return helperResponse(res);
  });

  await record("export-get-charset-iso", async () => {
    const res = await request(exportApp).get("/export").set("Accept-Charset", "iso-8859-1, utf-8");
    return helperResponse(res);
  });

  // Feedback routes
  await record("feedback-post-typical", async () => {
    const res = await request(feedbackApp).post("/feedback").send({ message: "Great app!" });
    return helperResponse(res);
  });

  await record("feedback-post-missing", async () => {
    const res = await request(feedbackApp).post("/feedback").send({});
    return helperResponse(res);
  });

  await record("feedback-post-extra", async () => {
    const res = await request(feedbackApp).post("/feedback").send({ message: "Nice", extra: 123 });
    return helperResponse(res);
  });

  await record("feedback-post-wrong-type", async () => {
    const res = await request(feedbackApp).post("/feedback").send({ message: [1, 2, 3] });
    return helperResponse(res);
  });

  // Files routes
  await record("files-get-wildcard", async () => {
    const res = await request(filesApp).get("/files/documents/resume.pdf");
    return helperResponse(res);
  });

  await record("files-get-wildcard-empty", async () => {
    const res = await request(filesApp).get("/files/");
    return helperResponse(res);
  });

  await record("files-get-wildcard-special", async () => {
    const res = await request(filesApp).get("/files/foo/bar/baz.txt?query=1");
    return helperResponse(res);
  });

  // Greeting routes
  await record("greeting-get-default", async () => {
    const res = await request(greetingApp).get("/greeting");
    return helperResponse(res);
  });

  await record("greeting-get-lang-fr", async () => {
    const res = await request(greetingApp).get("/greeting").set("Accept-Language", "fr");
    return helperResponse(res);
  });

  await record("greeting-get-lang-de", async () => {
    const res = await request(greetingApp).get("/greeting").set("Accept-Language", "de,en;q=0.9");
    return helperResponse(res);
  });

  // Invoices routes
  await record("invoices-get-valid", async () => {
    const res = await request(invoicesApp).get("/invoices/42");
    return helperResponse(res);
  });

  await record("invoices-get-non-numeric", async () => {
    const res = await request(invoicesApp).get("/invoices/abc");
    return helperResponse(res);
  });

  await record("invoices-get-boundary-zero", async () => {
    const res = await request(invoicesApp).get("/invoices/0");
    return helperResponse(res);
  });

  // Items routes
  await record("items-get-list", async () => {
    const res = await request(itemsApp).get("/items");
    return helperResponse(res);
  });

  await record("items-post-valid", async () => {
    const res = await request(itemsApp).post("/items").send({ name: "monitor" });
    return helperResponse(res);
  });

  await record("items-post-missing-fields", async () => {
    const res = await request(itemsApp).post("/items").send({});
    return helperResponse(res);
  });

  await record("items-post-wrong-type", async () => {
    const res = await request(itemsApp).post("/items").send({ name: 999 });
    return helperResponse(res);
  });

  await record("items-del-existing", async () => {
    const res = await request(itemsApp).del("/items/1");
    return helperResponse(res);
  });

  await record("items-del-non-existing", async () => {
    const res = await request(itemsApp).del("/items/999");
    return helperResponse(res);
  });

  // Orders routes
  await record("orders-get-numeric", async () => {
    const res = await request(ordersApp).get("/orders/123");
    return helperResponse(res);
  });

  await record("orders-get-non-numeric", async () => {
    const res = await request(ordersApp).get("/orders/abc");
    return helperResponse(res);
  });

  await record("orders-get-empty", async () => {
    const res = await request(ordersApp).get("/orders/");
    return helperResponse(res);
  });

  // Reports routes
  await record("reports-get-empty", async () => {
    const res = await request(reportsApp).get("/reports");
    return helperResponse(res);
  });

  await record("reports-get-year", async () => {
    const res = await request(reportsApp).get("/reports/2024");
    return helperResponse(res);
  });

  await record("reports-get-unusual", async () => {
    const res = await request(reportsApp).get("/reports/ancient");
    return helperResponse(res);
  });

  // Search routes
  await record("search-get-empty-query", async () => {
    const res = await request(searchApp).get("/search");
    return helperResponse(res);
  });

  await record("search-get-with-query", async () => {
    const res = await request(searchApp).get("/search?q=shirt");
    return helperResponse(res);
  });

  await record("search-get-no-match", async () => {
    const res = await request(searchApp).get("/search?q=spaceship");
    return helperResponse(res);
  });

  await record("search-get-special-chars", async () => {
    const res = await request(searchApp).get("/search?q=red%20");
    return helperResponse(res);
  });

  // Tickets routes
  await record("tickets-get-all", async () => {
    const res = await request(ticketsApp).get("/tickets");
    return helperResponse(res);
  });

  await record("tickets-get-filtered-open", async () => {
    const res = await request(ticketsApp).get("/tickets?filter[status]=open");
    return helperResponse(res);
  });

  await record("tickets-get-filtered-closed", async () => {
    const res = await request(ticketsApp).get("/tickets?filter[status]=closed");
    return helperResponse(res);
  });

  await record("tickets-get-filtered-unknown", async () => {
    const res = await request(ticketsApp).get("/tickets?filter[status]=unknown");
    return helperResponse(res);
  });

  // Users routes
  await record("users-get-valid-ada", async () => {
    const res = await request(usersApp).get("/users/ada");
    return helperResponse(res);
  });

  await record("users-get-valid-alan", async () => {
    const res = await request(usersApp).get("/users/alan");
    return helperResponse(res);
  });

  await record("users-get-not-found", async () => {
    const res = await request(usersApp).get("/users/grace");
    return helperResponse(res);
  });

  await record("users-get-empty-param", async () => {
    const res = await request(usersApp).get("/users/");
    return helperResponse(res);
  });

  // Combined full app routes
  await record("full-app-items", async () => {
    const res = await request(fullApp).get("/items");
    return helperResponse(res);
  });

  await record("full-app-search", async () => {
    const res = await request(fullApp).get("/search?q=hat");
    return helperResponse(res);
  });

  await record("full-app-not-found", async () => {
    const res = await request(fullApp).get("/does-not-exist");
    return helperResponse(res);
  });

  save();
}, 60000);
