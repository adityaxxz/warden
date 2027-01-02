// A tiny stand-in for Warden's API, for the Playwright tests. It speaks the same routes, sets the
// same cookie, and enforces the same CORS and Origin rules, so the dashboard talks to it exactly as
// it talks to production.
import http from "node:http";

const PORT = Number(process.env.FAKE_API_PORT ?? 8001);
const DASHBOARD = process.env.DASHBOARD_ORIGIN ?? "http://localhost:3100";
const COOKIE = "warden_session";

const initialMe = () => ({
  id: 1, github_id: 7, login: "tester", avatar_url: "", role: "user", is_admin: false,
  beta_status: "allowed", installations: 1,
});
let me = initialMe();
const initialAccounts = () => [
  { id: 1, github_id: 7, login: "tester", avatar_url: "", role: "admin", beta_status: "allowed",
    joined_at: "2026-12-01T10:00:00+00:00", last_seen_at: "2026-12-09T10:00:00+00:00", active_sessions: 1,
    installations: 1, enabled_repos: 1, jobs_today: 1, jobs_total: 4, signed_in_now: true, active_this_week: true },
  { id: 2, github_id: 8, login: "newcomer", avatar_url: "", role: "user", beta_status: "waitlist",
    joined_at: "2026-12-09T09:00:00+00:00", last_seen_at: "2026-12-09T09:05:00+00:00", active_sessions: 2,
    installations: 1, enabled_repos: 0, jobs_today: 0, jobs_total: 0, signed_in_now: false, active_this_week: true },
];
let accounts = initialAccounts();
let paused = false;
let tokens = [];
const POLICY_RULES = [
  { decision: "deny", id: "no-push-main", tools: ["git_push"], branches: ["main", "master"], paths: null, bump: null,
    files_changed_over: null, reason: "Never push to the default branch; push to a warden/ branch and open a pull request." },
  { decision: "ask", id: "approve-major-pr", tools: ["open_pr"], branches: null, paths: null, bump: ["major"],
    files_changed_over: null, reason: "A person reviews every major-version upgrade before its pull request opens." },
  { decision: "allow", id: "warden-branches", tools: ["git_push", "open_pr"], branches: ["warden/*"], paths: null,
    bump: null, files_changed_over: null, reason: null },
];
const initialRepos = () => [
  { id: 11, full_name: "tester/app-a", private: false, enabled: true, preset: "standard", installation_id: 5, suspended: false },
  { id: 12, full_name: "tester/app-b", private: false, enabled: false, preset: "standard", installation_id: 5, suspended: false },
  { id: 13, full_name: "tester/secret", private: true, enabled: false, preset: "standard", installation_id: 5, suspended: false },
  // A committed .warden/policy.yaml replaces the preset: the table shows the file for this one.
  { id: 14, full_name: "tester/app-file", private: false, enabled: false, preset: "standard", installation_id: 5, suspended: false },
];
const initialApproval = () => ({
  call_key: "job-1:8:0", job_id: "job-1", tool: "open_pr", rule_id: "approve-major-pr",
  reason: "A person reviews every major-version upgrade.",
  summary: "open_pr warden/zod-v4: 1 file changed (src/errors.ts)",
  request: { branch: "warden/zod-v4" }, status: "pending", decided_by: null, note: null,
  created_at: "2026-12-09T10:00:00Z", decided_at: null, expires_at: "2026-12-10T10:00:00Z",
  repo: "tester/app-a", pr_number: 7, can_decide: true,
});
const initialQuota = () => ({
  high_demand: false, exempt: false, per_day: 1, running_max: 1, repos_max: 3,
  resets_at: "2026-12-10T08:00:00+00:00", paused: false,
  user_pool: { jobs_today: 1, jobs_max: 2 }, jobs_today: 1, running: 1, queued: 0,
});
let quota = initialQuota();
let repos = initialRepos();
let approval = initialApproval();
const summary = {
  job_id: "job-1", kind: "upgrade", status: "waiting_approval", repo: "tester/app-a", pr_number: 7,
  title: "Update zod to v4", packages: "zod 3.25.76 -> 4.6.7", created_at: "2026-12-09T09:40:00Z",
  finished_at: null,
};
const detail = () => ({
  ...summary,
  updated_at: null, error: null, policy_hash: "3f9a0c1d2e", policy_source: "standard", renovate_pr_url: "https://github.com/tester/app-a/pull/7", bot: "Renovate",
  delivered_pr_url: null, steps: [], can_decide: approval.status === "pending",
  audit: [
    { step: 0, actor: "system", action: "codemod", decision: null, rule_id: null, result: "exit 0; changed 2 files under src/: src/errors.ts, src/parse.ts", ts: "2026-12-09T09:41:00Z" },
    { step: 1, actor: "agent", action: "run_tests", decision: "allow", rule_id: "builtin:default-allow", result: "ok: FAILED (exit code 1)\nTypeScript errors: 3 in 2 files (tests did not run):\nsrc/errors.ts\n  line 4: TS2339 Property 'errors' does not exist on type 'ZodError'.", ts: "2026-12-09T09:42:00Z" },
    { step: 2, actor: "agent", action: "read_file", decision: "allow", rule_id: "builtin:default-allow", result: "ok: import { z } from \"zod\";\n\nexport function summarize(err: z.ZodError) {", ts: "2026-12-09T09:43:00Z" },
    { step: 2, actor: "agent", action: "read_file", decision: "allow", rule_id: "builtin:default-allow", result: "ok: import { z } from \"zod\";\n\nexport const User = z.object({", ts: "2026-12-09T09:43:10Z" },
    { step: 3, actor: "agent", action: "replace_in_file", decision: "allow", rule_id: "builtin:default-allow", result: "ok: replaced 1 occurrence in src/errors.ts (412 -> 410 characters)", ts: "2026-12-09T09:45:00Z" },
    { step: 3, actor: "agent", action: "replace_in_file", decision: "allow", rule_id: "builtin:default-allow", result: "ok: replaced 1 occurrence in src/parse.ts (233 -> 241 characters)", ts: "2026-12-09T09:45:20Z" },
    { step: 4, actor: "agent", action: "run_tests", decision: "allow", rule_id: "builtin:default-allow", result: "ok: PASSED\n> tsc --noEmit && vitest run\n 12 passed", ts: "2026-12-09T09:48:00Z" },
    { step: 5, actor: "agent", action: "git_push", decision: "deny", rule_id: "no-push-main", result: "denied: Never push to the default branch; push to a warden/ branch and open a pull request.", ts: "2026-12-09T09:50:00Z" },
    { step: 6, actor: "agent", action: "git_push", decision: "allow", rule_id: "warden-branches", result: "ok: pushed warden/zod-v4 at 3f9a0c1", ts: "2026-12-09T09:51:00Z" },
    { step: 7, actor: "agent", action: "wait_for_ci", decision: "allow", rule_id: "builtin:default-allow", result: "ok: CI success on warden/zod-v4", ts: "2026-12-09T09:55:00Z" },
    { step: 7, actor: "system", action: "ci_result", decision: null, rule_id: null, result: "CI success on warden/zod-v4 (3f9a0c1)", ts: "2026-12-09T09:55:00Z" },
    { step: 8, actor: "agent", action: "open_pr", decision: "ask", rule_id: "approve-major-pr", result: "waiting for approval", ts: "2026-12-09T10:00:00Z" },
  ],
  approvals: [approval],
  totals: { files_changed: ["src/errors.ts"], last_test_result: "ok: PASSED", llm_requests: 9, tokens: 72000, steps: 9, sandbox_seconds: 240, sandbox_cost_usd: 0.012, model: "gemini-3.5-flash-lite" },
});

function send(res, status, body, extra = {}) {
  res.writeHead(status, {
    "Content-Type": "application/json",
    "Access-Control-Allow-Origin": DASHBOARD,
    "Access-Control-Allow-Credentials": "true",
    ...extra,
  });
  res.end(body === undefined ? "" : JSON.stringify(body));
}

function signedIn(req) {
  return (req.headers.cookie ?? "").split(/;\s*/).includes(`${COOKIE}=test-session`);
}

async function readBody(req) {
  let raw = "";
  for await (const chunk of req) raw += chunk;
  return raw ? JSON.parse(raw) : {};
}

http
  .createServer(async (req, res) => {
    const url = new URL(req.url ?? "/", `http://localhost:${PORT}`);
    const path = url.pathname;
    if (req.method === "OPTIONS") {
      return send(res, 204, undefined, {
        "Access-Control-Allow-Methods": "GET, POST, PATCH, DELETE",
        "Access-Control-Allow-Headers": "Content-Type",
      });
    }
    if (path === "/health") return send(res, 200, { status: "ok" });
    if (path === "/__reset") {
      repos = initialRepos();
      approval = initialApproval();
      quota = initialQuota();
      me = initialMe();
      accounts = initialAccounts();
      paused = false;
      tokens = [];
      return send(res, 200, { reset: true });
    }
    if (path === "/__as-admin") { // test hook: the signed-in tester becomes an admin
      me = { ...me, role: "admin", is_admin: true };
      return send(res, 200, me);
    }
    if (path === "/__high-demand") { // test hook: today's free quota is used up
      quota = { ...quota, high_demand: true, user_pool: { jobs_today: 2, jobs_max: 2 } };
      return send(res, 200, quota);
    }
    if (path === "/auth/github/login") {
      res.writeHead(302, {
        "Set-Cookie": `${COOKIE}=test-session; Path=/; HttpOnly; SameSite=Lax`,
        Location: `${DASHBOARD}/repos`,
      });
      return res.end();
    }
    if (!signedIn(req)) return send(res, 401, { detail: "not signed in" });
    if (req.method !== "GET" && req.headers.origin !== DASHBOARD) {
      return send(res, 403, { detail: "cross-origin request refused" });
    }
    if (path === "/me/tokens" && req.method === "POST") {
      const { name } = await readBody(req);
      const t = { id: tokens.length + 1, name, prefix: "wdn_fake1234", created_at: new Date().toISOString(), last_used_at: null };
      tokens = [t, ...tokens];
      return send(res, 200, { ...t, token: `wdn_fake1234-secret-${t.id}` });
    }
    if (path === "/me/tokens") return send(res, 200, { tokens });
    if (path.startsWith("/me/tokens/") && req.method === "DELETE") {
      const id = Number(path.split("/").pop());
      tokens = tokens.filter((t) => t.id !== id);
      return send(res, 200, { revoked: id });
    }
    const ends = (path === "/me" && req.method === "DELETE")
      || (["/auth/logout", "/auth/logout-everywhere"].includes(path) && req.method === "POST");
    if (ends) { // like the real API: the session cookie goes too
      res.setHeader("Set-Cookie", `${COOKIE}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0`);
      return send(res, 204, undefined);
    }
    if (path === "/me") return send(res, 200, me);
    if (path === "/quota") return send(res, 200, quota);
    if (path.startsWith("/admin/")) {
      if (!me.is_admin) return send(res, 404, { detail: "Not Found" });
      if (path === "/admin/accounts") return send(res, 200, { accounts, signups_open: false, paused });
      if (path === "/admin/overview") {
        const pool = (used, reserved) => ({ requests: { used, reserved, remaining: reserved - used } });
        return send(res, 200, {
          quota: {
            gemini: {
              day: { requests: { used: 612, limit: 1000 }, tokens: { used: 1_200_000, limit: null }, resets_at: "2026-12-11T08:00:00+00:00", reset_timezone: "America/Los_Angeles" },
              minute: { requests: { used: 3, limit: 14 }, tokens: { used: 9000, limit: null } },
              pools: { user_jobs: pool(0, 0), eval_dev: pool(612, 950) },
              blocked_until: null,
            },
          },
          eval_pool_per_day: 950,
          plain_arm: true,
          sandbox: { sessions: 412, seconds: 61200, cost_usd: 6.12, credit_usd: 100, credit_remaining_usd: 93.88 },
          evals: [
            { batch: "pilot1", episodes: 48, done: 20, error: 2, running: 1, queued: 25, requests_per_episode: 41.5, started_at: "2026-12-10T08:05:00+00:00", last_finished_at: "2026-12-10T19:00:00+00:00", requests_left: 1079, days_left: 1.1 },
          ],
          jobs: [{ ...summary, status: approval.status === "pending" ? "waiting_approval" : "running" }],
        });
      }
      const retry = path.match(/^\/admin\/evals\/batches\/([^/]+)\/retry$/);
      if (retry && req.method === "POST") {
        const body = await readBody(req);
        return send(res, 200, { batch: retry[1], new_batch: body.new_batch, episodes: 2, estimated_requests: 83, queued: body.confirm ? 2 : 0, confirm_needed: !body.confirm });
      }
      if (path === "/admin/kill-switch" && req.method === "POST") {
        paused = (await readBody(req)).paused;
        return send(res, 200, { paused });
      }
      const status = path.match(/^\/admin\/accounts\/(\d+)$/);
      if (status && req.method === "PATCH") {
        const body = await readBody(req);
        accounts = accounts.map((a) => (a.id === Number(status[1]) ? { ...a, beta_status: body.beta_status } : a));
        const a = accounts.find((x) => x.id === Number(status[1]));
        return send(res, 200, { id: a.id, login: a.login, beta_status: a.beta_status });
      }
      const out = path.match(/^\/admin\/accounts\/(\d+)\/sign-out$/);
      if (out && req.method === "POST") return send(res, 200, { id: Number(out[1]), ended: 2 });
      return send(res, 404, { detail: "Not Found" });
    }
    if (path === "/repos") return send(res, 200, { repos, beta_status: me.beta_status });
    let m = path.match(/^\/repos\/(\d+)$/);
    if (m && req.method === "PATCH") {
      const repo = repos.find((r) => r.id === Number(m[1]));
      if (!repo) return send(res, 404, { detail: "repo not found" });
      Object.assign(repo, await readBody(req));
      return send(res, 200, repo);
    }
    m = path.match(/^\/repos\/(\d+)\/policy$/);
    if (m && m[1] === "14") return send(res, 200, { source: "file", path: ".warden/policy.yaml", text: "version: 1\n", rules: POLICY_RULES, budget: {}, error: null });
    if (m) return send(res, 200, { source: "preset", preset: "standard", text: "# Warden preset: standard\nversion: 1\n", rules: POLICY_RULES, budget: {}, error: null });
    if (path === "/jobs") return send(res, 200, [{ ...summary, status: approval.status === "pending" ? "waiting_approval" : "running" }]);
    if (path === "/approvals") return send(res, 200, approval.status === "pending" ? [approval] : []);
    if (path === "/jobs/job-1") return send(res, 200, { ...detail(), status: approval.status === "pending" ? "waiting_approval" : "running" });
    if (path === "/jobs/job-1/diff") {
      return send(res, 200, { files: [{ path: "src/errors.ts", status: "modified", diff: "--- a/src/errors.ts\n+++ b/src/errors.ts\n-x = err.errors\n+x = err.issues", truncated: false }], full_diff_url: null });
    }
    m = path.match(/^\/jobs\/job-1\/(approve|reject)$/);
    if (m && req.method === "POST") {
      const body = await readBody(req);
      Object.assign(approval, {
        status: m[1] === "approve" ? "approved" : "rejected",
        decided_by: me.login, note: body.note ?? null, decided_at: new Date().toISOString(),
      });
      return send(res, 200, approval);
    }
    return send(res, 404, { detail: "job not found" });
  })
  .listen(PORT, () => console.log(`fake Warden API on ${PORT}`));
