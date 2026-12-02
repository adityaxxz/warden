import { z } from "zod";

export const ServerSchema = z.object({
  host: z.union([z.ipv4(), z.ipv6()]),
  port: z.number().int().min(1).max(65535),
});

export type Server = z.infer<typeof ServerSchema>;
