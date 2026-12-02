import type { Express } from "express";

const catalog = ["red shirt", "blue shirt", "red hat", "green scarf"];

export function registerSearch(app: Express): void {
  app.get("/search", (req, res) => {
    const q = req.param("q") ?? "";
    res.json({ q, results: catalog.filter((entry) => entry.includes(q)) });
  });
}
