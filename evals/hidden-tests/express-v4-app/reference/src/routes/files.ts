import type { Express } from "express";

export function registerFiles(app: Express): void {
  app.get("/files/*path", (req, res) => {
    res.json({ path: req.params.path.join("/") });
  });
}
