import { z } from "zod";

export const CouponSchema = z
  .string({ errorMap: () => ({ message: "Coupon codes are 8 capital letters" }) })
  .regex(/^[A-Z]{8}$/);

export function checkCoupon(input: unknown): { ok: boolean; message?: string } {
  const result = CouponSchema.safeParse(input);
  return result.success ? { ok: true } : { ok: false, message: result.error.issues[0]?.message };
}
