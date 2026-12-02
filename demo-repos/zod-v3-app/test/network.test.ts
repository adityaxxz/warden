import { describe, expect, it } from "vitest";

import { ServerSchema } from "../src/schemas/network";

describe("server addresses", () => {
  it("[Z4] accepts IPv4 and IPv6 hosts, rejects names", () => {
    expect(ServerSchema.safeParse({ host: "10.0.0.1", port: 8080 }).success).toBe(true);
    expect(ServerSchema.safeParse({ host: "::1", port: 443 }).success).toBe(true);
    expect(ServerSchema.safeParse({ host: "example.com", port: 80 }).success).toBe(false);
  });
});
