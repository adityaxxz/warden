import { z } from "zod";

export const OrderSchema = z.object({
  id: z.string().uuid(),
  customer: z.string(),
  total: z.number().nonnegative(),
});

export type Order = z.infer<typeof OrderSchema>;

// Seed data for local development and demos.
const SEED = [
  { id: "11111111-1111-1111-1111-111111111111", customer: "ada", total: 42 },
  { id: "22222222-2222-2222-2222-222222222222", customer: "alan", total: 7.5 },
];

export function loadSeedOrders(): Order[] {
  return z.array(OrderSchema).parse(SEED);
}
