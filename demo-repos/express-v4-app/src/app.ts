import express, { type Express } from "express";

import { registerAdmin } from "./routes/admin";
import { registerArchive } from "./routes/archive";
import { registerExport } from "./routes/export";
import { registerFeedback } from "./routes/feedback";
import { registerFiles } from "./routes/files";
import { registerGreeting } from "./routes/greeting";
import { registerInvoices } from "./routes/invoices";
import { registerItems } from "./routes/items";
import { registerOrders } from "./routes/orders";
import { registerReports } from "./routes/reports";
import { registerSearch } from "./routes/search";
import { registerTickets } from "./routes/tickets";
import { registerUsers } from "./routes/users";

export type RegisterRoutes = (app: Express) => void;

export const allRoutes: RegisterRoutes[] = [
  registerItems,
  registerSearch,
  registerGreeting,
  registerReports,
  registerOrders,
  registerFiles,
  registerAdmin,
  registerUsers,
  registerExport,
  registerArchive,
  registerInvoices,
  registerFeedback,
  registerTickets,
];

/** Build the app. Tests pass only the route modules they exercise. */
export function createApp(routes: RegisterRoutes[] = allRoutes): Express {
  const app = express();
  app.use(express.json());
  app.use(express.urlencoded({ extended: true }));
  for (const register of routes) {
    register(app);
  }
  return app;
}
