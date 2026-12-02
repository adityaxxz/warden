import type { Express } from "express";

interface Item {
  id: number;
  name: string;
}

export function registerItems(app: Express): void {
  const items = new Map<number, Item>([
    [1, { id: 1, name: "keyboard" }],
    [2, { id: 2, name: "mouse" }],
  ]);
  let nextId = 3;

  app.get("/items", (_req, res) => {
    res.json([...items.values()]);
  });

  app.post("/items", (req, res) => {
    const item = { id: nextId++, name: String(req.body.name) };
    items.set(item.id, item);
    res.status(201).json(item);
  });

  app.delete("/items/:id", (req, res) => {
    const removed = items.delete(Number(req.params.id));
    res.sendStatus(removed ? 204 : 404);
  });
}
