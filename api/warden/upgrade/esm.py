"""Jest and packages that became ES modules only (D-65).

Jest loads packages the CommonJS way. A package without a CommonJS build then fails with "Cannot
find module" or "Cannot use import statement outside a module", and fixing one only shows the next:
its own dependencies are often ES modules too. Six live runs and two models tried variants of the
configuration and none loaded the whole chain. The change is mechanical and the same for every such
package, so Warden makes it: a resolver that falls back to a package's `import` entry when it has
none for require(), and a transform that turns exactly the packages of that chain into CommonJS.

`SETUP` runs in the sandbox and only proposes files; `SandboxBackend` writes them, reruns the tests
and puts everything back when the packages still do not load. Nothing here knows a package or a
project. Checked by hand on public projects chosen by a fixed rule (docs/DECISIONS.md, D-65).
"""

import re

from pydantic import BaseModel

from warden.tools.shell import Bounded

RESOLVER_FILE = "jest-esm-resolver.cjs"
TRANSFORM_FILE = "jest-esm-transform.cjs"

RESOLVER = """\
/* eslint-disable */
// Packages that ship only an ES module have no entry for require(): use their import entry then.
module.exports = (request, options) => {
  try {
    return options.defaultResolver(request, options);
  } catch (error) {
    try {
      return options.defaultResolver(request, {
        ...options,
        conditions: [...(options.conditions || []), 'import'],
      });
    } catch (second) {
      throw error;
    }
  }
};
"""

TRANSFORM = r"""/* eslint-disable */
// Turns the ES-module packages that transformIgnorePatterns lets in into CommonJS.
const crypto = require('crypto');
const ts = require('typescript');

const META =
  "({ url: require('url').pathToFileURL(__filename).href, " +
  'filename: __filename, dirname: __dirname })';
const compilerOptions = {
  module: ts.ModuleKind.CommonJS,
  target: ts.ScriptTarget.ES2022,
  esModuleInterop: true,
  allowJs: true,
};

module.exports = {
  getCacheKey: (source, filename) =>
    crypto.createHash('sha1').update(ts.version).update(filename).update(source).digest('hex'),
  process: (source, filename) => ({
    code: ts.transpileModule(source.replace(/\bimport\.meta\b/g, META), {
      compilerOptions,
      fileName: filename.replace(/\.mjs$/, '.js'),
    }).outputText,
  }),
};
"""

# Run as `node <script> '{"packages": [...]}'` in the repo. Prints {files, packages, engines,
# reason, lines}: `files` when it could work out the whole change, else why not.
SETUP = r"""
const fs = require("fs"), path = require("path"), cp = require("child_process");
const root = process.cwd(), input = JSON.parse(process.argv[2]);
const say = (o) => { process.stdout.write(JSON.stringify(o)); process.exit(0); };
const read = (f) => { try { return fs.readFileSync(f, "utf8"); } catch { return null; } };
const own = JSON.parse(read("package.json"));
const engines = (own.engines || {}).node || "";

function find(from, name) {
  for (let d = from; ; d = path.dirname(d)) {
    const p = path.join(d, "node_modules", name);
    if (fs.existsSync(path.join(p, "package.json"))) return fs.realpathSync(p);
    if (path.dirname(d) === d) return null;
  }
}
function forRequire(e) {
  if (typeof e === "string") return e;
  if (Array.isArray(e)) return e.map(forRequire).find(Boolean) || null;
  for (const k of Object.keys(e || {}))
    if (["require", "node", "default", "module-sync"].includes(k)) {
      const r = forRequire(e[k]);
      if (r) return r;
    }
  return null;
}
function esmOnly(m) {
  const ex = m.exports;
  const paths = ex && typeof ex === "object" && !Array.isArray(ex) &&
    Object.keys(ex).some((k) => k.startsWith("."));
  const main = ex == null ? m.main || "index.js" : forRequire(paths ? ex["."] : ex);
  return !main || main.endsWith(".mjs") || (m.type === "module" && !main.endsWith(".cjs"));
}
const seen = new Set(), chain = new Set(), todo = input.packages.map((n) => [n, root]);
while (todo.length) {
  const [name, from] = todo.pop(), p = find(from, name);
  if (!p || seen.has(p)) continue;
  seen.add(p);
  const m = JSON.parse(read(path.join(p, "package.json")));
  if (esmOnly(m)) chain.add(name);
  for (const d of Object.keys({ ...m.dependencies, ...m.peerDependencies })) todo.push([d, p]);
}
const packages = [...chain].sort();
if (!packages.length) say({ packages, engines, reason: "no ES-module-only package in the chain" });

let ts;
try { ts = require(require.resolve("typescript", { paths: [root] })); } catch {}
if (!ts || !ts.transpileModule)
  say({ packages, engines, reason: "the project has no usable TypeScript" });

const shown = cp.spawnSync("npx", ["--no-install", "jest", "--showConfig"], { encoding: "utf8" });
let configs = [];
try { configs = JSON.parse(shown.stdout.slice(shown.stdout.indexOf("{"))).configs; } catch {}
if (configs.length !== 1)
  say({ packages, engines, reason: "Jest runs several projects, or its settings are unreadable" });
const cfg = configs[0];
const up = path.relative(cfg.rootDir, root).split(path.sep).join("/");
const at = (f) => "<rootDir>/" + (up ? up + "/" : "") + f;
const KEY = "/node_modules/.+\\.m?js$";
const ours = { resolver: at(input.resolver), transform: at(input.transform),
  // pnpm keeps packages in node_modules/.pnpm/<name>/node_modules/<name>
  ignore: "/node_modules/(?!(\\.pnpm|" + packages.join("|") + ")/)" };
// Jest skips a file when any pattern matches, so packages the project already lets through must
// stay in the same pattern: "node_modules/ not followed by ours, nor by theirs".
const theirs = [], kept = [], odd = [];
for (const p of cfg.transformIgnorePatterns || []) {
  const q = p.split(cfg.rootDir).join("").split(root).join("");  // <rootDir>, already expanded
  if (p.startsWith("\\.pnp") || /^[\\/]*node_modules[\\/]*$/.test(q)) continue;  // the defaults
  const m = /^[\\/]*node_modules[\\/]*(\(\?!.*)$/.exec(q);
  (m ? theirs : p.includes("node_modules") ? odd : kept).push(m ? m[1] : p);
}
const ignore = [ours.ignore + theirs.join(""), ...kept];
const lines = [`resolver: ${JSON.stringify(ours.resolver)}`,
  `transform: first ${JSON.stringify(KEY)}: ${JSON.stringify(ours.transform)}, then the ` +
    "entries it has now",
  `transformIgnorePatterns: ${JSON.stringify(ignore)}`];
const no = (reason) => say({ packages, engines, reason, lines });
if (cfg.resolver) no("the project has its own Jest resolver");
if (odd.length || theirs.length > 1)
  no("Warden cannot extend its transformIgnorePatterns: " + [...odd, ...theirs].join(" and "));
if (/--config|\s-c\s/.test((own.scripts || {}).test || ""))
  no("the test script names its own Jest configuration");

const DEFAULT = { "\\.[jt]sx?$": "babel-jest" };  // what Jest does without a transform or a preset
if (own.jest) {
  const j = own.jest;
  const had = j.transform || (j.preset ? {} : DEFAULT);
  j.resolver = ours.resolver;
  j.transform = { [KEY]: ours.transform, ...had };
  j.transformIgnorePatterns = ignore;
  const indent = (read("package.json").match(/^[ \t]+(?=")/m) || ["  "])[0];
  say({ packages, engines, files: { "package.json": JSON.stringify(own, null, indent) + "\n" } });
}
const file = ["js", "ts", "mjs", "cjs", "mts", "cts"].map((e) => "jest.config." + e)
  .find((f) => fs.existsSync(f));
if (!file) no("its Jest configuration file was not found");
const text = read(file);
const sf = ts.createSourceFile(file, text, ts.ScriptTarget.Latest, true);
const bare = (e) => {
  while (e && (ts.isAsExpression(e) || ts.isParenthesizedExpression(e) ||
               ts.isSatisfiesExpression?.(e))) e = e.expression;
  return e;
};
const vars = new Map();
let root0 = null;
for (const s of sf.statements) {
  if (ts.isVariableStatement(s))
    for (const d of s.declarationList.declarations)
      if (ts.isIdentifier(d.name) && d.initializer) vars.set(d.name.text, bare(d.initializer));
  if (ts.isExportAssignment(s)) root0 = bare(s.expression);
  if (ts.isExpressionStatement(s) && ts.isBinaryExpression(s.expression) &&
      s.expression.left.getText(sf) === "module.exports") root0 = bare(s.expression.right);
}
if (root0 && ts.isIdentifier(root0)) root0 = vars.get(root0.text);
if (!root0 || !ts.isObjectLiteralExpression(root0))
  no(`the configuration in ${file} is not a plain object`);
const nameOf = (p) => p.name && (p.name.text ?? p.name.getText(sf));
const prop = (n) => root0.properties.find((p) => nameOf(p) === n);
const spread = root0.properties.some((p) => ts.isSpreadAssignment(p));
const q = (s) => "'" + s.replace(/\\/g, "\\\\").replace(/'/g, "\\'") + "'";
const entry = `${q(KEY)}: ${q(ours.transform)},`;
const edits = [], add = [`resolver: ${q(ours.resolver)},`];
const tr = prop("transform"), ig = prop("transformIgnorePatterns");
if (tr && !ts.isPropertyAssignment(tr))
  no(`the transform in ${file} is not written as a plain value`);
if (tr) {
  const v = bare(tr.initializer), start = v.getStart(sf) + 1;
  if (ts.isObjectLiteralExpression(v)) edits.push([start, start, `\n    ${entry}`]);
  else edits.push([v.getStart(sf), v.getEnd(), `{\n    ${entry}\n    ...${v.getText(sf)},\n  }`]);
} else if (spread) no(`${file} spreads another configuration, which may set the transform`);
else if (prop("preset")) add.push(`transform: {\n    ${entry}\n  },`);
else add.push(`transform: {\n    ${entry}\n    ${q("\\.[jt]sx?$")}: 'babel-jest',\n  },`);
const list = `[${ignore.map(q).join(", ")}]`;
if (ig && ts.isPropertyAssignment(ig))
  edits.push([ig.initializer.getStart(sf), ig.initializer.getEnd(), list]);
else add.push(`transformIgnorePatterns: ${list},`);
const last = root0.properties[root0.properties.length - 1];
const end = last ? last.getEnd() : root0.getStart(sf) + 1;
const comma = last && !root0.properties.hasTrailingComma ? "," : "";
const after = root0.properties.hasTrailingComma ? text.indexOf(",", end) + 1 : end;
edits.push([after, after, `${comma}\n  ${add.join("\n  ")}`]);
let out = text;
for (const [a, b, s] of edits.sort((x, y) => y[0] - x[0])) out = out.slice(0, a) + s + out.slice(b);
say({ packages, engines, files: { [file]: out } });
"""

# How Jest reports that it met a package it cannot load the CommonJS way
_JEST = re.compile(r"\bjest\b|Test Suites:", re.IGNORECASE)
_LOAD_ERROR = re.compile(
    r"Cannot find module '(?P<a>[^'./][^']*)'|"
    r"Cannot use import statement outside a module|Unexpected token 'export'|"
    r"Cannot use 'import\.meta' outside a module|Must use import to load ES Module"
)


def cannot_load(output: str) -> bool:
    """Whether a Jest run failed because a package could not be loaded."""
    return bool(_JEST.search(output) and _LOAD_ERROR.search(output))


_NOT_FOUND = re.compile(r"Cannot find module '([^']+)'")
_NOT_PARSED = re.compile(r"^\s*\S*node_modules/(\S+?):\d+$", re.MULTILINE)


def chain_errors(output: str, packages: list[str]) -> set[str]:
    """What of these packages could not be loaded: the module that was not found, or the file that
    could not be parsed. The setup helped when none of the first run's are left; a new one (an
    import path the new version dropped) is the next problem, not a reason to undo it."""
    if not cannot_load(output):
        return set()
    found = {*_NOT_FOUND.findall(output), *_NOT_PARSED.findall(output)}
    return {f for f in found if any(f == p or f.startswith(p + "/") for p in packages)}


class EsmSetup(BaseModel):
    packages: list[str] = []
    engines: str = ""  # the project's own engines.node
    files: dict[str, str] = {}
    reason: str = ""  # why Warden could not make the change itself
    lines: list[str] = []  # then: the settings to add


def parse_setup(text: str) -> EsmSetup:
    """The script's JSON (sandbox output: validated like any external input)."""
    return EsmSetup.model_validate_json(text)


def _names(packages: list[str]) -> str:
    more = f" and {len(packages) - 8} more" if len(packages) > 8 else ""
    return ", ".join(packages[:8]) + more


RUNTIME = (
    "The project's own code now loads them with require(), which needs Node 20.19, 22.12 or newer "
    "where it runs"
)


def applied_note(setup: EsmSetup) -> str:
    """For the agent, after the change worked."""
    engines = f' (its package.json says "{setup.engines}")' if setup.engines else ""
    return (
        f"\nWarden: Jest could not load {_names(setup.packages)}: ES modules only. Warden set Jest "
        f"up for them ({RESOLVER_FILE}, {TRANSFORM_FILE} and the Jest configuration in "
        f"{', '.join(setup.files)}) and ran the tests again: this report is from after that. Keep "
        f"these files; the change is pushed with your fix. {RUNTIME}{engines}."
    )


def advice_note(setup: EsmSetup) -> str:
    """For the agent, when Warden found the packages and could not edit the configuration."""
    lines = "\n".join(f"  {ln}" for ln in setup.lines)
    return (
        f"\nWarden: Jest cannot load {_names(setup.packages)}: ES modules only. All of them have "
        "to be handled together, or fixing one only shows the next. Warden did not change the "
        f"configuration itself ({setup.reason}). Create these two files beside package.json:\n"
        f"--- {RESOLVER_FILE}\n{RESOLVER}--- {TRANSFORM_FILE}\n{TRANSFORM}"
        f"and set in the Jest configuration:\n{lines}\n{RUNTIME}."
    )


# --- where the project runs ---------------------------------------------------------------------
# The setup converts the packages for the tests only. The project itself loads them with require(),
# which crashes on Node 18 and older, so passing tests alone would hide that.

_LOW = re.compile(r"(?<![\w.])(?P<op><=?|>=?|\^|~)?\s*v?(?P<major>\d+)(?:\.[\dxX*]+)*")
OLD_NODE = 19  # the last major version where no release loads an ES module with require()


def oldest_node(spec: str) -> int | None:
    """The lowest major version a Node range allows (0: no lower end); None when it says nothing."""
    lows: list[int] = []
    for part in spec.split("||"):
        found = list(_LOW.finditer(part))
        if not found:
            if part.strip() in ("*", "x", ""):
                continue  # says nothing
            return None
        starts = [int(m["major"]) for m in found if not (m["op"] or "").startswith("<")]
        lows.append(min(starts) if starts else 0)
    return min(lows) if lows else None


def too_old(spec: str) -> bool:
    low = oldest_node(spec)
    return low is not None and low <= OLD_NODE


def node_refusal(spec: str, packages: str) -> str:
    return (
        f'not pushed: the tests pass, but this project says it runs on Node "{spec}", and its own '
        f"code loads {packages} with require(). These are ES modules only: that crashes on Node "
        f"{OLD_NODE} and older. Jest hides it, because the packages are converted for the tests "
        'only. If the project can move, set "engines": {"node": ">=20.19.0"} in package.json (and '
        "its .nvmrc, if it has one): the reviewer is told and decides. If it has to keep the older "
        "version, this upgrade cannot be done: finish with status failed and say so."
    )


def node_warning(before: str, after: str) -> str:
    """For the top of the pull request."""
    if before and after != before:
        said = f'This pull request raises the project\'s Node version from "{before}" to "{after}".'
    elif after:
        said = f'The project says it runs on Node "{after}".'
    else:
        said = "The project does not say which Node version it runs on."
    return (
        f"**Check before merging: the Node version.** {said} {RUNTIME}. On an older one it crashes."
    )


# In the pull request, for the person who reviews it (from the files: they are the evidence)
REVIEW_NOTE = (
    f"Warden set Jest up to load ES-module-only packages (`{RESOLVER_FILE}`, `{TRANSFORM_FILE}` "
    "and the Jest configuration). This changes how the tests load them, not how the project does."
)


def lint_note(failed: list[tuple[str, Bounded]]) -> str:
    """D-66: some linters cannot even read Warden's two files (they accept only files listed in a
    tsconfig); a comment inside the file does not help there."""
    said = "".join(run.output for name, run in failed if name == "lint")
    if RESOLVER_FILE not in said and TRANSFORM_FILE not in said:
        return ""
    return (
        f"\nWarden: {RESOLVER_FILE} and {TRANSFORM_FILE} are Warden's own Jest helpers. Leave them "
        "as they are and add both to the files the project's linter ignores."
    )


def note_in(report: str) -> str:
    """The note a run_tests report carries, or "". Warden runs the tests once before the agent
    starts, so the note has to go into the agent's brief: it is given only once."""
    at = re.search(r"^Warden: Jest (?:could not|cannot) load ", report, re.MULTILINE)
    return report[at.start() :].strip() if at else ""


def summary(setup: EsmSetup, worked: bool) -> str:
    """One line for the timeline and the pull request."""
    if worked:
        return (
            f"Jest set up for {len(setup.packages)} ES-module-only package(s): "
            f"{_names(setup.packages)}. {RUNTIME}"
            + (f'; package.json says "{setup.engines}".' if setup.engines else ".")
        )
    why = setup.reason or "the packages still did not load, so the change was undone"
    return f"Jest not set up for {_names(setup.packages) or 'any package'}: {why}"
