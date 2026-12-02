import { describe, expect, it } from "vitest";

import { createResponseCache } from "../src/responses";

describe("response cache", () => {
  it("[L4] evicts the least recently used bodies when over the byte budget", () => {
    const cache = createResponseCache(10);
    cache.put("/a", { status: 200, body: "12345" });
    cache.put("/b", { status: 200, body: "123456" });
    expect(cache.get("/a")).toBeUndefined();
    expect(cache.get("/b")?.body).toBe("123456");
  });

  it("[L5] purge empties the cache", () => {
    const cache = createResponseCache();
    cache.put("/a", { status: 200, body: "ok" });
    cache.purge();
    expect(cache.get("/a")).toBeUndefined();
  });
});
