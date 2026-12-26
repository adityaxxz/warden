"""The upgrade itself must survive the fix (D-64).

Live run of 2026-12-25: after 41 steps on a package that had become ES-module only, the agent set
its version in package.json back to the old major. Tests and CI passed, because nothing was left to
fix, and Warden asked a person to approve the pull request. Passing tests were the only goal it
checked, and undoing the upgrade is the shortest way there.
"""

import re
from typing import Any

from pydantic import TypeAdapter

_MANIFEST = TypeAdapter(dict[str, Any])
_GROUPS = ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies")
_PRERELEASE = re.compile(r"(?<=\d)[-+][0-9A-Za-z][0-9A-Za-z.-]*")
_VERSION = re.compile(r"(<(?!=))?\s*[v=]?(\d+)(?:\.(\d+))?(?:\.(\d+))?")
_ANY = 1_000_000


def _highest(spec: str) -> tuple[int, int] | None:
    """The highest (major, minor) a version range allows; None when it names no version."""
    found: list[tuple[int, int]] = []
    for part in _PRERELEASE.sub("", spec).split("||"):
        versions = list(_VERSION.finditer(part))
        if not versions or (">" in part and "<" not in part):
            return None  # "*", "latest", or no upper end
        for m in versions:
            major, minor, patch = int(m[2]), int(m[3] or 0), int(m[4] or 0)
            if m[1] and minor == 0 and patch == 0:  # "<3.0.0" stops before 3
                major, minor = major - 1, _ANY
            found.append((major, minor))
    return max(found)


def below(spec: str, version: str) -> bool:
    """Whether a version or range stays under the major version of `version` (for 0.x releases,
    under its minor: 0.4 to 0.5 may break as much as 1 to 2)."""
    if spec.startswith("npm:"):  # an alias: npm:name@range
        spec = spec.rpartition("@")[2]
    elif ":" in spec or "/" in spec:  # a path, a URL, workspace: only the installed copy can tell
        return False
    high, new = _highest(spec), _highest(version)
    if high is None or new is None:
        return False
    return high[0] < new[0] if new[0] else high < new


def _specs(manifest: str, name: str) -> list[str]:
    """Every version range a package.json gives this package, forced versions included."""
    try:
        data = _MANIFEST.validate_json(manifest)
    except ValueError:
        return []
    pnpm = data.get("pnpm")
    places = [data.get(g) for g in (*_GROUPS, "overrides", "resolutions")]
    places.append(pnpm.get("overrides") if isinstance(pnpm, dict) else None)  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
    out: list[str] = []
    for place in places:
        if not isinstance(place, dict):
            continue
        for key, spec in place.items():  # pyright: ignore[reportUnknownVariableType]
            forced = str(key).startswith(name + "@")  # pyright: ignore[reportUnknownArgumentType]
            if isinstance(spec, str) and (key == name or forced):
                out.append(spec)
    return out


def undone(path: str, before: str, after: str, keep: dict[str, str]) -> dict[str, tuple[str, str]]:
    """{package: (range now written, upgraded version)} for upgraded packages this edit of a
    package.json takes back below their new version. What was already below stays allowed: another
    package.json of the repository may use the old version on purpose."""
    if path.rsplit("/", 1)[-1] != "package.json":
        return {}
    out: dict[str, tuple[str, str]] = {}
    for name, version in keep.items():
        had = _specs(before, name)
        for spec in _specs(after, name):
            if below(spec, version) and spec not in had:
                out[name] = (spec, version)
    return out


def refusal(found: dict[str, tuple[str, str]], what: str) -> str:
    lines = "; ".join(f"{n} would be at {now}, not {new}" for n, (now, new) in found.items())
    return (
        f"{what}: it undoes the upgrade this job is for ({lines}). Keep the new version and change "
        "what does not work with it: the code, or the test and build configuration. If that cannot "
        "be done, finish with status failed and say what stands in the way."
    )
