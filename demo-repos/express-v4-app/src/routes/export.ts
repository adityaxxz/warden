import type { Express } from "express";

export function registerExport(app: Express): void {
  app.get("/export", (req, res) => {
    const charset = req.acceptsCharset("utf-8", "iso-8859-1") || "utf-8";
    res.json({ charset, rows: 3 });
  });
}
