"""Official migration guides (D-30): find a package's guide, split it into sections by API name.

Any npm package: the registry gives its GitHub repository; Warden looks for MIGRATION.md,
UPGRADING.md and friends, then CHANGELOG.md, at the new version's tag. A few packages keep their
guide on a docs site: `GUIDE_OVERRIDES` pins those to an exact commit. The guide text is used
verbatim; nothing here comes from Warden's evaluation data. No embeddings: sections are found by
exact identifiers (keyed lookup), which is deterministic and auditable.
"""

import hashlib
import json
import re
from dataclasses import dataclass, field, replace
from typing import Any, cast

from warden.integrations.docs_source import DocsFetcher, github_repo, npm_metadata_url, raw_url

SECTION_CHARS = 2_500
EXAMPLE_LINES = 5
MAX_GUIDES = 2


@dataclass(frozen=True)
class GuideSource:
    title: str
    url: str  # raw Markdown, pinned to a commit
    page: str  # the human-readable page, for citations
    # (heading text, regex) for sections that name no API in their heading, so the matcher can
    # still find the old usage in code. Reviewed by hand against the pinned guide text.
    search: tuple[tuple[str, str], ...] = ()


# (package, new major) -> pinned guide, for packages whose guide is not in their repo.
GUIDE_OVERRIDES: dict[tuple[str, int], GuideSource] = {
    ("zod", 4): GuideSource(
        "Zod 4 migration guide",
        "https://raw.githubusercontent.com/colinhacks/zod/85dba7e1c2954e6e7f3951e101ec52dc705fb44e/"
        "packages/docs/content/v4/changelog.mdx",
        "https://zod.dev/v4/changelog",
    ),
    ("express", 5): GuideSource(
        "Express 5 migration guide",
        "https://raw.githubusercontent.com/expressjs/expressjs.com/"
        "472119366bbffc206e0deba32277d607cf9f6e13/src/content/pages/en/guide/migrating-5.mdx",
        "https://expressjs.com/en/guide/migrating-5.html",
        # The guide's "Path route matching syntax": an unnamed `*`, an optional `:name?` and a
        # regexp `:name(...)` in a route string are no longer valid.
        search=(
            (
                "Path route matching syntax",
                r"""["'][^"']*(/\*["'/]|:[A-Za-z_$][A-Za-z0-9_$]*(\?|\())""",
            ),
        ),
    ),
}

GUIDE_FILES = ("MIGRATION.md", "MIGRATING.md", "UPGRADING.md", "UPGRADE.md", "CHANGELOG.md")

_CHANGE = re.compile(r"(\S+) [\^~v=]*(\d+)([\w.+-]*) -> [\^~v=]*(\d+)([\w.+-]*)")


@dataclass(frozen=True)
class PackageChange:
    name: str
    from_version: str
    to_version: str

    @property
    def from_major(self) -> int:
        return int(self.from_version.split(".")[0])

    @property
    def to_major(self) -> int:
        return int(self.to_version.split(".")[0])


def parse_changes(packages: str) -> list[PackageChange]:
    """`upgrade_jobs.packages` ("zod 3.25.76 -> 4.6.7; ...") -> the major-version changes."""
    out: list[PackageChange] = []
    for name, a_major, a_rest, b_major, b_rest in _CHANGE.findall(packages):
        change = PackageChange(name, a_major + a_rest, b_major + b_rest)
        if change.to_major > change.from_major:
            out.append(change)
    return out


# --- sections ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class Section:
    number: int  # global across the job's guides; what read_guide takes
    title: str
    text: str
    heading_tokens: frozenset[str]  # identifiers named in the heading (strong match)
    body_tokens: frozenset[str]  # identifiers in inline code and removed diff lines (weak match)
    search: str  # regex for the old API in source code ("" = nothing specific to search)


@dataclass(frozen=True)
class Guide:
    package: str
    title: str
    source_url: str
    page: str
    sha256: str
    sections: tuple[Section, ...] = field(default_factory=tuple[Section, ...])

    def to_json(self) -> dict[str, Any]:
        return {
            "package": self.package,
            "title": self.title,
            "source_url": self.source_url,
            "page": self.page,
            "sha256": self.sha256,
            "sections": [
                {
                    "number": s.number,
                    "title": s.title,
                    "text": s.text,
                    "heading_tokens": sorted(s.heading_tokens),
                    "body_tokens": sorted(s.body_tokens),
                    "search": s.search,
                }
                for s in self.sections
            ],
        }

    @staticmethod
    def from_json(d: dict[str, Any]) -> "Guide":
        return Guide(
            package=d["package"],
            title=d["title"],
            source_url=d["source_url"],
            page=d["page"],
            sha256=d["sha256"],
            sections=tuple(
                Section(
                    number=s["number"],
                    title=s["title"],
                    text=s["text"],
                    heading_tokens=frozenset(s["heading_tokens"]),
                    body_tokens=frozenset(s["body_tokens"]),
                    search=s["search"],
                )
                for s in d["sections"]
            ),
        )


_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_FENCE = re.compile(r"^\s*(```|~~~)")
_JSX_LINE = re.compile(r"^\s*</?[A-Z][\w.]*(\s[^>]*)?/?>\s*$")
_IMPORT_LINE = re.compile(r"^\s*(import|export)\s.+\sfrom\s+['\"].+['\"];?\s*$")
_SPAN = re.compile(r"`([^`]+)`")
_LITERAL = re.compile(r"'[^']*'|\"[^\"]*\"")
_IDENT = re.compile(r"[A-Za-z_$][\w$]*")
_API_NAME = re.compile(
    r"[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)+(?:\([^)]*\))?|[A-Za-z_$][\w$]*\([^)]*\)"
)
_METHOD_CALL = re.compile(r"\.([A-Za-z_$][\w$]*)\s*\(")
# Calls too common to point at one change.
_GENERIC = frozenset({"get", "set", "use", "all", "on", "then", "map", "create", "parse", "z"})


def _clean(markdown: str) -> list[str]:
    text = markdown.replace("\r\n", "\n")
    if text.startswith("---\n"):  # front matter
        end = text.find("\n---", 4)
        if end != -1:
            text = text[end + 4 :]
    return [ln for ln in text.split("\n") if not _JSX_LINE.match(ln) and not _IMPORT_LINE.match(ln)]


def _api_candidates(heading: str) -> list[str]:
    spans = _SPAN.findall(heading)
    plain = _SPAN.sub(" ", heading)
    return spans + _API_NAME.findall(plain)


def _search_name(candidate: str) -> str | None:
    """Regex for the old API a heading names, or None if it names nothing specific."""
    c = candidate.strip()
    if "(" in c:
        before = c[: c.rfind("(")]
        names = _IDENT.findall(before)
        if not names or names[-1] in _GENERIC:
            return None
        return r"\." + re.escape(names[-1]) + r"\("
    names = _IDENT.findall(c)
    if not names:
        return None
    last = names[-1]
    if "." in c:
        return None if last in _GENERIC else r"\." + re.escape(last) + r"\b"
    if len(names) == 1 and ("_" in last or (len(last) >= 9 and re.search(r"[a-z][A-Z]", last))):
        return r"\b" + re.escape(last) + r"\b"
    return None


def split_sections(markdown: str, start: int = 1) -> list[Section]:
    """Sections at the guide's two top heading levels; deeper headings ("How to update") stay
    inside their section. A child section with no API name of its own inherits its parent's."""
    lines = _clean(markdown)
    headings: list[tuple[int, int, str]] = []  # (line index, level, text)
    in_fence = False
    for i, ln in enumerate(lines):
        if _FENCE.match(ln):
            in_fence = not in_fence
            continue
        m = None if in_fence else _HEADING.match(ln)
        if m:
            headings.append((i, len(m.group(1)), m.group(2)))
    if not headings:
        return []
    levels = sorted({lvl for _, lvl, _ in headings})
    if levels[0] == 1 and sum(1 for _, lvl, _ in headings if lvl == 1) == 1 and len(levels) > 1:
        levels = levels[1:]  # a lone "# Title"
    top = set(levels[:2])
    starts = [(i, lvl, t) for i, lvl, t in headings if lvl in top]

    out: list[Section] = []
    parent_title, parent_search = "", ""
    for k, (i, lvl, title) in enumerate(starts):
        end = starts[k + 1][0] if k + 1 < len(starts) else len(lines)
        body = lines[i + 1 : end]
        candidates = _api_candidates(title)
        heading_tokens = frozenset(t for c in candidates for t in _IDENT.findall(c))
        body_tokens: set[str] = set()
        removed_calls: set[str] = set()
        added_calls: set[str] = set()
        fence = False
        for ln in body:
            if _FENCE.match(ln):
                fence = not fence
                continue
            if fence:
                code = ln.lstrip()
                if code.startswith("-") and not code.startswith("---"):
                    body_tokens.update(_IDENT.findall(code[1:]))
                    removed_calls.update(_METHOD_CALL.findall(code))
                elif code.startswith("+") and not code.startswith("+++"):
                    added_calls.update(_METHOD_CALL.findall(code))
                continue
            for span in _SPAN.findall(ln):
                body_tokens.update(_IDENT.findall(span))
        patterns = sorted({p for c in candidates if (p := _search_name(c))})
        if not patterns:  # the old API named only in the guide's diff: removed, not added back
            gone = sorted(n for n in removed_calls - added_calls if n not in _GENERIC)
            patterns = [r"\." + re.escape(n) + r"\(" for n in gone]
        search = "|".join(patterns)
        if lvl == min(top):
            parent_title, parent_search = title, search
            full_title = title
        else:
            full_title = f"{parent_title} > {title}" if parent_title else title
            search = search or parent_search
        text = "\n".join([f"{'#' * lvl} {full_title}", *body]).strip()
        text = re.sub(r"\n{3,}", "\n\n", text)
        if len(text) > SECTION_CHARS:
            text = text[:SECTION_CHARS].rsplit("\n", 1)[0] + "\n[... section cut]"
        out.append(
            Section(
                start + len(out), full_title, text, heading_tokens, frozenset(body_tokens), search
            )
        )
    return out


_VERSION_HEADING = re.compile(
    r"^#{1,3}\s+\[?v?(\d+)(?:\.\d+){0,2}\b"
)  # "## 11.0", "## [v5.0.0](...)", "## v6 - 2020"


def changelog_for_majors(markdown: str, from_major: int, to_major: int) -> str:
    """The part of a CHANGELOG about every major after `from_major` up to `to_major`: a jump from
    v6 to v11 crosses the breaking changes of 7, 8, 9, 10 and 11. Version headings may be
    `## 5.0.0`, `## v5.1.0` or `## 11.0`."""
    keep: list[str] = []
    inside = False
    for ln in _clean(markdown):
        m = _VERSION_HEADING.match(ln)
        if m:
            inside = from_major < int(m.group(1)) <= to_major
        if inside:
            keep.append(ln)
    return "\n".join(keep)


# --- finding a guide --------------------------------------------------------------------------


def _discover(change: PackageChange, fetch: DocsFetcher) -> tuple[str, str, str] | None:
    """(url, text, title) of a migration document in the package's own repository, if any."""
    meta_text = fetch.get_text(npm_metadata_url(change.name, change.to_version))
    if not meta_text:
        return None
    try:
        meta: Any = json.loads(meta_text)
    except ValueError:
        return None
    fields = cast(dict[str, object], meta) if isinstance(meta, dict) else {}
    repo = github_repo(fields.get("repository"))
    if repo is None:
        return None
    owner, name, directory = repo
    v = change.to_version
    refs = (f"v{v}", v, f"{change.name}@{v}")
    for filename in GUIDE_FILES:
        for folder in dict.fromkeys((directory, "")):
            path = f"{folder}/{filename}" if folder else filename
            for ref in refs:
                try:
                    url = raw_url(owner, name, ref, path)
                except ValueError:
                    continue
                text = fetch.get_text(url)
                if not text:
                    continue
                if filename == "CHANGELOG.md":
                    text = changelog_for_majors(text, change.from_major, change.to_major)
                    if not text.strip():
                        continue
                return url, text, f"{change.name} {filename} ({ref})"
    return None


def load_guides(changes: list[PackageChange], fetch: DocsFetcher) -> list[Guide]:
    """Guides for the job's major upgrades: pinned overrides first, then the package's own repo.
    Type packages (@types/*) ride along with their library and get no guide of their own."""
    guides: list[Guide] = []
    for change in [c for c in changes if not c.name.startswith("@types/")][:MAX_GUIDES]:
        override = GUIDE_OVERRIDES.get((change.name, change.to_major))
        found: tuple[str, str, str, str] | None = None
        if override is not None:
            text = fetch.get_text(override.url)
            if text:
                found = (override.url, text, override.title, override.page)
        if found is None:
            discovered = _discover(change, fetch)
            if discovered is not None:
                url, text, title = discovered
                found = (url, text, title, url)
        if found is None:
            continue
        url, text, title, page = found
        start = 1 + sum(len(g.sections) for g in guides)
        sections = split_sections(text, start=start)
        if override is not None and url == override.url:
            sections = pin_searches(sections, override.search)
        guides.append(
            Guide(
                package=change.name,
                title=title,
                source_url=url,
                page=page,
                sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
                sections=tuple(sections),
            )
        )
    return guides


def pin_searches(sections: list[Section], pins: tuple[tuple[str, str], ...]) -> list[Section]:
    """Give the sections named in `pins` (by heading text) a pinned code search pattern."""
    out: list[Section] = []
    for s in sections:
        pattern = next((rx for heading, rx in pins if s.title.endswith(heading)), None)
        out.append(replace(s, search=pattern) if pattern and not s.search else s)
    return out


def section_example(text: str, code: str = "") -> str:
    """The guide's own code example from a section: the fenced block whose removed lines share
    the most with `code` (the first block on a tie). Empty when the section has none."""
    return scored_example(text, code)[1]


def scored_example(text: str, code: str = "") -> tuple[int, str]:
    """(how much the example shares with `code`, the example); (0, "") when there is none."""
    blocks: list[list[str]] = []
    current: list[str] | None = None
    for ln in text.splitlines():
        if _FENCE.match(ln):
            if current is None:
                current = []
            else:
                blocks.append(current)
                current = None
        elif current is not None:
            current.append(ln)
    blocks = [b for b in blocks if b and not b[0].lstrip().startswith("$ ")]  # not shell sessions
    if not blocks:
        return 0, ""
    width = min((len(ln) - len(ln.lstrip()) for b in blocks for ln in b if ln.strip()), default=0)

    def score(block: list[str]) -> int:
        removed = " ".join(ln for ln in block if ln.lstrip().startswith("-")) or " ".join(block)
        literals = "".join(_LITERAL.findall(removed))
        code_literals = "".join(_LITERAL.findall(code))
        shared_marks = {c for c in "?*()[]{}|+!" if c in literals and c in code_literals}
        shared_names = set(_IDENT.findall(removed)) & set(_IDENT.findall(code))
        return 10 * len(shared_marks) + len(shared_names)

    best = max(blocks, key=score) if code else blocks[0]
    points = score(best) if code else 1
    if points == 0:
        return 0, ""  # no example in this section is about this line
    lines = [ln[width:] for ln in best if ln.strip()][:EXAMPLE_LINES]
    return points, "\n".join(lines)


def all_sections(guides: list[Guide]) -> list[Section]:
    return [s for g in guides for s in g.sections]


def guide_of(guides: list[Guide], number: int) -> tuple[Guide, Section] | None:
    for g in guides:
        for s in g.sections:
            if s.number == number:
                return g, s
    return None
