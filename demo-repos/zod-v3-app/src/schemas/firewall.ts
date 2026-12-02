import { z } from "zod";

export const FirewallRuleSchema = z.object({
  source: z.string().cidr(),
  action: z.enum(["allow", "deny"]),
});

export function parseRules(input: unknown) {
  return z.array(FirewallRuleSchema).parse(input);
}
