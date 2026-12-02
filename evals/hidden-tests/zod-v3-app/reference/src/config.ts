import { z } from "zod";

// Values arrive as strings from the environment and are converted after validation.
export const ConfigSchema = z.object({
  retries: z.string().regex(/^\d+$/).transform(Number).prefault("3"),
  timeoutMs: z.string().regex(/^\d+$/).transform(Number).prefault("5000"),
  logLevel: z.enum(["debug", "info", "warn"]).default("info"),
});

export type Config = z.infer<typeof ConfigSchema>;

export function loadConfig(env: Record<string, string | undefined>): Config {
  return ConfigSchema.parse({
    retries: env.RETRIES,
    timeoutMs: env.TIMEOUT_MS,
    logLevel: env.LOG_LEVEL,
  });
}
