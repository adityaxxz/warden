import type { Express } from "express";

const received: string[] = [];

export function registerFeedback(app: Express): void {
  app.post("/feedback", (req, res) => {
    received.push(String(req.body.message ?? ""));
    res.redirect(req.get("Referrer") || "/");
  });
}
