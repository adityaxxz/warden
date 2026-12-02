import { z } from "zod";

export const FirewallRuleSchema = z.object({
  source: z.union([z.cidrv4(), z.cidrv6()]),
  action: z.enum(["allow", "deny"]),
});

export function parseRules(input: unknown) {
  return z.array(FirewallRuleSchema).parse(input);
}
