import type { Express } from "express";

export function registerInvoices(app: Express): void {
  app.get("/invoices/:num", (req, res, next) => {
    if (!/^\d+$/.test(req.params.num)) {
      next();
      return;
    }
    res.json({ num: Number(req.params.num), total: 120 });
  });
}
