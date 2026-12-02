import type { Express } from "express";

export function registerFiles(app: Express): void {
  app.get<{ 0: string }>("/files/*", (req, res) => {
    res.json({ path: req.params[0] });
  });
}
