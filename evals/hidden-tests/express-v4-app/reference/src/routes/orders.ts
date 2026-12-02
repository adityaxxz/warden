import type { Express } from "express";

export function registerOrders(app: Express): void {
  // Only numeric IDs match; anything else falls through to a 404.
  app.get("/orders/:id", (req, res, next) => {
    if (!/^\d+$/.test(req.params.id)) {
      next();
      return;
    }
    res.json({ id: Number(req.params.id), status: "shipped" });
  });
}
