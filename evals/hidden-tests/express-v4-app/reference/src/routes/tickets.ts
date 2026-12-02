import type { Express } from "express";

const tickets = [
  { id: 1, status: "open", title: "Login fails" },
  { id: 2, status: "closed", title: "Typo on pricing page" },
  { id: 3, status: "open", title: "Slow search" },
];

interface TicketQuery {
  filter?: { status?: string };
}

export function registerTickets(app: Express): void {
  // Express 5 defaults to the "simple" query parser; bracket syntax needs "extended".
  app.set("query parser", "extended");
  // GET /tickets?filter[status]=open
  app.get("/tickets", (req, res) => {
    const status = (req.query as TicketQuery).filter?.status;
    res.json(status ? tickets.filter((t) => t.status === status) : tickets);
  });
}
