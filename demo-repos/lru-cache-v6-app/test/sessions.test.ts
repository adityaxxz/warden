import { describe, expect, it } from "vitest";

import { createSessionStore } from "../src/sessions";

const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

describe("sessions", () => {
  it("[L1] creates and reads a session", () => {
    const store = createSessionStore();
    store.create("t1", "ada");
    expect(store.get("t1")?.user).toBe("ada");
  });

  it("[L2] sessions expire after the TTL", async () => {
    const store = createSessionStore(30);
    store.create("t1", "ada");
    await sleep(80);
    expect(store.get("t1")).toBeUndefined();
  });

  it("[L3] logout removes the session", () => {
    const store = createSessionStore();
    store.create("t1", "ada");
    store.logout("t1");
    expect(store.get("t1")).toBeUndefined();
  });
});
