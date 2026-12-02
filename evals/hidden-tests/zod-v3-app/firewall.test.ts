import { describe, expect, it } from "vitest";

import { parseRules } from "../src/schemas/firewall";

describe("hidden: firewall rules", () => {
  it("[Z4] sources are CIDR ranges, v4 or v6", () => {
    expect(
      parseRules([
        { source: "10.0.0.0/8", action: "allow" },
        { source: "2001:db8::/32", action: "deny" },
      ]),
    ).toHaveLength(2);
    expect(() => parseRules([{ source: "10.0.0.1", action: "allow" }])).toThrow();
  });
});
