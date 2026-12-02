import { describe, expect, it } from "vitest";

import { loadSeedOrders } from "../src/orders";

describe("hidden: seed orders", () => {
  it("[Z9] seed data loads", () => {
    expect(loadSeedOrders().map((o) => o.customer)).toEqual(["ada", "alan"]);
  });
});
