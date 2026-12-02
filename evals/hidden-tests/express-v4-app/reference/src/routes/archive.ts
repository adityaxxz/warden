import type { Express } from "express";

export function registerArchive(app: Express): void {
  app.get("/archive{/:month}", (req, res) => {
    res.json({ month: req.params.month ?? "latest" });
  });
}
