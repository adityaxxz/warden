import type { Express } from "express";

export function registerInvoices(app: Express): void {
  app.get("/invoices/:num(\\d+)", (req, res) => {
    res.json({ num: Number(req.params.num), total: 120 });
  });
}
