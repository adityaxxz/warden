import { test } from "vitest";
import { record, save } from "./record";

import { ConfigSchema, loadConfig } from "../src/config";
import { errorCode, toFieldErrors } from "../src/errors";
import { summarizeImport } from "../src/import";
import { OrderSchema, loadSeedOrders } from "../src/orders";
import { PriceFilterSchema, parsePriceFilter } from "../src/pricing";
import { CouponSchema, checkCoupon } from "../src/schemas/coupon";
import { ProfileDraftSchema, parseDraft } from "../src/schemas/draft";
import { FirewallRuleSchema, parseRules } from "../src/schemas/firewall";
import { ServerSchema } from "../src/schemas/network";
import { AddressSchema, ProfileSchema } from "../src/schemas/profile";
import { SignupSchema, validateSignup } from "../src/schemas/signup";

test("probe", async () => {
  // ConfigSchema & loadConfig
  await record("config_schema_valid", () => ConfigSchema.safeParse({ retries: "5", timeoutMs: "1000", logLevel: "debug" }));
  await record("config_schema_defaults", () => ConfigSchema.parse({}));
  await record("config_schema_invalid_retries", () => ConfigSchema.safeParse({ retries: "abc" }));
  await record("config_schema_invalid_log_level", () => ConfigSchema.safeParse({ logLevel: "trace" }));
  await record("load_config_typical", () => loadConfig({ RETRIES: "2", TIMEOUT_MS: "3000", LOG_LEVEL: "warn" }));
  await record("load_config_empty", () => loadConfig({}));

  // Errors: errorCode & toFieldErrors
  const sampleZodError = SignupSchema.safeParse({ name: "a", email: "not-an-email", plan: "enterprise" }).error!;
  await record("error_code_issues", () => sampleZodError.errors.map(issue => errorCode(issue)));
  await record("to_field_errors_sample", () => toFieldErrors(sampleZodError));

  // Import: summarizeImport
  await record("summarize_import_mixed", () => summarizeImport([
    { name: "Alice", email: "alice@example.com", plan: "free" },
    { name: "B", email: "bad", plan: "unknown" }
  ]));
  await record("summarize_import_empty", () => summarizeImport([]));

  // Orders: OrderSchema & loadSeedOrders
  await record("order_schema_valid", () => OrderSchema.safeParse({ id: "123e4567-e89b-12d3-a456-426614174000", customer: "bob", total: 100 }));
  await record("order_schema_invalid_uuid", () => OrderSchema.safeParse({ id: "not-a-uuid", customer: "bob", total: 10 }));
  await record("order_schema_negative_total", () => OrderSchema.safeParse({ id: "123e4567-e89b-12d3-a456-426614174000", customer: "bob", total: -5 }));
  await record("load_seed_orders", () => loadSeedOrders());

  // Pricing: PriceFilterSchema & parsePriceFilter
  await record("price_filter_valid", () => PriceFilterSchema.safeParse({ min: 10, max: 20 }));
  await record("price_filter_min_gt_max", () => PriceFilterSchema.safeParse({ min: 30, max: 20 }));
  await record("parse_price_filter_both", () => parsePriceFilter({ min: "5", max: "50" }));
  await record("parse_price_filter_missing", () => parsePriceFilter({}));
  await record("parse_price_filter_only_min", () => parsePriceFilter({ min: "10" }));

  // Schemas/Coupon: CouponSchema & checkCoupon
  await record("coupon_schema_valid", () => CouponSchema.safeParse("SUMMERDIS"));
  await record("coupon_schema_lowercase", () => CouponSchema.safeParse("summerdis"));
  await record("check_coupon_ok", () => checkCoupon("SAVE2024X"));
  await record("check_coupon_bad", () => checkCoupon("short"));
  await record("check_coupon_number", () => checkCoupon(12345678));

  // Schemas/Draft: ProfileDraftSchema & parseDraft
  await record("profile_draft_empty", () => parseDraft({}));
  await record("profile_draft_partial", () => parseDraft({ displayName: "Charlie" }));
  await record("profile_draft_nested", () => parseDraft({ address: { city: "London" } }));
  await record("profile_draft_extra", () => parseDraft({ unknownField: true }));

  // Schemas/Firewall: FirewallRuleSchema & parseRules
  await record("firewall_rule_valid", () => FirewallRuleSchema.safeParse({ source: "192.168.1.0/24", action: "allow" }));
  await record("firewall_rule_invalid_cidr", () => FirewallRuleSchema.safeParse({ source: "not-cidr", action: "deny" }));
  await record("parse_rules_array", () => parseRules([
    { source: "10.0.0.0/8", action: "allow" },
    { source: "0.0.0.0/0", action: "deny" }
  ]));
  await record("parse_rules_invalid", () => {
    try {
      parseRules([{ source: "invalid", action: "allow" }]);
    } catch (e: any) {
      return { name: e.name, message: e.message };
    }
  });

  // Schemas/Network: ServerSchema
  await record("server_schema_valid_ipv4", () => ServerSchema.safeParse({ host: "127.0.0.1", port: 8080 }));
  await record("server_schema_valid_ipv6", () => ServerSchema.safeParse({ host: "2001:db8::1", port: 443 }));
  await record("server_schema_invalid_ip", () => ServerSchema.safeParse({ host: "abc.def.ghi.jkl", port: 80 }));
  await record("server_schema_invalid_port_high", () => ServerSchema.safeParse({ host: "127.0.0.1", port: 70000 }));
  await record("server_schema_invalid_port_zero", () => ServerSchema.safeParse({ host: "127.0.0.1", port: 0 }));

  // Schemas/Profile: AddressSchema & ProfileSchema
  await record("address_schema_valid", () => AddressSchema.safeParse({ city: "Berlin", zip: "10115" }));
  await record("address_schema_invalid_zip", () => AddressSchema.safeParse({ city: "Berlin", zip: "ABCDE" }));
  await record("profile_schema_valid", () => ProfileSchema.safeParse({
    displayName: "Dave",
    age: 30,
    address: { city: "Paris", zip: "75001" }
  }));
  await record("profile_schema_young_age", () => ProfileSchema.safeParse({
    displayName: "Eve",
    age: 10,
    address: { city: "Paris", zip: "75001" }
  }));
  await record("profile_schema_missing_type_age", () => ProfileSchema.safeParse({
    displayName: "Frank",
    age: "thirty",
    address: { city: "Paris", zip: "75001" }
  }));

  // Schemas/Signup: SignupSchema & validateSignup
  await record("signup_schema_valid", () => SignupSchema.safeParse({ name: "Grace", email: "grace@example.com", plan: "pro" }));
  await record("signup_schema_short_name", () => SignupSchema.safeParse({ name: "G", email: "grace@example.com", plan: "free" }));
  await record("validate_signup_success", () => validateSignup({ name: "Hank", email: "hank@example.com", plan: "free" }));
  await record("validate_signup_failure", () => validateSignup({ name: "H", email: "bad-email", plan: "unknown" }));
  await record("validate_signup_empty", () => validateSignup({}));

  save();
}, 60000);