// Hidden tests for warden-demo-lru-cache (never copied into the agent's sandbox; see breaks.json).
// They use only the app's own functions, so they run unchanged before and after the upgrade.
import { describe, expect, it } from "vitest";

import { createSessionStore } from "../src/sessions";

describe("hidden: sessions", () => {
  it("[L6] counts active sessions", () => {
    const store = createSessionStore();
    store.create("t1", "ada");
    store.create("t2", "alan");
    expect(store.activeCount()).toBe(2);
  });

  it("[L11] lists a user's tokens", () => {
    const store = createSessionStore();
    store.create("t1", "ada");
    store.create("t2", "alan");
    store.create("t3", "ada");
    expect(store.tokensFor("ada").sort()).toEqual(["t1", "t3"]);
  });
});
