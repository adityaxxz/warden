"""Moved modules (D-51): where an import that no longer resolves went, from the package itself.

Majors often move or split modules instead of renaming APIs: `jira.js/version3/models/issue`
became `jira.js/cloud`, `@apollo/server/express4` became the separate package
`@as-integrations/express5`. The compiler names the old path (TS2307) or the missing name (TS2305),
and the answer is in the installed package: its `exports` map lists the entry points, and the
project's own TypeScript compiler lists what each one exports. No model involved, so the work order
states facts the agent cannot talk itself out of.

`RESOLVER` runs in the sandbox (Node, with the project's `typescript`); the rest is pure functions
over its JSON output and the guide sections.
"""

import re
from dataclasses import dataclass, field

from pydantic import BaseModel

from warden.upgrade.guides import Section

MAX_MODULES = 8
MAX_ENTRIES_SHOWN = 12
MAX_COMPANIONS = 6
MAX_RELATED = 3

# TS2307 Cannot find module 'x' ...; TS2305 Module '"x"' has no exported member 'Y'; TS2724 the
# same with "Did you mean". Only bare specifiers (packages), never relative imports.
_MISSING_MODULE = re.compile(r"^TS2307 Cannot find module '([^']+)'")
_MISSING_MEMBER = re.compile(
    r"^TS(?:2305|2724) Module '\"([^\"]+)\"' has no exported member (?:named )?'([^']+)'"
)
_TYPE_AS_VALUE = re.compile(r"^TS2693 '([A-Za-z_$][\w$]*)' only refers to a type")
_IMPORT_FROM = re.compile(r"\bfrom\s+['\"]([^'\"]+)['\"]")
_CAMEL = re.compile(r"[A-Z]?[a-z]+\d*|[A-Z]+\d*(?![a-z])")
# Parts of a camelCase name too common to point at one guide section.
_GENERIC_PARTS = frozenset({"client", "type", "options", "config", "create", "get", "set"})
_BRACES = re.compile(r"\b(?:import|export)\s+(?:type\s+)?\{([^}]*)\}\s*from\b")
_NAME = re.compile(r"^(?:type\s+)?([A-Za-z_$][\w$]*)")
_SEGMENT = re.compile(r"[A-Za-z_$][\w$]*")
# Path segments that name a layout, not an API: never evidence for a guide section.
_LAYOUT = frozenset(
    {"lib", "dist", "out", "src", "esm", "cjs", "mjs", "index", "types", "build", "es", "umd"}
    | {"node", "modules", "models", "utils"}
)
# A package name a guide mentions: scoped anywhere, unscoped only after an install command.
_SCOPED = re.compile(r"(?<![\w./-])@[a-z0-9][\w.-]*/[a-z0-9][\w.-]*")
_INSTALL = re.compile(
    r"\b(?:npm (?:install|i|add)|yarn add|pnpm (?:add|install))((?:\s+[@\w./-]+)+)"
)
_TRAILING_MAJOR = re.compile(r"^(.*?)[-_.]?v?(\d+)$")


# The TypeScript the analysis scripts use: the project's own when it has the JavaScript compiler
# API, else a pinned copy Warden installs outside the repo (`ENSURE_TS`). TypeScript 7 is the
# native compiler and has no `createProgram`, so on a TS 7 project the scripts found nothing.
ANALYSIS_TS_DIR = "/tmp/warden-ts"  # noqa: S108 (a path in the sandbox)
ANALYSIS_TYPESCRIPT = "typescript@6.0.3"
TS_LOADER = (
    "const loadTs = () => {\n"
    f'  for (const base of [process.cwd(), "{ANALYSIS_TS_DIR}"]) {{\n'
    '    try { const t = require(require.resolve("typescript", { paths: [base] }));\n'
    "      if (t.createProgram && t.sys) return t; } catch (e) {}\n"
    "  }\n"
    "  return null;\n"
    "};"
)
ENSURE_TS = (
    """node -e 'try { const t = require(require.resolve("typescript", """
    """{ paths: [process.cwd()] })); process.exit(t.createProgram ? 0 : 1) } """
    """catch (e) { process.exit(1) }' """
    f"|| [ -d {ANALYSIS_TS_DIR}/node_modules/typescript ] "
    f"|| npm install --no-save --no-audit --no-fund --silent --prefix {ANALYSIS_TS_DIR} "
    f"{ANALYSIS_TYPESCRIPT} >/dev/null 2>&1; true"
)

# Run as `node <script> <requests.json>` in the repo. Reads ./package.json and each package's
# package.json; for the names asked about, compiles one throwaway file that imports every entry
# point (written under node_modules, which git ignores, and removed) and asks the project's own
# TypeScript compiler what each entry exports, so re-exports and `export *` count. Without
# typescript it still lists the entry points.
RESOLVER = (
    r"""
const fs = require("fs"), path = require("path");
const read = (p) => {
  try { return JSON.parse(fs.readFileSync(p, "utf8")); } catch (e) { return null; }
};
"""
    + TS_LOADER
    + r"""
const ts = loadTs();
const own = read("package.json") || {};
const deps = Object.assign({}, own.peerDependencies, own.optionalDependencies,
  own.devDependencies, own.dependencies);
const modules = [];
for (const [spec, names] of JSON.parse(process.argv[2] || "[]")) {
  const parts = spec.split("/");
  const pkg = spec.startsWith("@") ? parts.slice(0, 2).join("/") : parts[0];
  const meta = read(path.join("node_modules", pkg, "package.json"));
  if (!meta) { modules.push({ spec, package: pkg, installed: false }); continue; }
  const ex = meta.exports;
  let keys = ["."];
  const sub = ex && typeof ex === "object" && !Array.isArray(ex) ? Object.keys(ex) : [];
  if (sub.some((k) => k.startsWith(".")))
    keys = sub.filter((k) => k.startsWith(".") && !k.includes("*") && !k.endsWith(".json"));
  const entries = keys.map((k) => (k === "." ? pkg : pkg + "/" + k.slice(2)));
  const found = {}, typeOnly = {}, related = {};
  const isValue = (checker, s) => {
    const t = s.flags & ts.SymbolFlags.Alias ? checker.getAliasedSymbol(s) : s;
    return (t.flags & ts.SymbolFlags.Value) !== 0;
  };
  if (ts && names.length) {
    const file = path.resolve("node_modules", ".warden-resolve.ts");
    const lines = entries.map((e, i) => "import * as m" + i + " from " + JSON.stringify(e) + ";");
    fs.writeFileSync(file, lines.join("\n"));
    try {
      const bundler = ts.ModuleResolutionKind.Bundler;
      const prog = ts.createProgram([file], {
        module: bundler ? ts.ModuleKind.ESNext : ts.ModuleKind.NodeNext,
        moduleResolution: bundler || ts.ModuleResolutionKind.NodeNext,
        noEmit: true, skipLibCheck: true, types: [],
      });
      const checker = prog.getTypeChecker();
      prog.getSourceFile(file).statements.forEach((st, i) => {
        const sym = st.moduleSpecifier && checker.getSymbolAtLocation(st.moduleSpecifier);
        if (!sym) return;
        for (const s of checker.getExportsOfModule(sym)) {
          if (names.includes(s.name)) {
            (found[s.name] = found[s.name] || []).push(entries[i]);
            typeOnly[s.name] = (typeOnly[s.name] ?? true) && !isValue(checker, s);
          }
          // exports whose name contains a wanted one (AgileClient -> createAgileClient)
          for (const n of names) {
            if (s.name === n || !s.name.toLowerCase().includes(n.toLowerCase())) continue;
            const r = (related[n] = related[n] || {});
            if (!r[s.name] && Object.keys(r).length >= 40) continue;
            (r[s.name] = r[s.name] || []).push(entries[i]);
          }
        }
      });
    } finally { fs.unlinkSync(file); }
  }
  const version = meta.version || "";
  const type_only = Object.keys(typeOnly).filter((n) => typeOnly[n]);
  const facts = { entries, found, type_only, related };
  modules.push(Object.assign({ spec, package: pkg, installed: true, version }, facts));
}
process.stdout.write(JSON.stringify({ deps, modules }));
"""
)


@dataclass
class ModuleFacts:
    spec: str  # the import path the code uses
    package: str
    installed: bool
    version: str = ""
    entries: list[str] = field(default_factory=list[str])  # importable entry points, as specs
    found: dict[str, list[str]] = field(default_factory=dict[str, list[str]])  # name -> entries
    type_only: list[str] = field(default_factory=list[str])  # found, but no value (no `new`)
    # name -> {export whose name contains it -> entries}: AgileClient -> createAgileClient
    related: dict[str, dict[str, list[str]]] = field(
        default_factory=dict[str, dict[str, list[str]]]
    )


@dataclass
class ImportFacts:
    deps: dict[str, str]  # the project's package.json dependencies, all kinds
    modules: list[ModuleFacts]


def package_of(spec: str) -> str | None:
    """`@scope/name/sub` -> `@scope/name`, `name/sub` -> `name`; None for relative paths."""
    if spec.startswith((".", "/")) or not spec:
        return None
    parts = spec.split("/")
    if spec.startswith("@"):
        return "/".join(parts[:2]) if len(parts) >= 2 else None
    return parts[0]


def imported_names(line: str) -> list[str]:
    """Names in `import {type A, b as c} from ...` (A, b); [] for default or namespace imports."""
    m = _BRACES.search(line)
    if not m:
        return []
    out: list[str] = []
    for part in m.group(1).split(","):
        if n := _NAME.match(part.strip()):
            out.append(n.group(1))
    return out


def type_only_name(message: str) -> str | None:
    """TS2693 'X' only refers to a type, but is being used as a value: X (a class that became a
    type, often replaced by a factory function)."""
    m = _TYPE_AS_VALUE.match(message)
    return m.group(1) if m else None


def requests_for(
    errors: list[tuple[str, str, str | None]],
) -> list[tuple[str, list[str]]]:
    """(error message, code line, import path of a TS2693 name) -> (import path, names to
    locate), one per path. The import path of a TS2693 name comes from the file's imports (the
    error is on the line that uses it)."""
    wanted: dict[str, list[str]] = {}
    for message, line, imported_from in errors:
        if m := _MISSING_MODULE.match(message):
            spec, names = m.group(1), imported_names(line)
        elif m := _MISSING_MEMBER.match(message):
            spec, names = m.group(1), [m.group(2)]
        elif (name := type_only_name(message)) and imported_from:
            spec, names = imported_from, [name]
        else:
            continue
        if package_of(spec) is None:
            continue
        have = wanted.setdefault(spec, [])
        have.extend(n for n in names if n not in have)
    return list(wanted.items())[:MAX_MODULES]


def import_spec(line: str, name: str) -> str | None:
    """The module an import line brings `name` in from, if it does."""
    m = _IMPORT_FROM.search(line)
    if m and name in imported_names(line):
        return m.group(1)
    return None


def path_tokens(message: str) -> set[str]:
    """Words for matching guide sections to a missing import: the module path's segments beyond
    the package name (`version3`, `express4`) and the parts of a missing name (`Version3Client`
    -> `Version3`); layout words such as `lib` or `models` are left out."""
    words: list[str] = []
    if m := _MISSING_MODULE.match(message) or _MISSING_MEMBER.match(message):
        spec = m.group(1)
        package = package_of(spec)
        if package is not None:
            words += _SEGMENT.findall(spec[len(package) :])
    if m := _MISSING_MEMBER.match(message):
        words += _CAMEL.findall(m.group(2))
    return {w for w in words if len(w) > 2 and w.lower() not in _LAYOUT | _GENERIC_PARTS}


class _ModuleOut(BaseModel):
    spec: str
    package: str
    installed: bool = False
    version: str = ""
    entries: list[str] = []
    found: dict[str, list[str]] = {}
    type_only: list[str] = []
    related: dict[str, dict[str, list[str]]] = {}


class _ResolverOut(BaseModel):
    deps: dict[str, str] = {}
    modules: list[_ModuleOut] = []


def parse_facts(text: str) -> ImportFacts:
    """The resolver's JSON (sandbox output: validated like any external input)."""
    out = _ResolverOut.model_validate_json(text)
    return ImportFacts(dict(out.deps), [ModuleFacts(**m.model_dump()) for m in out.modules])


def render_moved(
    facts: ImportFacts,
    requests: list[tuple[str, list[str]]],
    used_as_value: frozenset[str] = frozenset(),
) -> list[str]:
    """Work order lines for imports that no longer resolve: where each name is exported now."""
    names = dict(requests)
    out: list[str] = []
    for m in facts.modules:
        if not m.installed:
            out.append(f"- '{m.spec}': the package {m.package} is not installed.")
            continue
        head = f"- '{m.spec}' ({m.package} {m.version})"
        wanted = names.get(m.spec, [])
        lines: list[str] = []
        for n in wanted:
            where = m.found.get(n, [])
            # the type-only fact and the related names only where they explain the error: a
            # name used as a value (TS2693), or one no entry point exports
            as_value = n in used_as_value
            if where and as_value and n in m.type_only:
                lines.append(
                    f"   {n}: only a type now (exported by "
                    + " or ".join(f"'{e}'" for e in where)
                    + "): use it in type positions, not as a value or with `new`"
                )
            elif where:
                lines.append(f"   {n}: import it from " + " or ".join(f"'{e}'" for e in where))
            else:
                lines.append(
                    f"   {n}: no entry point of {m.package} {m.version} exports it (moved to "
                    "another package, renamed or removed: check the guide)"
                )
            rel = m.related.get(n, {})
            if rel and (as_value or not where):
                shortest = sorted(rel.items(), key=lambda kv: (len(kv[0]), kv[0]))[:MAX_RELATED]
                named = "; ".join(
                    f"{r} from " + " or ".join(f"'{e}'" for e in es[:3]) for r, es in shortest
                )
                lines.append(f"   exports with {n} in their name: {named}")
        entries = m.entries[:MAX_ENTRIES_SHOWN]
        more = " ..." if len(m.entries) > len(entries) else ""
        out.append(f"{head}: entry points " + ", ".join(f"'{e}'" for e in entries) + more)
        out.extend(lines)
    return out


def guide_packages(sections: list[Section]) -> list[str]:
    """Package names the sections mention, in order of first mention."""
    seen: dict[str, None] = {}
    for s in sections:
        for name in _SCOPED.findall(s.text):
            seen.setdefault(name.rstrip(".,;:)"), None)
        for m in _INSTALL.finditer(s.text):
            for arg in m.group(1).split():
                if not arg.startswith("-"):
                    seen.setdefault(_without_version(arg), None)
    return list(seen)


def _without_version(arg: str) -> str:
    """`name@^2`, `@scope/name@2` -> the package name."""
    at = arg.find("@", 1)
    return arg[:at] if at > 0 else arg


def _major(version_range: str) -> int | None:
    m = re.search(r"(\d+)", version_range)
    return int(m.group(1)) if m else None


def render_companions(
    sections: list[Section], facts: ImportFacts, upgraded: frozenset[str]
) -> list[str]:
    """Packages the guide names that the project does not have, each beside the project's own
    package it is for when the name says so (`@as-integrations/express5` beside express 5)."""
    out: list[str] = []
    for name in guide_packages(sections):
        if name in facts.deps or name in upgraded or len(out) >= MAX_COMPANIONS:
            continue
        base = name.rsplit("/", 1)[-1]
        note = ""
        if m := _TRAILING_MAJOR.match(base):
            stem, number = m.group(1), int(m.group(2))
            if stem in facts.deps:
                have = _major(facts.deps[stem])
                match = "matches" if have == number else "does not match"
                note = (
                    f" (for {stem} {number}; this project has {stem} {facts.deps[stem]}: {match})"
                )
        out.append(f"- {name}{note}")
    return out
