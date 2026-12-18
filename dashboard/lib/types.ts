// Shapes returned by the Warden API (api/warden/accounts/*, api/warden/auth/routes.py).

export type Me = {
  id: number;
  github_id: number;
  login: string;
  avatar_url: string;
  role: string;
  is_admin: boolean;
  beta_status: "waitlist" | "allowed" | "blocked" | string;
  installations: number;
};

export type Repo = {
  id: number;
  full_name: string;
  private: boolean;
  enabled: boolean;
  preset: "standard" | "strict";
  installation_id: number;
  suspended: boolean;
};

export type PolicyRule = {
  decision: "deny" | "ask" | "allow";
  id: string;
  tools: string[];
  branches: string[] | null;
  paths: string[] | null;
  bump: string[] | null;
  files_changed_over: number | null;
  reason: string | null;
};

// The rules come parsed by the same loader jobs use; `error` when the committed file is invalid.
type PolicyRules = { rules: PolicyRule[]; budget: Record<string, number>; error: string | null };

export type RepoPolicy =
  | ({ source: "file"; path: string; text: string } & PolicyRules)
  | ({ source: "preset"; preset: string; text: string } & PolicyRules);

export type JobSummary = {
  job_id: string;
  kind: string | null;
  status: string;
  repo: string | null;
  pr_number: number | null;
  title: string | null;
  packages: string | null;
  created_at: string | null;
  finished_at: string | null;
  // D-32: why a queued job waits, and when it checks again
  queue_reason?: string | null;
  queued_until?: string | null;
};

// GET /admin/accounts (Checkpoint 3.9): admins only.
export type AdminAccount = {
  id: number;
  github_id: number;
  login: string;
  avatar_url: string;
  role: string;
  beta_status: "allowed" | "waitlist" | "blocked" | string;
  joined_at: string;
  last_seen_at: string | null;
  active_sessions: number;
  installations: number;
  enabled_repos: number;
  jobs_today: number;
  jobs_total: number;
  signed_in_now: boolean;
  active_this_week: boolean;
};

export type AdminAccounts = { accounts: AdminAccount[]; signups_open: boolean; paused: boolean };

// GET /quota (D-32): this person's jobs today against the caps, and the shared state.
export type Quota = {
  high_demand: boolean;
  exempt: boolean;
  per_day: number;
  running_max: number;
  repos_max: number;
  resets_at: string;
  paused: boolean;
  user_pool: { jobs_today: number; jobs_max: number };
  jobs_today: number;
  running: number;
  queued: number;
};

export type Step = {
  step_id: number;
  name: string;
  started_at: string | null;
  completed_at: string | null;
  error: string | null;
};

export type AuditRow = {
  step: number;
  actor: string;
  action: string;
  decision: "allow" | "ask" | "deny" | null;
  rule_id: string | null;
  result: string | null;
  ts: string;
};

export type Approval = {
  call_key: string;
  job_id: string;
  tool: string;
  rule_id: string;
  reason: string;
  summary: string;
  request: Record<string, unknown>;
  status: "pending" | "approved" | "rejected" | "expired";
  decided_by: string | null;
  note: string | null;
  created_at: string | null;
  decided_at: string | null;
  expires_at: string | null;
  repo: string | null;
  pr_number: number | null;
  can_decide: boolean;
};

export type JobDetail = JobSummary & {
  updated_at: string | null;
  error: string | null;
  policy_hash: string | null;
  policy_source?: "standard" | "strict" | "file" | "none" | null;
  renovate_pr_url: string | null;
  bot?: string | null; // "Renovate" or "Dependabot": who opened the PR (D-54)
  delivered_pr_url: string | null;
  steps: Step[];
  audit: AuditRow[];
  approvals: Approval[];
  can_decide: boolean;
  totals: {
    files_changed: string[];
    last_test_result: string | null;
    llm_requests: number;
    tokens: number;
    steps: number;
    sandbox_seconds: number;
    sandbox_cost_usd: number;
    model: string | null;
  };
};

export type FileDiff = { path: string; status: "modified" | "added"; diff: string; truncated: boolean };
export type JobDiff = { files: FileDiff[]; full_diff_url: string | null };

// GET /admin/overview (4.3)
export type UsedLimit = { used: number; limit: number | null };
export type PoolUse = { requests?: { used: number; reserved: number; remaining: number } };
export type ProviderQuota = {
  day: { requests: UsedLimit; tokens: UsedLimit; resets_at: string; reset_timezone: string };
  minute: { requests: UsedLimit; tokens: UsedLimit };
  pools: Record<string, PoolUse>;
  blocked_until: string | null;
};
export type EvalBatch = {
  batch: string;
  episodes: number;
  done: number;
  error: number;
  running: number;
  queued: number;
  requests_per_episode: number | null;
  started_at: string | null;
  last_finished_at: string | null;
  requests_left: number;
  days_left: number;
};
export type AdminOverview = {
  quota: Record<string, ProviderQuota>;
  eval_pool_per_day: number;
  plain_arm?: boolean;
  sandbox: { sessions: number; seconds: number; cost_usd: number; credit_usd: number; credit_remaining_usd: number };
  evals: EvalBatch[];
  jobs: JobSummary[];
};
export type RetryEstimate = {
  batch: string;
  new_batch: string;
  episodes: number;
  estimated_requests: number;
  queued: number;
  confirm_needed: boolean;
};
