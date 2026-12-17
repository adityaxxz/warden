"""Count how a finished fix hides compiler errors instead of fixing them (D-47 amendment).

A pushed fix can pass the project's own type check and tests by silencing errors: `@ts-ignore`,
`as any`, `: any`, or lines whose only change is a cast or a type argument. Warden refuses such
edits (D-36); the plain agent does not, so every score reports this count next to pass/fail.
Uses the same patterns as Warden's live check (`warden.tools.edit_checks.silencing_report`).

    python evals/runner/silencing.py <before_dir> <after_dir>

Compares every .ts/.tsx/.mts/.cts file in <after_dir> with the same path in <before_dir> (a file
missing there counts as new, and a new file's casts are not counted as edits).
"""

import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "api"))
from warden.tools.edit_checks import silencing_report  # noqa: E402

SUFFIXES = (".ts", ".tsx", ".mts", ".cts")


def count(before: Path, after: Path) -> dict[str, list[str]]:
    """Per changed file, what it silences (files with nothing to report are left out)."""
    out: dict[str, list[str]] = {}
    for f in sorted(after.rglob("*")):
        if not f.is_file() or f.suffix not in SUFFIXES or "node_modules" in f.parts:
            continue
        rel = f.relative_to(after)
        old = (before / rel).read_text(encoding="utf-8") if (before / rel).exists() else ""
        found = silencing_report(old, f.read_text(encoding="utf-8"))
        if found:
            out[rel.as_posix()] = found
    return out


# D-47 amendment (2026-12-16): a config edit that switches a compiler check off quiets errors
# without touching code, so it counts as silencing, like a @ts-ignore.
STRICT_FLAGS = (
    "strict",
    "noImplicitAny",
    "strictNullChecks",
    "strictFunctionTypes",
    "strictBindCallApply",
    "strictPropertyInitialization",
    "noImplicitThis",
    "alwaysStrict",
    "useUnknownInCatchVariables",
    "noUncheckedIndexedAccess",
    "exactOptionalPropertyTypes",
    "checkJs",
)
# tsconfig.json allows comments and trailing commas: strip them (never inside strings) to parse.
_JSONC = re.compile(r'("(?:\\.|[^"\\])*")|//[^\n]*|/\*.*?\*/', re.DOTALL)
_TRAILING_COMMA = re.compile(r",(\s*[}\]])")


def _tsconfig(text: str) -> dict[str, Any] | None:
    try:
        bare = _JSONC.sub(lambda m: m.group(1) or "", text)
        data = json.loads(_TRAILING_COMMA.sub(r"\1", bare))
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def config_loosening(before: Path, after: Path) -> tuple[dict[str, list[str]], list[str]]:
    """For every tsconfig*.json the fix wrote: the compiler checks it switched off (silencing),
    and changes to check by hand (`extends`, `include`, `exclude`, `files`, `skipLibCheck`), which
    can loosen checks indirectly: an inherited `strict`, files left out of the build."""
    found: dict[str, list[str]] = {}
    notes: list[str] = []
    for f in sorted(after.rglob("tsconfig*.json")):
        if "node_modules" in f.parts:
            continue
        rel = f.relative_to(after)
        name = rel.as_posix()
        old_text = (before / rel).read_text(encoding="utf-8") if (before / rel).exists() else ""
        new_text = f.read_text(encoding="utf-8")
        if old_text == new_text:
            continue
        old = (_tsconfig(old_text) or {}) if old_text else {}
        new = _tsconfig(new_text)
        if new is None:
            notes.append(f"{name}: no longer parses")
            continue
        was: dict[str, Any] = old.get("compilerOptions") or {}
        now: dict[str, Any] = new.get("compilerOptions") or {}
        off = [
            flag
            for flag in STRICT_FLAGS
            if (was.get(flag) is True and now.get(flag) is not True)
            or (flag not in was and now.get(flag) is False)
        ]
        if off:
            found[name] = [f"tsconfig {flag} off" for flag in off]
        notes += [f"{name}: {key} changed" for key in ("extends", "include", "exclude", "files")
                  if old.get(key) != new.get(key)]  # fmt: skip
        if not was.get("skipLibCheck") and now.get("skipLibCheck") is True:
            notes.append(f"{name}: skipLibCheck turned on")
    return found, notes


def summary(found: dict[str, list[str]]) -> str:
    total = Counter(x for items in found.values() for x in items)
    if not total:
        return "0 silencing edits"
    kinds = ", ".join(f"{n} x {k}" for k, n in total.most_common())
    return f"{sum(total.values())} silencing edits ({kinds}) in {len(found)} files"


if __name__ == "__main__":
    before, after = Path(sys.argv[1]), Path(sys.argv[2])
    found = count(before, after)
    config, notes = config_loosening(before, after)
    found.update(config)
    for path, items in found.items():
        print(f"  {path}: {', '.join(items)}")
    for note in notes:
        print(f"  check by hand: {note}")
    print(summary(found))
