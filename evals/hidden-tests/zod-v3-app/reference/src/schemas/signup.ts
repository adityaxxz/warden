import { z } from "zod";

import { toFieldErrors } from "../errors";

export const SignupSchema = z.object({
  name: z.string({ error: (iss) => (iss.input === undefined ? "Name is required" : undefined) }).min(2, { error: "Name is too short" }),
  email: z.string().email(),
  plan: z.enum(["free", "pro"]),
});

export type Signup = z.infer<typeof SignupSchema>;

export function validateSignup(
  input: unknown,
): { ok: true; value: Signup } | { ok: false; errors: Record<string, string> } {
  const result = SignupSchema.safeParse(input);
  return result.success
    ? { ok: true, value: result.data }
    : { ok: false, errors: toFieldErrors(result.error) };
}
