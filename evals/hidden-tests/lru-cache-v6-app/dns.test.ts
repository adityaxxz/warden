import { describe, expect, it } from "vitest";

import { createDnsCache } from "../src/dns";

const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

describe("hidden: DNS cache", () => {
  it("[L1] remembers addresses", () => {
    const dns = createDnsCache();
    dns.remember("example.com", "93.184.216.34", 300);
    expect(dns.lookup("example.com")).toBe("93.184.216.34");
  });

  it("[L7] each record expires after its own TTL", async () => {
    const dns = createDnsCache();
    dns.remember("short.test", "10.0.0.1", 0.03);
    dns.remember("long.test", "10.0.0.2", 60);
    await sleep(80);
    expect(dns.lookup("short.test")).toBeUndefined();
    expect(dns.lookup("long.test")).toBe("10.0.0.2");
  });
});
