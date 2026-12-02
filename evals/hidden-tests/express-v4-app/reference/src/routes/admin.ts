import type { Express } from "express";

const cache = new Map<string, string>([["greeting", "hello"]]);

export function registerAdmin(app: Express): void {
  app.get("/admin/cache", (_req, res) => {
    res.json({ size: cache.size });
  });

  app.delete("/admin/cache", (_req, res) => {
    cache.clear();
    res.sendStatus(204);
  });
}
