"""Usage map (D-58): every place the project uses the upgraded package, and the code one step away.

The work order (D-30) starts from compile errors and guide sections. A break the compiler cannot
see, in a package without a guide, left it empty: chokidar 5 compiles, and only the tests show that
glob patterns stopped working (practice run on warden-eval-inisync, 2026-12-22, which gave up
without an edit). The places to look at are still known exactly: the project's own TypeScript
resolves which names come from the package.

`USAGE` runs in the sandbox and follows the links between names, not text: the imports, each use,
the values passed to it (`patternToWatch` in `chokidar.watch(patternToWatch)`), and one step out
from what holds the result (`watcher`, or the callers of the function it sits in). It is a small
code graph built per job from the job's commit, so there is nothing to store or keep current. The
map goes into the brief, which is never summarised away. Deterministic; no model involved.
"""

from dataclasses import dataclass, field

from pydantic import BaseModel

from warden.upgrade.imports import TS_LOADER

USAGE_CHARS = 6_000  # of code in the brief, which is sent with every request
MAX_ALSO = 20  # places named without their code once the budget is used
MAX_LINE_CHARS = 200

# Run as `node <script> <packages.json>` in the repo. Names are resolved by symbol, so a local
# variable that happens to share a name with an import does not count.
USAGE = (
    r"""
const fs = require("fs"), path = require("path");
"""
    + TS_LOADER
    + r"""
const ts = loadTs();
const packages = JSON.parse(process.argv[2] || "[]").map((p) =>
  p.startsWith("@types/") ? p.slice(7).replace(/^(.+)__/, "@$1/") : p);
const CONFIG = new RegExp("^(package\\.json|tsconfig.*\\.json|\\.(babelrc|mocharc|swcrc).*|" +
  "(jest|vitest|vite|babel|webpack|rollup|tsup|esbuild)\\.(config|setup)\\..+)$");
const configs = fs.readdirSync(".").filter((f) => CONFIG.test(f)).sort();
const used = new Map();  // "path name" -> [import path, exported name]
const done = (analysed, sites, code, sizes) => {
  const names = [...used.values()];
  process.stdout.write(JSON.stringify({ analysed, sites, code, sizes, configs, names }));
};

if (!ts) done(false, [], {}, {}); else {
const DIRS = "tests?|__tests__|__mocks__|node_modules|dist|build|coverage";
const TEST = new RegExp("(^|/)(" + DIRS + ")/|[.](test|spec)[.]|[.]d[.][cm]?ts$");
const rel = (f) => path.relative(".", f).split(path.sep).join("/");
const own = (f) => !rel(f).startsWith("..") && !TEST.test(rel(f));
const root = process.cwd();  // absolute: TypeScript 4 finds no files under a relative root
let options = {}, files = [];
if (ts.sys.fileExists("tsconfig.json")) {
  const raw = ts.readConfigFile("tsconfig.json", ts.sys.readFile).config || {};
  const cfg = ts.parseJsonConfigFileContent(raw, ts.sys, root);
  options = cfg.options;
  files = cfg.fileNames.filter(own);
}
if (!files.length) {  // no tsconfig, or one that only points at others
  const kinds = [".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs"];
  files = ts.sys.readDirectory(root, kinds, ["node_modules", "dist", "build", "coverage"]);
  files = files.filter(own).slice(0, 2000);
}
const prog = ts.createProgram(files, Object.assign({}, options,
  { allowJs: true, checkJs: false, noEmit: true, skipLibCheck: true }));
const checker = prog.getTypeChecker();
const sources = prog.getSourceFiles().filter((s) => own(s.fileName));

const fromPackage = (spec) => packages.some((p) => spec === p || spec.startsWith(p + "/"));
const lineOf = (sf, pos) => sf.getLineAndCharacterOfPosition(pos).line + 1;
const span = (n) => {
  const sf = n.getSourceFile();
  return [lineOf(sf, n.getStart()), lineOf(sf, n.getEnd())];
};
// the lines to show for a node: its statement, or the largest part of it that stays short
function around(node) {
  let n = node;
  while (n.parent && !ts.isSourceFile(n.parent) && !ts.isBlock(n.parent) &&
         !ts.isModuleBlock(n.parent) && !ts.isClassLike(n.parent)) {
    const [a, b] = span(n.parent);
    if (b - a >= 8) break;
    n = n.parent;
  }
  return span(n);
}

const names = new Map();  // identifier text -> nodes, over the project's own files
const bindings = [];  // names the package's imports bring in
const whole = new Map();  // of these, the ones that stand for a whole module
const use = (spec, name) => used.set(spec + " " + name, [spec, name]);
const sites = [], placed = new Set();
function add(kind, node, name, via) {
  const sf = node.getSourceFile(), file = rel(sf.fileName);
  const [start, end] = around(node), at = lineOf(sf, node.getStart());
  const key = kind + file + ":" + at + ":" + name;
  if (placed.has(key) || sites.length >= 300) return;
  placed.add(key);
  sites.push({ file, line: at, start, end, kind, name, via });
}
const bind = (name) => {
  if (ts.isIdentifier(name)) bindings.push(name);
  else for (const e of name.elements) if (e.name) bind(e.name);
};
function visit(node) {
  if (ts.isIdentifier(node)) {
    if (!names.has(node.text)) names.set(node.text, []);
    names.get(node.text).push(node);
  }
  if ((ts.isImportDeclaration(node) || ts.isExportDeclaration(node)) && node.moduleSpecifier &&
      fromPackage(node.moduleSpecifier.text)) {
    add("import", node, node.moduleSpecifier.text, "");
    const c = node.importClause;
    const spec = node.moduleSpecifier.text;
    if (c && c.name) {
      bind(c.name);
      whole.set(c.name, spec);
    }
    if (c && c.namedBindings) {
      if (ts.isNamespaceImport(c.namedBindings)) {
        bind(c.namedBindings.name);
        whole.set(c.namedBindings.name, spec);
      } else for (const e of c.namedBindings.elements) {
        bind(e.name);
        use(spec, (e.propertyName || e.name).text);
      }
    }
  } else if (ts.isImportEqualsDeclaration(node) &&
      ts.isExternalModuleReference(node.moduleReference) &&
      fromPackage(node.moduleReference.expression.text || "")) {
    add("import", node, node.moduleReference.expression.text, "");
    bind(node.name);
  } else if (ts.isCallExpression(node) && node.arguments.length === 1 &&
      ts.isStringLiteralLike(node.arguments[0]) && fromPackage(node.arguments[0].text) &&
      (node.expression.kind === ts.SyntaxKind.ImportKeyword ||
       (ts.isIdentifier(node.expression) && node.expression.text === "require"))) {
    add("import", node, node.arguments[0].text, "");
    let p = node.parent;
    while (p && (ts.isAwaitExpression(p) || ts.isParenthesizedExpression(p))) p = p.parent;
    if (p && ts.isVariableDeclaration(p)) bind(p.name);
  } else if (ts.isImportTypeNode(node) && ts.isLiteralTypeNode(node.argument) &&
      fromPackage(node.argument.literal.text || "")) {
    add("use", node, node.argument.literal.text, "");
  }
  ts.forEachChild(node, visit);
}
sources.forEach(visit);

const plain = (s) => (s ? checker.getExportSymbolOfSymbol(s) : s);
function symbolOf(id) {
  const p = id.parent;
  if (ts.isShorthandPropertyAssignment(p)) return checker.getShorthandAssignmentValueSymbol(p);
  if (ts.isExportSpecifier(p)) return checker.getExportSpecifierLocalTargetSymbol(p);
  return checker.getSymbolAtLocation(id);
}
const target = (s) => (s && s.flags & ts.SymbolFlags.Alias ? checker.getAliasedSymbol(s) : s);
const inImport = (id) => {
  let p = id.parent;
  while (p && !ts.isStatement(p)) p = p.parent;
  return !!p && (ts.isImportDeclaration(p) || ts.isImportEqualsDeclaration(p));
};

// A name the new version removed, or kept only as a type, has no symbol where it is used as a value
// (`new Resource()` when Resource became an interface): those are the broken places, so a name in
// the importing file that resolves to nothing counts, unless it is a property or a key.
const isKey = (id) => (ts.isPropertyAccessExpression(id.parent) && id.parent.name === id) ||
  (ts.isPropertyAssignment(id.parent) && id.parent.name === id) || ts.isJsxAttribute(id.parent);
const isUse = (id, b, symbol) => {
  if (id === b || inImport(id)) return false;
  const s = symbolOf(id);
  return s === symbol || (!s && id.getSourceFile() === b.getSourceFile() && !isKey(id));
};

// what holds a use: the variable, parameter or field it is stored in, else the function around it
function holder(node) {
  for (let p = node.parent; p && !ts.isSourceFile(p); p = p.parent) {
    if (ts.isVariableDeclaration(p) || ts.isParameter(p) || ts.isPropertyDeclaration(p) ||
        ts.isPropertySignature(p) || ts.isFunctionDeclaration(p) || ts.isMethodDeclaration(p) ||
        ts.isClassDeclaration(p) || ts.isInterfaceDeclaration(p) || ts.isTypeAliasDeclaration(p))
      return p.name && ts.isIdentifier(p.name) ? p.name : null;
  }
  return null;
}
// identifiers a call passes in; the bodies of callbacks are not inputs
function inputs(node, out) {
  if (ts.isFunctionLike(node)) return;
  if (ts.isPropertyAccessExpression(node)) return inputs(node.expression, out);
  if (ts.isPropertyAssignment(node)) return inputs(node.initializer, out);
  if (ts.isIdentifier(node)) out.push(node);
  ts.forEachChild(node, (c) => inputs(c, out));
}

const held = new Set();
for (const b of bindings) {
  const symbol = checker.getSymbolAtLocation(b);
  if (!symbol) continue;
  for (const id of names.get(b.text) || []) {
    if (!isUse(id, b, symbol)) continue;
    add("use", id, b.text, "");
    const outer = id.parent;
    if (whole.has(b) && ts.isPropertyAccessExpression(outer) && outer.expression === id)
      use(whole.get(b), outer.name.text);
    if (whole.has(b) && ts.isQualifiedName(outer) && outer.left === id)
      use(whole.get(b), outer.right.text);
    let e = id;
    while (e.parent && ts.isPropertyAccessExpression(e.parent) && e.parent.expression === e)
      e = e.parent;
    const call = e.parent;
    if (call && (ts.isCallExpression(call) || ts.isNewExpression(call)) && call.expression === e) {
      const found = [];
      (call.arguments || []).forEach((a) => inputs(a, found));
      for (const i of found) {
        const s = target(symbolOf(i));
        for (const d of (s && s.declarations) || []) {
          if (!own(d.getSourceFile().fileName) || ts.isParameter(d)) continue;
          add("input", d, i.text, e.getText().slice(0, 60));
        }
      }
    }
    const h = holder(id);
    if (h && !held.has(h)) held.add(h);
  }
}
for (const h of held) {
  const symbol = plain(checker.getSymbolAtLocation(h));
  if (!symbol) continue;
  let n = 0;
  const [from, to] = [h.parent.getStart(), h.parent.getEnd()];
  const inside = (id) => ts.isClassDeclaration(h.parent) &&  // a class naming itself says nothing
    id.getSourceFile() === h.getSourceFile() && id.pos >= from && id.end <= to;
  for (const id of names.get(h.text) || []) {
    if (id === h || inImport(id) || inside(id) || n >= 25) continue;
    if (plain(target(symbolOf(id))) !== symbol) continue;
    add("result", id, h.text, "");
    n++;
  }
}

const code = {}, sizes = {};
for (const s of sites) {
  const sf = sources.find((x) => rel(x.fileName) === s.file);
  if (!sf) continue;
  const lines = sf.text.split(/\r?\n/);
  sizes[s.file] = lines.length;
  code[s.file] = code[s.file] || {};
  const pad = s.kind === "import" ? 0 : 1;
  for (let k = Math.max(1, s.start - pad); k <= Math.min(lines.length, s.end + pad); k++)
    code[s.file][k] = lines[k - 1].slice(0, 400);
}
done(sources.length > 0, sites, code, sizes);
}
"""
)

# How much a place says about the upgrade: its code is shown in this order until the budget is used
_ORDER = {"use": 0, "input": 1, "result": 2, "import": 3}


class Site(BaseModel):
    file: str
    line: int
    start: int  # the lines worth showing for it, inclusive
    end: int
    kind: str  # "import", "use", "input" (a value passed to a use) or "result" (one step out)
    name: str
    via: str = ""  # for an input: the call it goes into


class UsageFacts(BaseModel):
    analysed: bool = False  # False: no usable TypeScript or no files, so an empty list says nothing
    sites: list[Site] = []
    code: dict[str, dict[int, str]] = {}  # file -> line number -> text
    sizes: dict[str, int] = {}  # file -> number of lines
    configs: list[str] = []  # build and test configuration files at the repo root
    names: list[tuple[str, str]] = []  # (import path, exported name) the project uses


@dataclass
class _Shown:
    lines: set[int] = field(default_factory=set[int])
    sites: list[Site] = field(default_factory=list[Site])


def parse_usage(text: str) -> UsageFacts:
    """The script's JSON (sandbox output: validated like any external input)."""
    return UsageFacts.model_validate_json(text)


def _why(sites: list[Site]) -> list[str]:
    """One line per name: which lines of the file matter, and how they relate to the package."""
    groups: dict[tuple[int, str, str], list[int]] = {}
    for s in sites:
        if s.kind != "import":
            groups.setdefault((_ORDER.get(s.kind, 9), s.name, s.via), []).append(s.line)
    out: list[str] = []
    for (order, name, via), lines in sorted(groups.items()):
        where = ", ".join(str(n) for n in sorted(set(lines)))
        label = "line" if len(set(lines)) == 1 else "lines"
        if order == _ORDER["use"]:
            out.append(f"  {label} {where}: uses {name}")
        elif order == _ORDER["input"]:
            out.append(f"  {label} {where}: {name}, passed to {via}")
        else:
            out.append(f"  {label} {where}: {name}, which holds or calls it")
    return out


def render_usage(facts: UsageFacts, packages: list[str], budget: int = USAGE_CHARS) -> str:
    """The brief's usage section; "" when the code could not be analysed."""
    if not facts.analysed:
        return ""
    what = ", ".join(packages)
    configs = (
        "\nBuild and test configuration (a break can be here instead): " + ", ".join(facts.configs)
        if facts.configs
        else ""
    )
    if not facts.sites:
        return (
            f"No source file of this project imports {what} directly (tests not counted).{configs}"
        )

    shown: dict[str, _Shown] = {}
    left: list[Site] = []
    used = 0
    for s in sorted(facts.sites, key=lambda s: (_ORDER.get(s.kind, 9), s.file, s.line)):
        code = facts.code.get(s.file, {})
        pad = 0 if s.kind == "import" else 1
        want = {n for n in range(s.start - pad, s.end + pad + 1) if n in code}
        have = shown.get(s.file, _Shown())
        cost = sum(len(code[n][:MAX_LINE_CHARS]) + 8 for n in want - have.lines)
        if used + cost > budget:
            left.append(s)
            continue
        used += cost
        have.lines |= want
        have.sites.append(s)
        shown[s.file] = have

    out = [
        f"Where this project uses {what} (Warden followed the names with the TypeScript compiler; "
        "tests not counted). Start here. The numbers before | are line numbers: leave them out of "
        "old_text. They are from the start of the job, so after an edit read the lines again "
        "(read_file with start_line and end_line)."
    ]
    for path, part in shown.items():
        code = facts.code[path]
        out.append(f"\n{path} ({facts.sizes.get(path, 0)} lines)")
        out.extend(_why(part.sites))
        previous = 0
        for n in sorted(part.lines):
            if previous and n > previous + 1:
                out.append("      ...")
            out.append(f"{n:>5}| {code[n][:MAX_LINE_CHARS]}")
            previous = n
    if left:
        places = list(dict.fromkeys(f"{s.file}:{s.line}" for s in left))
        more = f" and {len(places) - MAX_ALSO} more" if len(places) > MAX_ALSO else ""
        out.append("\nAlso, not shown for space: " + ", ".join(places[:MAX_ALSO]) + more)
    return "\n".join(out) + configs


def used_names(facts: UsageFacts) -> dict[str, list[str]]:
    """{import path: exported names the project uses from it}, for comparing how the old and the
    new version declare them (D-59)."""
    out: dict[str, set[str]] = {}
    for spec, name in facts.names:
        out.setdefault(spec, set()).add(name)
    return {spec: sorted(names) for spec, names in sorted(out.items())}


def summary(facts: UsageFacts) -> str:
    """The timeline's one line about the map."""
    if not facts.analysed:
        return "skipped: the code could not be analysed"
    count = {k: sum(s.kind == k for s in facts.sites) for k in _ORDER}
    return (
        f"{count['use']} uses in {len({s.file for s in facts.sites if s.kind == 'use'})} files, "
        f"{count['input']} values passed in, {count['result']} places one step out, "
        f"{count['import']} imports"
    )
