import { z } from "zod";

export const PriceFilterSchema = z
  .object({ min: z.number().min(0), max: z.number() })
  .refine((f) => f.min <= f.max, { message: "min must not exceed max" });

/** Query string to filter; a missing bound means unbounded. */
export function parsePriceFilter(query: { min?: string; max?: string }) {
  return PriceFilterSchema.parse({
    min: query.min ? Number(query.min) : 0,
    max: query.max ? Number(query.max) : Number.MAX_VALUE,
  });
}
