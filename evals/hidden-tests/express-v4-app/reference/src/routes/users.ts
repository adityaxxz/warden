import type { Express } from "express";

const users: Record<string, { name: string }> = {
  ada: { name: "Ada Lovelace" },
  alan: { name: "Alan Turing" },
};

export function registerUsers(app: Express): void {
  app.get("/users/:handle", (req, res) => {
    const user = users[req.params.handle];
    if (!user) {
      res.sendStatus(404);
      return;
    }
    res.json(user);
  });
}
