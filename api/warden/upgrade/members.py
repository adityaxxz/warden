"""Names the new types really have (D-53), for errors the compiler cannot explain in full.

After a major upgrade, options and methods get renamed (`comment` became `body`, a search method got
a new name). The compiler says the old name is missing but truncates the type with `...`, so the
agent never sees what it can write instead, and an agent has no IDE autocompletion. `MEMBERS` asks
the project's own TypeScript, at each such error, for the real properties of the type (closest
first), and for a name that no longer exists, for the upgraded packages' exports that share a word
with it (`Version3Client` -> `CloudClient`, `createCloudClient`).

It runs in the sandbox after a failing compile in run_tests (Warden arm only); its lines are
appended to the run_tests report. Deterministic and read-only: no model involved.
"""

from pydantic import BaseModel

from warden.upgrade.imports import TS_LOADER

MAX_HINTS = 10
MAX_NAMES = 12

# TS2339/2551 missing property (did you mean), TS2353/2561 unknown key in an object literal,
# TS2304 cannot find name, TS2305/2724 module has no exported member.
HINT_CODES = ("TS2339", "TS2551", "TS2353", "TS2561", "TS2304", "TS2305", "TS2724")

# Run as `node <script> <packages.json>` in the repo.
MEMBERS = (
    r"""
const fs = require("fs"), path = require("path");
"""
    + TS_LOADER
    + r"""
const ts = loadTs();
if (!ts) { process.stdout.write("[]"); process.exit(0); }
const packages = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
const cfgPath = ts.findConfigFile(".", ts.sys.fileExists, "tsconfig.json");
if (!cfgPath) { process.stdout.write("[]"); process.exit(0); }
const raw = ts.readConfigFile(cfgPath, ts.sys.readFile).config || {};
const cfg = ts.parseJsonConfigFileContent(raw, ts.sys, path.dirname(cfgPath));
const prog = ts.createProgram(cfg.fileNames, cfg.options);
const checker = prog.getTypeChecker();
const MEMBER = new Set([2339, 2551, 2353, 2561]), NAME = new Set([2304, 2305, 2724]);
const WORD = /[A-Z]?[a-z]+|[A-Z]+(?![a-z])|\d+/g;
const words = (s) => (s.match(WORD) || []).map((w) => w.toLowerCase());
function deepest(node, pos) {
  let found = node;
  ts.forEachChild(node, (c) => {
    if (c.getStart() <= pos && pos < c.getEnd()) found = deepest(c, pos);
  });
  return found;
}
function propsOf(type) {
  const types = type.isUnion() ? type.types : [type];
  const names = types.flatMap((t) => checker.getApparentType(t).getProperties().map((p) => p.name));
  return [...new Set(names)].filter((n) => !n.startsWith("__") && !n.startsWith("#"));
}
function rank(missing, names) {
  const mine = new Set(words(missing)), low = missing.toLowerCase();
  const last = words(missing).pop();  // the kind of thing: Client, Builder, Embed
  const score = (n) => {
    const own = words(n);
    const shared = own.filter((w) => mine.has(w)).length;
    const l = n.toLowerCase();
    // a name that extends the old one (del -> delete) counts; a shorter prefix (Version) does not
    return 2 * shared + (own.includes(last) ? 2 : 0) + (l !== low && l.startsWith(low) ? 1 : 0);
  };
  const scored = names.map((n) => [n, score(n)]).filter(([, s]) => s > 0);
  scored.sort((a, b) => b[1] - a[1] || a[0].length - b[0].length);
  return scored.map(([n]) => n);
}
let exportsCache = null;
function packageExports() {
  if (exportsCache) return exportsCache;
  const lines = [], specs = [];
  for (const pkg of packages) {
    let meta;
    const file = path.join("node_modules", pkg, "package.json");
    try { meta = JSON.parse(fs.readFileSync(file, "utf8")); } catch (e) { continue; }
    const ex = meta.exports;
    const sub = ex && typeof ex === "object" && !Array.isArray(ex) ? Object.keys(ex) : [];
    const keys = sub.some((k) => k.startsWith("."))
      ? sub.filter((k) => k.startsWith(".") && !k.includes("*") && !k.endsWith(".json")) : ["."];
    for (const k of keys) {
      const spec = k === "." ? pkg : pkg + "/" + k.slice(2);
      lines.push("import * as m" + specs.length + " from " + JSON.stringify(spec) + ";");
      specs.push(spec);
    }
  }
  const out = new Map();
  if (specs.length) {
    const file = path.resolve("node_modules", ".warden-members.ts");
    fs.writeFileSync(file, lines.join("\n"));
    try {
      const bundler = ts.ModuleResolutionKind.Bundler;
      const p = ts.createProgram([file], {
        module: bundler ? ts.ModuleKind.ESNext : ts.ModuleKind.NodeNext,
        moduleResolution: bundler || ts.ModuleResolutionKind.NodeNext,
        noEmit: true, skipLibCheck: true, types: [],
      });
      const c = p.getTypeChecker();
      p.getSourceFile(file).statements.forEach((st, i) => {
        const sym = st.moduleSpecifier && c.getSymbolAtLocation(st.moduleSpecifier);
        if (!sym) return;
        for (const s of c.getExportsOfModule(sym)) {
          if (!out.has(s.name)) out.set(s.name, []);
          out.get(s.name).push(specs[i]);
        }
      });
    } finally { fs.unlinkSync(file); }
  }
  return (exportsCache = out);
}
const hints = [], seen = new Set();
for (const d of ts.getPreEmitDiagnostics(prog)) {
  if (!d.file || d.file.fileName.includes("node_modules")) continue;
  if (!MEMBER.has(d.code) && !NAME.has(d.code)) continue;
  const node = deepest(d.file, d.start);
  const missing = node.getText();
  const line = d.file.getLineAndCharacterOfPosition(d.start).line + 1;
  const file = path.relative(".", d.file.fileName).split(path.sep).join("/");
  const key = d.code + ":" + missing;
  if (seen.has(key)) continue;
  seen.add(key);
  if (MEMBER.has(d.code)) {
    let owner;
    if (ts.isPropertyAccessExpression(node.parent) && node.parent.name === node) {
      owner = checker.getTypeAtLocation(node.parent.expression);
    } else {
      let lit = node.parent;
      while (lit && !ts.isObjectLiteralExpression(lit)) lit = lit.parent;
      if (lit) owner = checker.getContextualType(lit);
    }
    if (!owner) continue;
    const names = propsOf(owner);
    if (!names.length) continue;
    hints.push({ file, line, code: "TS" + d.code, missing, kind: "member",
      closest: rank(missing, names), names, total: names.length });
  } else {
    const all = packageExports();
    const closest = rank(missing, [...all.keys()]).slice(0, 8);
    if (!closest.length) continue;
    hints.push({ file, line, code: "TS" + d.code, missing, kind: "name",
      closest: closest.map((n) => n + " (" + all.get(n).slice(0, 2).join(", ") + ")"),
      names: [], total: closest.length });
  }
}
process.stdout.write(JSON.stringify(hints));
"""
)


class MemberHint(BaseModel):
    file: str
    line: int
    code: str
    missing: str
    kind: str  # "member" or "name"
    closest: list[str] = []
    names: list[str] = []
    total: int = 0


class _Hints(BaseModel):
    hints: list[MemberHint]


def parse_hints(text: str) -> list[MemberHint]:
    """The script's JSON (sandbox output: validated like any external input)."""
    return _Hints.model_validate_json('{"hints": ' + (text.strip() or "[]") + "}").hints


def wanted(report: str) -> bool:
    """Whether a run_tests report has an error these hints can explain."""
    return any(code in report for code in HINT_CODES)


def render_hints(hints: list[MemberHint]) -> str:
    """Lines appended to a failing run_tests report; "" when there is nothing to add."""
    lines: list[str] = []
    for h in hints[:MAX_HINTS]:
        where = f"{h.file}:{h.line} '{h.missing}'"
        if h.kind == "name":
            lines.append(
                f"- {where} no longer exists. Exports sharing a word: {', '.join(h.closest)}"
            )
        elif h.closest:
            more = f" ({h.total} in all)" if h.total > len(h.closest[:5]) else ""
            lines.append(f"- {where}: closest names on that type: {', '.join(h.closest[:5])}{more}")
        else:
            shown = h.names[:MAX_NAMES]
            more = f" ... ({h.total} in all)" if h.total > len(shown) else ""
            lines.append(f"- {where}: that type has: {', '.join(shown)}{more}")
    if not lines:
        return ""
    return (
        "\n\nWarden: names the new types really have (from the project's TypeScript; the "
        "compiler shortens long types with ...):\n" + "\n".join(lines)
    )
