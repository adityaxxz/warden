"""Settings loaded from the environment.

All provider limits (RPM, TPM, RPD, TPD) will live here and nowhere else.
"""

from functools import lru_cache
from typing import Literal

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # Repo-root .env first, then api/.env (later files win). Real env vars beat both.
    model_config = SettingsConfigDict(env_file=("../.env", ".env"), extra="ignore")

    warden_env: Literal["dev", "test", "prod"] = "dev"
    log_level: str = "INFO"
    database_url: str = "postgresql://warden:warden@localhost:5432/warden"

    # DBOS only recovers workflows whose application version matches the running code (D-16).
    # Pinned so deploys do not strand in-flight jobs. Bump ONLY for breaking workflow changes
    # (steps reordered, added or removed in an existing workflow); see docs/runbook.md.
    workflow_version: str = "1"
    # Bearer key for every route except /health (D-20). Required (32+ chars) when WARDEN_ENV=prod.
    warden_api_key: str | None = None
    # D-45: read-only key for the scheduled eval watcher (GitHub Actions): reads eval progress,
    # exports and production evidence, nothing else. Empty = off.
    warden_eval_read_key: str = ""
    # Commit SHA of the running build (set by the Docker image / deploy); shown on /health.
    git_sha: str = "dev"

    # Hello workflow: durable sleep between steps 2 and 3. Tests shorten it.
    hello_sleep_seconds: float = 120.0
    # Test-only: if set, each hello step appends "<job_id> <step>" to this file.
    hello_marker_file: str | None = None

    # --- LLM providers ---------------------------------------------------------------------
    # Google's SDK convention is GOOGLE_API_KEY; GEMINI_API_KEY is accepted too.
    gemini_api_key: str | None = Field(
        default=None, validation_alias=AliasChoices("GEMINI_API_KEY", "GOOGLE_API_KEY")
    )
    # Optional second key (another project): used when Google says the first key's daily quota is
    # spent. Set GEMINI_RPD to 500 per key so the ledger's cap matches.
    gemini_api_key_2: str | None = Field(
        default=None, validation_alias=AliasChoices("GEMINI_API_KEY_2", "GOOGLE_API_KEY_2")
    )
    groq_api_key: str | None = None
    openrouter_api_key: str | None = None
    gemini_model: str = "gemini-3.5-flash-lite"
    groq_model: str = "openai/gpt-oss-120b"
    # gpt-oss is a reasoning model; reasoning tokens count toward Groq's daily token budget.
    groq_reasoning_effort: Literal["low", "medium", "high"] = "low"
    llm_http_timeout_s: float = 60.0
    # Transient provider failures (timeouts, 5xx) are retried this many times per call, after
    # durable waits of base, 3x base, 9x base seconds.
    llm_transient_retries: int = 3
    llm_transient_retry_base_s: float = 10.0
    # A call waiting for quota re-checks at least this often, so raising a cap or switching keys
    # takes effect without cancelling anything (eval 2026-12-09: a wait slept until the reset).
    llm_budget_recheck_s: float = 900.0

    # Free-tier limits. Re-check the provider dashboards; these are the ONLY place limits live.
    # Advisor: a stronger Gemini model with its own small quota. Empty means off. When set, it
    # reviews the attempts of a stuck upgrade job (D-63). Free tier for e.g. gemini-3.8-flash:
    # 5 RPM, 250K TPM, 20 RPD.
    advisor_model: str = ""
    # D-28: also let it write a plan for every job and review the first open_pr (never measured).
    advisor_plan_review: bool = False
    # Its answers took 6 to 341 s on 2026-12-24, and it was often overloaded (HTTP 503).
    advisor_timeout_s: float = 400.0
    # How long one step-back review may wait for it in all, tries included, before the main model
    # does the review. Never the wait until tomorrow's quota that other calls accept.
    advisor_patience_s: float = 900.0
    advisor_rpm: int = 5
    advisor_tpm: int = 250_000
    advisor_rpd: int = 20
    # D-66: OpenRouter's free models, a second model for upgrade jobs. Only names ending in ":free"
    # are free (the same name without it is billed), so nothing else is accepted.
    openrouter_model: str = Field(default="z-ai/glm-5.3:free", pattern=r"^[\w.~-]+/[\w.-]+:free$")
    # GLM always reasons, and its reasoning counts against this limit, on top of the answer.
    openrouter_max_output_tokens: int = 16_000
    openrouter_reasoning_effort: Literal["low", "medium", "high"] = "high"
    openrouter_timeout_s: float = 400.0
    openrouter_rpm: int = 20
    # One counter for all free models; 1,000 once $10 of credit has ever been bought (2026-12-31).
    openrouter_rpd: int = 50
    gemini_rpm: int = 15
    gemini_tpm: int = 250_000
    gemini_rpd: int = 500
    # Groq cut its free plan on 2026-12-14 (30 requests a minute and 1,000 a day before).
    groq_rpm: int = 10
    groq_tpm: int = 8_000  # also the hard cap on a single request (input + max output)
    groq_rpd: int = 100
    groq_tpd: int = 200_000
    # Stay this many requests below each RPM limit.
    rpm_headroom: int = 1
    # Daily quota boundaries: Gemini resets at midnight Pacific; Groq counted per UTC day.
    gemini_reset_tz: str = "America/Los_Angeles"
    groq_reset_tz: str = "UTC"

    # Daily reservations per pool (D-14). Pools: demo, eval_dev (eval and dev share one pool).
    # Gemini: 100 demo + 350 eval/dev = 450 of 500 RPD; the remaining 50 are a safety margin.
    # D-32: "user_jobs" was "demo" before 3.8; the old env names still work. Once the evals are
    # done, most of the 500 can move here (env only, no deploy).
    gemini_daily_requests_user_jobs: int = Field(
        default=100,
        validation_alias=AliasChoices(
            "GEMINI_DAILY_REQUESTS_USER_JOBS", "GEMINI_DAILY_REQUESTS_DEMO"
        ),
    )
    gemini_daily_requests_eval_dev: int = 350
    # Groq: 50K tokens for demo fallback + 150K for evals = 200K TPD.
    groq_daily_tokens_user_jobs: int = Field(
        default=50_000,
        validation_alias=AliasChoices("GROQ_DAILY_TOKENS_USER_JOBS", "GROQ_DAILY_TOKENS_DEMO"),
    )
    groq_daily_tokens_eval_dev: int = 150_000

    # Context budgets per call (D-04) and Groq fallback cap (D-15).
    eval_max_context_tokens: int = 6_000
    job_max_context_tokens: int = 12_000

    # Agent loop (Checkpoint 2.1). A step is one LLM turn plus the tool calls it asked for.
    agent_max_steps: int = 40  # D-41
    # Total tokens (input + output, as reported by providers) one job may spend. 30 steps at the
    # 12K context budget would be about 360K. 250K fits the 30-step cap at the 6-8K a turn that
    # upgrade jobs use with their work order (150K ran out at about 20 turns, live runs 9 and 10);
    # Gemini's free tier limits requests per day, not tokens, so this costs no quota.
    # D-41: 40 steps at the 8-9K a turn that upgrade jobs use (brief, work order, behaviour) need
    # about 350K; run 22 stopped at 242K of 250K near step 30.
    agent_job_token_cap: int = 400_000
    # D-50: the step budget grows only while the job makes progress. Each run_tests that is better
    # than every earlier one in the job (fewer compile errors, then fewer failing tests, then
    # passing) adds this many steps, never beyond the ceiling; the token cap grows with it. A job
    # that stalls still stops at agent_max_steps. 0 switches the growth off.
    agent_step_grant: int = 10
    # 60, not 100 (developer, 2026-12-17): a grown job uses ~70 requests, a fixed 40-step job ~45.
    agent_step_ceiling: int = 60
    # D-59: put the job's best files back after this many run_tests results in a row that are worse
    # than the best one (0: never). Replayed over 63 past runs: 3 never undid a run that went on
    # to improve; 2 would have undone the only chokidar run that passed.
    agent_rollback_after: int = 3
    # D-59: how often finish(failed) is sent back while many steps are left (0: never). The second
    # time only if the agent edited something after the first.
    agent_give_up_holds: int = 2
    # D-62: after this many run_tests results in a row without a new best (0: never), one extra
    # request looks at the attempts and asks for an approach of a different kind. Replayed over 79
    # past runs: 3 would have acted in 26, of which 23 never improved again, with a median of 10
    # steps left; 4 leaves about 5 steps, too few to act on the answer.
    agent_step_back_after: int = 3
    agent_step_back_max: int = 3  # per job: each one is a request of the day's quota
    # D-65: steps a job has at least left after a person rejected its PR with a note, to make the
    # change they asked for (0: a rejection is final, as before). They may go past the ceiling: each
    # needs a person's answer first.
    agent_review_steps: int = 10
    # D-37 item phase (Warden walks the work order group by group before the loop). Off by
    # default (D-39): live runs 13, 14, 16, 17 scored below the plain loop with Flash-Lite.
    upgrade_item_phase: bool = False
    # D-40 behaviour snapshot: probe the app on the old and new version before the agent starts.
    upgrade_behaviour_snapshot: bool = True
    # D-46: the upgrade-quality eval's plain-agent arm. While on, NEW jobs on repos an admin
    # switched on run as the plain agent (no codemod, work order, probes, edit checks or delivery
    # rules); user repos never do. Switch only while no upgrade job runs; switch back afterwards.
    upgrade_plain_arm: bool = False
    # D-66: the model NEW upgrade jobs of an admin run on. Warden's model is Gemini; the other one
    # is only for comparing the two on the same upgrade. User jobs always run on Gemini.
    upgrade_provider: Literal["gemini", "openrouter"] = "gemini"
    # D-58 memory of an upgrade job. A 4,000-token history dropped the file the agent was editing
    # after about four reads. Requests stay well inside Gemini's per-minute token limit; the total
    # is 40 steps of brief (about 7K) plus a history that swings between 5K and 20K.
    upgrade_history_tokens: int = 20_000
    upgrade_max_context_tokens: int = 32_000
    upgrade_job_token_cap: int = 1_000_000
    agent_max_output_tokens: int = 1_024
    # Tool output is cut to this many characters before it goes back to the model.
    agent_tool_output_chars: int = 4_000

    # Context manager (Checkpoint 2.3). Compaction starts when the next request would exceed the
    # threshold; it stays well under job_max_context_tokens so the summary and tail fit after it.
    # The eval passes its own (about 4K, D-04).
    context_mode: Literal["none", "summarize", "pinned"] = "pinned"
    context_compaction_threshold: int = 8_000
    context_keep_raw_turns: int = 4
    context_summary_max_output_tokens: int = 512
    groq_fallback_max_tokens: int = 7_000
    # Gemini has no local tokenizer: estimates are padded by this fraction.
    gemini_estimate_margin: float = 0.15

    # --- Sandbox (D-07, Checkpoint 3.2) -------------------------------------------------------
    e2b_api_key: str | None = None
    sandbox_template: str = "base"
    # The base template's size; used only to price usage (E2B bills provisioned CPU and RAM).
    sandbox_vcpu: int = 2
    sandbox_ram_mib: int = 512
    # Every tool call pushes the sandbox's expiry this far out; an idle sandbox dies on its own.
    sandbox_idle_timeout_s: int = 900
    # E2B Hobby caps a session at one hour; past that the sandbox is recreated from durable state.
    sandbox_max_session_s: int = 3_600
    sandbox_clone_timeout_s: int = 180
    # Node major installed when the repo's package.json has no engines.node (base image has 20).
    sandbox_node_major: int = 22
    sandbox_install_timeout_s: int = 600
    sandbox_test_timeout_s: int = 300
    # E2B list prices (pricing page, 2026-12-03) and the one-time Hobby credit.
    e2b_usd_per_vcpu_second: float = 0.000014
    e2b_usd_per_gib_second: float = 0.0000045
    e2b_credit_usd: float = 100.0

    # --- GitHub App (D-21, D-22, D-23; Checkpoint 3.3) ---------------------------------------
    github_app_id: str | None = None
    # Base64 of the app's .pem (production, D-23); locally a path to the .pem works too.
    github_app_private_key_b64: str | None = None
    github_app_private_key_path: str | None = None
    github_webhook_secret: str | None = None
    github_api_url: str = "https://api.github.com"
    # Comma-separated owner/repo list. Webhooks for any other repo are ignored.
    repo_allowlist: str = ""
    # How long an upgrade job waits for CI on its own push before carrying on.
    ci_wait_timeout_s: int = 1_800
    # 3.4: if no GitHub Actions run exists for a push after this long, the repo runs no CI
    # for branch pushes; the agent is told at once instead of waiting out the timeout.
    ci_start_grace_s: int = 180
    # D-25 (amended in 3.6): how long a job waits for a person to approve an `ask` before it
    # counts as rejected.
    approval_timeout_s: int = 86_400
    # D-24: in production, redeliver webhooks GitHub failed to deliver (deploys, reboots).
    webhook_catchup_cron: str = "*/5 * * * *"
    # GitHub lets an app redeliver deliveries from the last 3 days.
    webhook_catchup_lookback_s: int = 71 * 3_600
    webhook_catchup_max_attempts: int = 4

    # --- Accounts and sign-in (D-11, D-35, Checkpoint 3.5) -------------------------------------
    # The GitHub App's own OAuth credentials: one screen installs the app and signs the user in.
    github_app_client_id: str | None = None
    github_app_client_secret: str | None = None
    github_oauth_url: str = "https://github.com"
    # The dashboard (D-35: https://warden.adra.pw in prod). CORS allows only this origin, and every
    # non-GET request with a session must carry it as Origin (CSRF guard).
    dashboard_origin: str = "http://localhost:3000"
    # Cookie domain shared by the dashboard and the API (D-35: warden.adra.pw); None = host-only.
    session_cookie_domain: str | None = None
    session_days: int = 7
    # Comma-separated GitHub user IDs that get the admin role (and beta access) at sign-in.
    admin_github_ids: str = ""
    # Requests per minute per client IP on /auth/*.
    auth_rate_limit_per_minute: int = 20

    # --- Capacity (D-32, Checkpoint 3.8) ---------------------------------------------------------
    # Open sign-ups; false puts new accounts on the waitlist again (no deploy needed).
    signups_open: bool = True
    # Per installation (the GitHub account the app is installed on), unless an admin is linked.
    user_jobs_per_day: int = 1
    user_jobs_running: int = 1
    user_repos_max: int = 3
    # Gemini requests one upgrade job uses (measured: ~45 at 40 steps, ~70 when D-50 grows it to
    # 60). The user pool admits gemini_daily_requests_user_jobs // this many jobs a day across all
    # users, and a job starts only when this many are left, so a job that grows can still finish.
    user_job_request_estimate: int = 60
    # How often a queued job checks again while another job runs or the switch is on.
    admission_recheck_s: int = 600
    # Sandbox seconds one job may use across all its sandboxes (the E2B credit is one-time).
    sandbox_job_max_s: int = 7_200

    @property
    def admin_ids(self) -> frozenset[int]:
        return frozenset(int(x) for x in self.admin_github_ids.split(",") if x.strip().isdigit())

    @property
    def allowed_repos(self) -> frozenset[str]:
        return frozenset(r.strip().lower() for r in self.repo_allowlist.split(",") if r.strip())

    # Cassettes: "record" saves every real response; "replay" serves only recorded ones.
    llm_cassette_mode: Literal["off", "record", "replay"] = "record"
    cassette_dir: str = "../evals/cassettes"

    @property
    def sqlalchemy_url(self) -> str:
        """DATABASE_URL rewritten for SQLAlchemy's psycopg 3 driver.

        Heroku and Neon hand out postgres:// or postgresql:// URLs; SQLAlchemy needs the driver.
        """
        url = self.database_url
        for prefix in ("postgres://", "postgresql://"):
            if url.startswith(prefix):
                return "postgresql+psycopg://" + url[len(prefix) :]
        return url

    @property
    def dbos_database_url(self) -> str:
        """DATABASE_URL in the plain postgresql:// form DBOS expects."""
        url = self.database_url
        if url.startswith("postgres://"):
            return "postgresql://" + url[len("postgres://") :]
        return url


@lru_cache
def get_settings() -> Settings:
    return Settings()
