"""Count how a finished fix hides compiler errors instead of fixing them (D-47 amendment).

A pushed fix can pass the project's own type check and tests by silencing errors: `@ts-ignore`,
`as any`, `: any`, or lines whose only change is a cast or a type argument. Warden refuses such
edits (D-36); the plain agent does not, so every score reports this count next to pass/fail.
Uses the same patterns as Warden's live check (`warden.tools.edit_checks.silencing_report`).

    python evals/runner/silencing.py <before_dir> <after_dir>

Compares every .ts/.tsx/.mts/.cts file in <after_dir> with the same path in <before_dir> (a file
missing there counts as new, and a new file's casts are not counted as edits).
"""

import sys
from collections import Counter
from pathlib import Path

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


def summary(found: dict[str, list[str]]) -> str:
    total = Counter(x for items in found.values() for x in items)
    if not total:
        return "0 silencing edits"
    kinds = ", ".join(f"{n} x {k}" for k, n in total.most_common())
    return f"{sum(total.values())} silencing edits ({kinds}) in {len(found)} files"


if __name__ == "__main__":
    found = count(Path(sys.argv[1]), Path(sys.argv[2]))
    for path, items in found.items():
        print(f"  {path}: {', '.join(items)}")
    print(summary(found))
