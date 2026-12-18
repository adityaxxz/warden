"""Edits that hide a compiler error instead of fixing it (D-36).

After a major upgrade, a type error is the new version saying the code means something else now.
An edit whose only change is an explicit type argument (`app.get<{ id: string }>(...)`), a cast
(`x as Foo`), `any` or a `@ts-ignore` makes the compiler quiet and leaves the behaviour broken
(live run 9: five Express routes kept their invalid path syntax). Such edits are rejected with a
pointer to the real cause. Only lines the edit changes are judged; code that was already there is
left alone.
"""

import difflib
import json
import re
from collections import Counter
from typing import cast

_SUPPRESSION = re.compile(
    r"@ts-(?:ignore|expect-error|nocheck)\b|\bas\s+any\b|\bas\s+unknown\s+as\b|:\s*any\b|<any>"
)
# A type argument list right before a call's parentheses, one level of nesting.
_TYPE_ARGS = re.compile(r"<(?:[^<>()]|<[^<>()]*>)*>(?=\s*\()")
_CAST = re.compile(r"\s+as\s+(?:const\b|[A-Za-z_$][\w$.]*(?:<(?:[^<>]|<[^<>]*>)*>)?(?:\[\])*)")
_SPACE = re.compile(r"\s+")


def _bare(line: str) -> str:
    return _SPACE.sub("", line)


def silencing_edit(old: str, new: str) -> str | None:
    """Why the edit from `old` to `new` only silences the compiler, or None if it does not."""
    # Per kind, not by text search: a file that already has a `@ts-expect-error` and gets a second
    # one adds a suppression whose text is in `old` too (martian, 2026-12-18: looking for a match
    # not in `old` raised StopIteration and crashed the job instead of refusing the edit).
    before = Counter(m.group(0) for m in _SUPPRESSION.finditer(old))
    grown = [s for s, n in Counter(m.group(0) for m in _SUPPRESSION.finditer(new)).items()
             if n > before[s]]  # fmt: skip
    if grown:
        return f"it adds `{grown[0].strip()}`, which switches the type check off"
    old_lines, new_lines = old.splitlines(), new.splitlines()
    matcher = difflib.SequenceMatcher(a=old_lines, b=new_lines, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag != "replace" or i2 - i1 != j2 - j1:
            continue
        for before, after in zip(old_lines[i1:i2], new_lines[j1:j2], strict=True):
            if _bare(before) == _bare(after):
                continue
            without_types = _TYPE_ARGS.sub("", after)
            for candidate, what in (
                (without_types, "an explicit type argument"),
                (_CAST.sub("", after), "a cast"),
                (_CAST.sub("", without_types), "a type argument and a cast"),
            ):
                if _bare(candidate) == _bare(before):
                    return f"its only change to `{after.strip()[:120]}` is {what}"
    return None


# D-52: compiler checks a tsconfig can switch off for the whole project (the scorer's list,
# evals/runner/silencing.py), and skipLibCheck, which stops checking the packages' own types.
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
_TSCONFIG = re.compile(r"(?:^|/)[jt]sconfig[\w.-]*\.json$")
# tsconfig allows comments and trailing commas: strip them (never inside strings) to parse.
_JSONC = re.compile(r'("(?:\\.|[^"\\])*")|//[^\n]*|/\*.*?\*/', re.DOTALL)
_TRAILING_COMMA = re.compile(r",(\s*[}\]])")


def _options(text: str) -> dict[str, object] | None:
    """A tsconfig's compilerOptions; None when the text does not parse."""
    try:
        data = json.loads(_TRAILING_COMMA.sub(r"\1", _JSONC.sub(lambda m: m.group(1) or "", text)))
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    options = cast(dict[str, object], data).get("compilerOptions")
    return cast(dict[str, object], options) if isinstance(options, dict) else {}


def config_loosening_edit(path: str, old: str, new: str) -> str | None:
    """D-52: why an edit to a tsconfig switches compiler checks off, or None. A flag counts as
    switched off when it was true and no longer is, or is newly set to false (an inherited
    `strict` from `extends` is on unless the file says otherwise); turning skipLibCheck on counts
    too. A file that does not parse is left to the compiler, which reports it."""
    if not _TSCONFIG.search(path.replace("\\", "/")):
        return None
    was = _options(old) if old.strip() else {}
    now = _options(new)
    if was is None or now is None:
        return None
    off = [
        f"{flag} off"
        for flag in STRICT_FLAGS
        if (was.get(flag) is True and now.get(flag) is not True)
        or (flag not in was and now.get(flag) is False)
    ]
    if was.get("skipLibCheck") is not True and now.get("skipLibCheck") is True:
        off.append("skipLibCheck on")
    if not off:
        return None
    return f"it sets {', '.join(off)} in {path}, which turns type checks off for the whole project"


def check_edit(path: str, old: str, new: str) -> str | None:
    """Why an edit only silences the compiler (in code, D-36, or in a tsconfig, D-52), or None."""
    return config_loosening_edit(path, old, new) or silencing_edit(old, new)


def silencing_message(path: str, why: str) -> str:
    return (
        f"edit to {path} rejected: {why}. That hides the compiler error without changing what "
        "the code does. After a major upgrade the error means the new version reads this code "
        "differently: find the cause (often on a line above, such as a route path or a schema) "
        "in the guide section the work order gives, and fix that instead."
    )


def silencing_report(old: str, new: str) -> list[str]:
    """Every way the change from `old` to `new` hides compiler errors, for scoring a finished fix
    (D-47 amendment): one entry per suppression added (`@ts-ignore`, `as any`, `: any`, ...) and per
    changed line whose only change is a type argument or a cast. Unlike `silencing_edit`, which
    judges one edit as it is made, this counts across a whole pushed file, so a fix that both
    repairs some code and silences other code still shows the silencing."""
    counted: list[str] = []
    before, after = _SUPPRESSION.findall(old), _SUPPRESSION.findall(new)
    for token in dict.fromkeys(after):  # each kind, as often as it was added
        added = after.count(token) - before.count(token)
        counted += [_SPACE.sub(" ", token).strip()] * max(0, added)
    old_lines, new_lines = old.splitlines(), new.splitlines()
    matcher = difflib.SequenceMatcher(a=old_lines, b=new_lines, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag != "replace" or i2 - i1 != j2 - j1:
            continue
        for before, after in zip(old_lines[i1:i2], new_lines[j1:j2], strict=True):
            if _bare(before) == _bare(after) or _SUPPRESSION.search(after):
                continue
            without_types = _TYPE_ARGS.sub("", after)
            if _bare(without_types) == _bare(before):
                counted.append("type argument only")
            elif _bare(_CAST.sub("", after)) == _bare(before):
                counted.append("cast only")
            elif _bare(_CAST.sub("", without_types)) == _bare(before):
                counted.append("type argument and cast only")
    return counted
