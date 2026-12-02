import { describe, expect, it } from "vitest";

import { checkCoupon } from "../src/schemas/coupon";

describe("hidden: coupons", () => {
  it("[Z3] every coupon error uses the custom message", () => {
    expect(checkCoupon("SPRINGXX")).toEqual({ ok: true });
    const message = "Coupon codes are 8 capital letters";
    expect(checkCoupon("spring")).toEqual({ ok: false, message });
    expect(checkCoupon(42)).toEqual({ ok: false, message });
  });
});
