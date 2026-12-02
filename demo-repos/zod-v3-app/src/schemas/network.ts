import { z } from "zod";

export const ServerSchema = z.object({
  host: z.string().ip(),
  port: z.number().int().min(1).max(65535),
});

export type Server = z.infer<typeof ServerSchema>;
