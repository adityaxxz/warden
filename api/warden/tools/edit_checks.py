"""Edits that hide a compiler error instead of fixing it (D-36).

After a major upgrade, a type error is the new version saying the code means something else now.
An edit whose only change is an explicit type argument (`app.get<{ id: string }>(...)`), a cast
(`x as Foo`), `any` or a `@ts-ignore` makes the compiler quiet and leaves the behaviour broken
(live run 9: five Express routes kept their invalid path syntax). Such edits are rejected with a
pointer to the real cause. Only lines the edit changes are judged; code that was already there is
left alone.
"""

import difflib
import re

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
    added = len(_SUPPRESSION.findall(new)) - len(_SUPPRESSION.findall(old))
    if added > 0:
        found = next(m.group(0) for m in _SUPPRESSION.finditer(new) if m.group(0) not in old)
        return f"it adds `{found.strip()}`, which switches the type check off"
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


def silencing_message(path: str, why: str) -> str:
    return (
        f"edit to {path} rejected: {why}. That hides the compiler error without changing what "
        "the code does. After a major upgrade the error means the new version reads this code "
        "differently: find the cause (often on a line above, such as a route path or a schema) "
        "in the guide section the work order gives, and fix that instead."
    )
