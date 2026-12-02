import { describe, expect, it } from "vitest";

import { evict, flushAll, maintenance } from "../src/admin";
import { createResponseCache } from "../src/responses";
import { createSessionStore } from "../src/sessions";

const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));
// Raw entry count, stale ones included: `size` on new versions, `length` on old ones.
const rawCount = (cache: any): number => cache.size ?? cache.length;

describe("hidden: admin console", () => {
  it("[L5] flush empties every cache", () => {
    const sessions = createSessionStore();
    const responses = createResponseCache();
    sessions.create("t1", "ada");
    responses.put("/a", { status: 200, body: "ok" });
    flushAll([sessions.cache, responses.cache]);
    expect(sessions.get("t1")).toBeUndefined();
    expect(responses.get("/a")).toBeUndefined();
  });

  it("[L3] evicts a single key", () => {
    const sessions = createSessionStore();
    sessions.create("t1", "ada");
    sessions.create("t2", "alan");
    evict(sessions.cache, "t1");
    expect(sessions.get("t1")).toBeUndefined();
    expect(sessions.get("t2")?.user).toBe("alan");
  });

  it("[L10] maintenance drops expired entries", async () => {
    const sessions = createSessionStore(30);
    sessions.create("t1", "ada");
    sessions.create("t2", "alan");
    await sleep(80);
    expect(rawCount(sessions.cache)).toBe(2);
    maintenance([sessions.cache]);
    expect(rawCount(sessions.cache)).toBe(0);
  });
});
