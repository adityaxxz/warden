"""Load and validate `.warden/policy.yaml`. Errors name the exact field so owners can fix them."""

import hashlib

import yaml
from pydantic import BaseModel, ValidationError

from warden.policy.models import Policy
from warden.tools.specs import TOOLS

POLICY_PATH = ".warden/policy.yaml"
NO_POLICY_HASH = "none"


class PolicyError(Exception):
    """The policy file cannot be used. The job must not run under a policy it cannot read."""


class LoadedPolicy(BaseModel):
    policy: Policy
    # sha256 of the exact file text (or "none"), stored per job so we know what was enforced.
    hash: str


def policy_hash(text: str | None) -> str:
    if text is None:
        return NO_POLICY_HASH
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def load_policy(text: str | None) -> LoadedPolicy:
    """Parse and validate policy text. `None` (no file) means an empty policy: read-only tools are
    allowed and every side-effecting tool is denied."""
    if text is None or not text.strip():
        return LoadedPolicy(policy=Policy(), hash=policy_hash(text))
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as e:
        mark = getattr(e, "problem_mark", None)
        where = f" at line {mark.line + 1}, column {mark.column + 1}" if mark else ""
        problem = getattr(e, "problem", None) or "invalid YAML"
        raise PolicyError(f"{POLICY_PATH}: {problem}{where}") from None
    if raw is None:
        return LoadedPolicy(policy=Policy(), hash=policy_hash(text))
    if not isinstance(raw, dict):
        raise PolicyError(f"{POLICY_PATH}: top level must be a mapping (deny/ask/allow/budget)")
    try:
        policy = Policy.model_validate(raw)
    except ValidationError as e:
        problems = "; ".join(
            f"{_loc(err['loc'])}: {err['msg']}" for err in e.errors(include_url=False)
        )
        raise PolicyError(f"{POLICY_PATH}: {problems}") from None
    _check_semantics(policy)
    return LoadedPolicy(policy=policy, hash=policy_hash(text))


def _loc(loc: tuple[str | int, ...]) -> str:
    out = ""
    for part in loc:
        out += f"[{part}]" if isinstance(part, int) else (f".{part}" if out else str(part))
    return out or "policy"


def _check_semantics(policy: Policy) -> None:
    seen: dict[str, str] = {}
    for section in ("deny", "ask", "allow"):
        for i, rule in enumerate(getattr(policy, section)):
            where = f"{section}[{i}]"
            if rule.id in seen:
                raise PolicyError(
                    f"{POLICY_PATH}: {where}.id: duplicate rule id '{rule.id}' "
                    f"(also used at {seen[rule.id]})"
                )
            seen[rule.id] = where
            for tool in rule.tools:
                if tool != "*" and tool not in TOOLS:
                    raise PolicyError(
                        f"{POLICY_PATH}: {where}.tools: unknown tool '{tool}'. "
                        f"Known: {', '.join(TOOLS)} or '*'"
                    )
