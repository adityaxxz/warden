"""The pull request body Warden opens (3.4). The agent writes only the "What changed" summary; the
facts around it (files, test and CI evidence, job usage) come from Warden's own records, so a model
cannot overstate them."""

from dataclasses import dataclass

from warden.tools.base import JobStats
from warden.tools.checks import Baseline
from warden.upgrade.esm import RESOLVER_FILE, REVIEW_NOTE


@dataclass(frozen=True)
class PrFacts:
    repo: str
    renovate_pr: int
    packages: str
    job_id: str
    files: list[str]
    tests: str | None  # last run_tests audit result
    ci: str | None  # last CI result the job received
    stats: JobStats | None
    sandbox_seconds: float
    sandbox_usd: float
    behaviour: str | None = None  # D-42: what the behaviour probes still show
    warning: str = ""  # D-65: something to check before merging, shown first
    checks: Baseline | None = None  # D-66


def _behaviour(text: str | None) -> list[str]:
    if text is None:
        return []
    return [
        "## Behaviour compared with the old version",
        "Warden ran probes of the app's functions and routes on the old and new version. Check "
        "each difference below against the migration guide: some are intended by the new version.",
        "```",
        text.strip()[:2_500],
        "```",
        "",
    ]


def _start_warning(b: Baseline | None) -> list[str]:
    if b is None or not b.start_differs:
        return []
    return [f"**Check before merging: the project starts differently.** {b.start_differs}.", ""]


def _checks(b: Baseline | None) -> list[str]:
    """D-66: which of the project's own checks were compared, and which could not be."""
    if b is None:
        return []
    out: list[str] = []
    if b.unverified:
        out.append(f"- Warden could not repeat the checks before the last push: {b.unverified}")
    elif b.passed:
        out.append(f"- Passed on the old version and pass now: {', '.join(b.passed)}")
    if b.left_out:
        why = "; ".join(f"{name} ({reason})" for name, reason in b.left_out.items())
        out.append(f"- Not compared, because it did not pass on the old version here: {why}")
    if b.rebuilt:
        files = ", ".join(f"`{p}`" for p in b.rebuilt[:5])
        more = f" and {len(b.rebuilt) - 5} more" if len(b.rebuilt) > 5 else ""
        out.append(
            f"- **The build output is kept in git and is not updated here** ({files}{more}): run "
            "`npm run build` and commit it before a release"
        )
    return out


def render_pr_body(agent_summary: str, f: PrFacts) -> str:
    files = "\n".join(f"- `{p}`" for p in sorted(f.files)) or "- (none recorded)"
    usage = (
        f"{f.stats.steps} steps, {f.stats.llm_requests} LLM requests, {f.stats.tokens:,} tokens"
        + (f"; {f.stats.items}" if f.stats.items else "")
        if f.stats
        else "usage not recorded"
    )
    return "\n".join(
        [
            f"Fixes the breaking changes in #{f.renovate_pr} ({f.packages}). Merging this PR also "
            f"merges the dependency update from #{f.renovate_pr}.",
            "",
            *_start_warning(f.checks),
            *([f.warning, ""] if f.warning else []),
            "## What changed",
            agent_summary.strip() or "(no summary given)",
            "",
            f"## Files changed ({len(f.files)})",
            files,
            "",
            "## Evidence",
            f"- Visible tests in the sandbox: {_clean(f.tests) or 'not run'}",
            f"- CI on this branch: {_clean(f.ci) or 'no result received'}",
            *_checks(f.checks),
            "",
            *([REVIEW_NOTE, ""] if RESOLVER_FILE in f.files else []),
            *_behaviour(f.behaviour),
            "## Job",
            f"- Warden job `{f.job_id}`: every tool call, policy decision and approval is in its "
            "audit trail.",
            f"- {usage}",
            f"- Sandbox: {f.sandbox_seconds / 60:.1f} min, ${f.sandbox_usd:.4f} of E2B credit",
            "",
            "<sub>Opened by Warden's upgrade agent. The code was written by an AI model and "
            "checked by the tests above; review it before merging.</sub>",
        ]
    )


def _clean(audit_result: str | None) -> str:
    if not audit_result:
        return ""
    return audit_result.removeprefix("ok: ").replace("\n", " ").strip()[:200]
