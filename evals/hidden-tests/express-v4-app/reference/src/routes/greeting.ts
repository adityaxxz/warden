import type { Express } from "express";

const greetings: Record<string, string> = { en: "Hello", fr: "Bonjour", de: "Hallo" };

export function registerGreeting(app: Express): void {
  app.get("/greeting", (req, res) => {
    const lang = req.acceptsLanguages("en", "fr", "de") || "en";
    res.json({ lang, text: greetings[lang] });
  });
}
