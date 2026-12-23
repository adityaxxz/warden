"""What changed in the upgraded package (D-59): facts read from the old and the new version.

A migration guide was found for only 2 of 5 real projects, and a package that became an ES module
only, or stopped bringing in global types, says so in its own files. `CHANGES` compares the two
installed versions (the old one sits beside the repo for the behaviour snapshot, D-40): how the
package can be loaded, which entry points and exports went away, which global types it no longer
brings in, and how the names this project uses are declared now. Without the old version it still
reports how the new one can be loaded.

Facts only, the same for every package: nothing here knows a package, a project or a fix. Runs in
the sandbox, deterministic, no model involved.
"""

import re

from pydantic import BaseModel

from warden.upgrade.imports import TS_LOADER

CHANGES_CHARS = 3_500  # in the brief, which is sent with every request
MAX_EXPORTS = 12
MAX_NAMES = 8

# Run as `node <script> '{"packages": [...], "names": {pkg: [...]}, "old": "/dir"}'` in the repo.
CHANGES = (
    r"""
const fs = require("fs"), path = require("path");
"""
    + TS_LOADER
    + r"""
const ts = loadTs();
const input = JSON.parse(process.argv[2] || "{}");
const NEW = process.cwd(), OLD = input.old;
const read = (p) => {
  try { return JSON.parse(fs.readFileSync(p, "utf8")); } catch (e) { return null; }
};
const manifest = (root, pkg) => read(path.join(root, "node_modules", pkg, "package.json"));

// How `require(pkg)` finds the package: "commonjs", "esm" (a file that is an ES module) or "none"
// (no entry for require at all).
function target(entry, conditions) {
  if (typeof entry === "string") return entry;
  if (Array.isArray(entry)) return entry.map((e) => target(e, conditions)).find((e) => e) || null;
  if (!entry) return null;
  for (const key of Object.keys(entry))
    if (conditions.includes(key)) {
      const t = target(entry[key], conditions);
      if (t) return t;
    }
  return null;
}
// The module system of a file: its extension, else the nearest package.json above it (a CommonJS
// build often sits in its own folder with its own "type").
function moduleType(dir, file) {
  if (file.endsWith(".cjs")) return "commonjs";
  if (file.endsWith(".mjs")) return "esm";
  for (let d = path.dirname(path.join(dir, file)); d.startsWith(dir); d = path.dirname(d)) {
    const near = read(path.join(d, "package.json"));
    if (near) return near.type === "module" ? "esm" : "commonjs";
  }
  return "commonjs";
}
function requireKind(meta, dir) {
  const ex = meta.exports;
  let file;
  if (ex !== undefined && ex !== null) {
    const map = typeof ex === "object" && !Array.isArray(ex);
    const dot = map && Object.keys(ex).some((k) => k.startsWith(".")) ? ex["."] : ex;
    file = target(dot, ["require", "node", "module-sync", "default"]);
    if (!file) return "none";
  } else file = meta.main || "index.js";
  return moduleType(dir, file);
}
function entries(meta) {
  const ex = meta.exports;
  const keys = ex && typeof ex === "object" && !Array.isArray(ex) ? Object.keys(ex) : [];
  return keys.filter((k) => k.startsWith("./") && k !== "./package.json");
}

// Global type packages a package's declarations pull in (/// <reference types="node" />), through
// its own dependencies too: TypeScript then loads them for the whole project.
function program(root, pkg) {
  const file = path.join(root, "node_modules", ".warden-changes.ts");
  fs.writeFileSync(file, "import * as m from " + JSON.stringify(pkg) + "; export { m };");
  try {
    const bundler = ts.ModuleResolutionKind.Bundler;
    const prog = ts.createProgram([file], {
      module: bundler ? ts.ModuleKind.ESNext : ts.ModuleKind.NodeNext,
      moduleResolution: bundler || ts.ModuleResolutionKind.NodeNext,
      target: ts.ScriptTarget.ES2022, noEmit: true, skipLibCheck: true, types: [], strict: true,
    });
    const checker = prog.getTypeChecker();
    const st = prog.getSourceFile(file).statements[0];
    return { prog, checker, module: checker.getSymbolAtLocation(st.moduleSpecifier), at: st };
  } finally { fs.unlinkSync(file); }
}
function globals(prog) {
  const out = new Set();
  for (const sf of prog.getSourceFiles())
    if (!prog.isSourceFileDefaultLibrary(sf))
      for (const r of sf.typeReferenceDirectives) out.add(r.fileName);
  return out;
}
const flat = (s) => s.replace(/import\("[^"]*"\)\./g, "").replace(/\s+/g, " ");
function describe(p, name) {
  let s = p.checker.getExportsOfModule(p.module).find((e) => e.name === name);
  if (!s) return null;
  if (s.flags & ts.SymbolFlags.Alias) s = p.checker.getAliasedSymbol(s);
  const value = (s.flags & ts.SymbolFlags.Value) !== 0;
  const isClass = (s.flags & ts.SymbolFlags.Class) !== 0;
  const flags = ts.TypeFormatFlags.NoTruncation | ts.TypeFormatFlags.WriteArrowStyleSignature;
  const type = value && !isClass ? p.checker.getTypeOfSymbolAtLocation(s, p.at)
    : p.checker.getDeclaredTypeOfSymbol(s);
  const calls = value && !isClass ? type.getCallSignatures() : [];
  const text = calls.length
    ? calls.slice(0, 3).map((c) => flat(p.checker.signatureToString(c, p.at, flags))).join(" | ")
    : "";
  const members = calls.length ? [] : p.checker.getPropertiesOfType(type)
    .map((m) => m.name).filter((n) => !n.startsWith("__") && !n.startsWith("#"));
  const kind = isClass ? "class" : calls.length ? "function" : value ? "value" : "type";
  return { kind, text: text.slice(0, 400), members };
}

const own = read("package.json") || {};
const deps = Object.assign({}, own.peerDependencies, own.optionalDependencies,
  own.devDependencies, own.dependencies);
const out = [];
for (const pkg of input.packages || []) {
  const now = manifest(NEW, pkg), was = OLD ? manifest(OLD, pkg) : null;
  if (!now || pkg.startsWith("@types/")) continue;
  const c = { package: pkg, version: now.version || "", old_version: was ? was.version || "" : "",
    load: requireKind(now, path.join(NEW, "node_modules", pkg)),
    old_load: was ? requireKind(was, path.join(OLD, "node_modules", pkg)) : "",
    node: (now.engines || {}).node || "", old_node: was ? (was.engines || {}).node || "" : "",
    entries_gone: [], globals_gone: [], exports_gone: [], exports_new: [], names: [],
    used_gone: [] };
  if (was) {
    const keys = new Set(entries(now));
    c.entries_gone = entries(was).filter((k) => !keys.has(k));
    try {
      if (ts) {
        const a = program(OLD, pkg), b = program(NEW, pkg);
        if (a.module && b.module) {
          const left = globals(b.prog);
          c.globals_gone = [...globals(a.prog)].filter((g) => !left.has(g));
          const names = (p) => p.checker.getExportsOfModule(p.module).map((e) => e.name);
          const before = names(a), after = names(b);
          c.exports_gone = before.filter((n) => !after.includes(n) && n !== "default");
          c.exports_new = after.filter((n) => !before.includes(n) && n !== "default");
        }
        // the names this project imports, each from the path it imports them from
        for (const [spec, names] of Object.entries(input.names || {})) {
          if (spec !== pkg && !spec.startsWith(pkg + "/")) continue;
          const x0 = spec === pkg ? a : program(OLD, spec);
          const y0 = spec === pkg ? b : program(NEW, spec);
          if (!x0.module) continue;
          for (const n of names) {
            const x = describe(x0, n), y = y0.module ? describe(y0, n) : null;
            if (!x) continue;
            if (!y) { c.used_gone.push(n); continue; }
            const gone = x.members.filter((m) => !y.members.includes(m));
            const fresh = y.members.filter((m) => !x.members.includes(m));
            if (x.kind === y.kind && x.text === y.text && !gone.length) continue;
            c.names.push({ name: n, old_kind: x.kind, kind: y.kind, old_text: x.text,
              text: y.text, gone: gone.slice(0, 15), fresh: fresh.slice(0, 15) });
          }
        }
      }
    } catch (e) { process.stderr.write(String(e && e.stack || e)); }
  }
  out.push(c);
}
const runner = ["jest", "vitest", "mocha", "ava"].find((n) => n in deps) || "";
process.stdout.write(JSON.stringify({ packages: out, runner,
  project: own.type === "module" ? "esm" : "commonjs" }));
"""
)


class NameChange(BaseModel):
    name: str
    old_kind: str = ""  # class, function, value or type
    kind: str = ""
    old_text: str = ""  # call signatures, for a function
    text: str = ""
    gone: list[str] = []  # members it lost
    fresh: list[str] = []


class PackageChange(BaseModel):
    package: str
    version: str = ""
    old_version: str = ""  # "" when the old version was not at hand
    load: str = ""  # what require() finds: commonjs, esm or none
    old_load: str = ""
    node: str = ""
    old_node: str = ""
    entries_gone: list[str] = []
    globals_gone: list[str] = []
    exports_gone: list[str] = []
    exports_new: list[str] = []
    names: list[NameChange] = []
    used_gone: list[str] = []  # names the project imports that are no longer exported


class ChangeFacts(BaseModel):
    packages: list[PackageChange] = []
    project: str = "commonjs"  # the project's own module system (package.json "type")
    runner: str = ""  # its test runner, when it is a known one


def parse_changes_facts(text: str) -> ChangeFacts:
    """The script's JSON (sandbox output: validated like any external input)."""
    return ChangeFacts.model_validate_json(text)


def _words(name: str) -> set[str]:
    return {w.lower() for w in re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])", name)}


def _some(names: list[str], limit: int = MAX_EXPORTS) -> str:
    more = f" and {len(names) - limit} more" if len(names) > limit else ""
    return ", ".join(names[:limit]) + more


def _loading(c: PackageChange, facts: ChangeFacts) -> list[str]:
    if c.load == "commonjs":
        return []
    was = " (the old version did)" if c.old_load == "commonjs" else ""
    if c.old_load == c.load:
        return []  # it was like this before: not what broke
    if c.load == "none":
        text = f"it has no entry point for require(){was}: only `import` can load it"
    else:
        text = (
            f"it is an ES module only, it has no CommonJS build{was}: `import` loads it, require() "
            "only on Node 22.12 or newer"
        )
    out = [text]
    if facts.runner == "jest":
        # how Jest works by default, for any such package (jestjs.io/docs/ecmascript-modules)
        out.append(
            "this project tests with Jest, which by default loads packages the CommonJS way and "
            "does not transform node_modules: a test that loads this package fails (cannot find "
            "module, or unexpected token export) until Jest is configured for it"
        )
    return out


def _one(c: PackageChange, facts: ChangeFacts) -> list[str]:
    lines = _loading(c, facts)
    if c.globals_gone:
        g = ", ".join(c.globals_gone)
        lines.append(
            f"its type definitions used to bring in the global types of {g} for the whole project "
            "and no longer do. If the compiler now misses such global names or modules, the "
            "project has to ask for them itself (`types` in tsconfig.json, @types package "
            "installed)"
        )
    if c.old_node and c.node and c.old_node != c.node:
        lines.append(f"it needs Node {c.node} (before: {c.old_node})")
    if c.entries_gone:
        lines.append(
            "import paths that are gone: " + _some([c.package + e[1:] for e in c.entries_gone])
        )
    if c.used_gone:
        lines.append("gone, and this project imports them: " + _some(c.used_gone))
    if rest := [n for n in c.exports_gone if n not in c.used_gone]:
        lines.append(
            ("other exports" if c.used_gone else "exports") + " that are gone: " + _some(rest)
        )
    if c.exports_new and (c.exports_gone or c.names):
        wanted = {w for n in [*c.used_gone, *(n.name for n in c.names)] for w in _words(n)}
        # the ones sharing a word with a name the project uses first: the likely replacements
        near = sorted(c.exports_new, key=lambda n: -len(wanted & _words(n)))
        lines.append("exports that are new: " + _some(near))
    for n in c.names[:MAX_NAMES]:
        if n.kind != n.old_kind:
            lines.append(f"{n.name} was a {n.old_kind} and is now a {n.kind}")
        if n.text != n.old_text and n.text and n.old_text:
            lines.append(f"{n.name}: was {n.old_text}; now {n.text}")
        if n.gone:
            fresh = f"; new: {_some(n.fresh, 10)}" if n.fresh else ""
            lines.append(f"{n.name} lost: {_some(n.gone, 10)}{fresh}")
    return lines


def render_changes(facts: ChangeFacts, budget: int = CHANGES_CHARS) -> str:
    """The brief's section; "" when there is nothing to say."""
    parts: list[str] = []
    for c in facts.packages:
        if lines := _one(c, facts):
            versions = f"{c.old_version} to {c.version}" if c.old_version else c.version
            parts.append(f"{c.package} {versions}:\n" + "\n".join(f"- {ln}" for ln in lines))
    if not parts:
        return ""
    text = (
        "What changed in the package itself (Warden compared the installed old and new versions; "
        "facts, not a list of what you must do):\n" + "\n".join(parts)
    )
    if len(text) > budget:
        text = text[:budget].rsplit("\n", 1)[0] + "\n[... more changes cut; use api_lookup]"
    return text


def changes_summary(facts: ChangeFacts) -> str:
    """The timeline's one line."""
    if not facts.packages:
        return "skipped: the package was not found"
    return "; ".join(
        f"{c.package} {c.old_version or '?'} -> {c.version}: require finds {c.load or '?'}"
        + (f" (was {c.old_load})" if c.old_load else "")
        + f", {len(c.exports_gone)} exports gone ({len(c.used_gone)} used here), "
        f"{len(c.globals_gone)} global types gone, {len(c.names)} used names changed"
        for c in facts.packages
    )
