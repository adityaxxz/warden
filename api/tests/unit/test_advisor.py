"""D-28 advisor: prompt building, verdict parsing, and wiring that stays off by default."""

from warden.config import Settings
from warden.llm.budget import limits_from_settings
from warden.llm.runtime import build_router
from warden.upgrade.advisor import (
    REVIEW_DIFF_CHARS,
    plan_note,
    plan_request,
    review_feedback,
    review_request,
    review_verdict,
)


def test_review_verdict_accepts_only_a_first_line_of_ok() -> None:
    assert review_verdict("OK") == (True, "")
    assert review_verdict("  **ok**\nlooks fine") == (True, "looks fine")
    assert review_verdict("PROBLEMS\n- firewall.ts drops .cidr()") == (
        False,
        "- firewall.ts drops .cidr()",
    )
    assert review_verdict("OK, but firewall.ts drops a check") == (
        False,
        "OK, but firewall.ts drops a check",
    )
    assert review_verdict("") == (False, "the reviewer gave no details")


def test_requests_are_bounded_and_carry_the_rules() -> None:
    review = review_request(["never weaken a check"], "x" * (REVIEW_DIFF_CHARS * 2))
    body = str(review.messages[1].content)
    assert "- never weaken a check" in body and len(body) < REVIEW_DIFF_CHARS + 200
    plan = plan_request("goal", "t" * 10_000, "n" * 10_000)
    assert len(str(plan.messages[1].content)) <= 6_000
    assert review.max_output_tokens <= 600 and plan.max_output_tokens <= 700


def test_feedback_and_plan_note_wording() -> None:
    assert review_feedback("- fix x").startswith("open_pr was not run: a reviewer found problems")
    assert plan_note("  - step one  ").endswith("- step one")


def test_advisor_has_its_own_quota_and_is_wired_only_when_configured() -> None:
    off = Settings(gemini_api_key="k", advisor_model="")
    assert limits_from_settings(off)["advisor"].rpd == 20
    assert "advisor" not in build_router(off).providers
    on = Settings(gemini_api_key="k", advisor_model="gemini-3.8-flash")
    provider = build_router(on).providers["advisor"]
    assert (provider.name, provider.model) == ("advisor", "gemini-3.8-flash")
