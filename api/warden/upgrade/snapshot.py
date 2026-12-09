"""Behaviour snapshots (D-40): what the app did on the old version, against what it does now.

Before the agent starts, Warden checks out the old version next to the upgraded one, asks the
model once for a probe (TypeScript that calls the app's exported functions, schemas and routes
with varied inputs), runs it on both, and turns every difference into a work item with old and new
evidence. `check_behaviour` reruns the probe on the current code. This gives the agent a signal for
breaks that compile and pass the visible tests (the spike: 11 of 12 post-codemod breaks on zod and
express, evals/reports/snapshot-spike-2026-12-07.md).

Pure logic here: the sandbox runs the files (`SandboxBackend.prepare_old`, `run_probe`), the
workflow makes the one LLM request through `call_llm`.
"""

import json
import re
from dataclasses import dataclass
from typing import Any

from warden.llm.types import LLMRequest, Message

TSX = "tsx@4.23.15"  # pinned: runs the probe (TypeScript, ESM) without the repo's test framework
PROBE_DIR = ".warden-probe"
OUT_FILE = f"{PROBE_DIR}/out.json"
RUN_COMMAND = f"npx --yes {TSX} {PROBE_DIR}/run.mts"
BUNDLE_CHARS = 24_000  # source shown to the probe writer (about 6K tokens)
PROBE_MAX_OUTPUT_TOKENS = 8_000
SHOW_CHARS = 150  # D-41: the brief is fixed context in every request
MAX_SHOWN = 6  # change groups listed in the brief and in check_behaviour's output
PROBE_FAILED = "<probe failed>"

RECORDER = r"""import { writeFileSync } from "node:fs";

const out: Record<string, unknown> = {};

function ser(v: unknown, depth = 0): unknown {
  if (depth > 6) return "<deep>";
  if (v === undefined) return "<undefined>";
  if (typeof v === "number" && !Number.isFinite(v)) return `<${v}>`;
  if (typeof v === "bigint") return `<bigint ${v}>`;
  if (typeof v === "function") return "<function>";
  if (v instanceof Date) return `<date ${Number.isNaN(v.getTime()) ? "invalid" : v.toISOString()}>`;
  if (v instanceof Error) {
    const own: Record<string, unknown> = { name: v.name, message: v.message };
    for (const k of Object.keys(v)) own[k] = ser((v as never)[k], depth + 1);
    return own;
  }
  if (v instanceof Map) return { "<map>": ser([...v.entries()], depth + 1) };
  if (v instanceof Set) return { "<set>": ser([...v.values()], depth + 1) };
  if (Array.isArray(v)) return v.map((x) => ser(x, depth + 1));
  if (v && typeof v === "object") {
    const o: Record<string, unknown> = {};
    for (const k of Object.keys(v).sort()) o[k] = ser((v as never)[k], depth + 1);
    return o;
  }
  return v;
}

// An error thrown outside the probe's own promise (inside a server callback) still belongs to it.
let escaped: ((e: unknown) => void) | null = null;
process.on("uncaughtException", (e) => escaped?.(e));
process.on("unhandledRejection", (e) => escaped?.(e));

export async function record(id: string, fn: () => unknown): Promise<void> {
  const fail = new Promise<never>((_ok, reject) => {
    escaped = reject;
    setTimeout(() => reject(new Error("<timed out after 5 s>")), 5000).unref();
  });
  try {
    out[id] = ser(await Promise.race([Promise.resolve().then(fn), fail]));
  } catch (e) {
    out[id] = { "<thrown>": ser(e) };
  } finally {
    escaped = null;
  }
}

export function failed(e: unknown): void {
  out["<probe failed>"] = { "<thrown>": ser(e) };
}

export function save(): void {
  writeFileSync(".warden-probe/out.json", JSON.stringify(out));
}

// A module that throws while loading is recorded once; every use of it then throws the same error.
function broken(err: unknown): any {
  const f = () => {
    throw err;
  };
  return new Proxy(f, { get: (_t, k) => (k === "then" ? undefined : broken(err)), apply: f });
}

export async function load(path: string): Promise<any> {
  try {
    return await import(path);
  } catch (e) {
    out[`load ${path}`] = { "<thrown>": ser(e) };
    return new Proxy({}, { get: (_t, k) => (k === "then" ? undefined : broken(e)) });
  }
}

// A setup value built on first use: if building it throws, only the probes that use it fail.
export function lazy(make: () => unknown): any {
  let built = false;
  let value: any;
  let error: unknown;
  const get = () => {
    if (!built) {
      built = true;
      try {
        value = make();
      } catch (e) {
        error = e ?? new Error("setup failed");
      }
    }
    if (error !== undefined) throw error;
    return value;
  };
  return new Proxy(function () {}, {
    apply: (_t, self, args) => Reflect.apply(get(), self, args),
    get: (_t, k) => {
      const v = get();
      const r = Reflect.get(v, k);
      return typeof r === "function" ? r.bind(v) : r;
    },
    has: (_t, k) => k in get(),
  });
}
"""

RUNNER = r"""import { failed, save } from "./record.mts";

try {
  const m = await import("./probe.mts");
  await m.probe();
} catch (e) {
  failed(e);
}
save();
process.exit(0);
"""

PROMPT = """Below are package.json and source files of a TypeScript app.

Write ONE TypeScript module, saved as .warden-probe/probe.mts, that records the app's current
behaviour so it can be compared after a dependency upgrade. It must export
`async function probe(): Promise<void>`. A helper .warden-probe/record.mts exists:
  record(id: string, fn: () => unknown): Promise<void>  // stores fn's result or what it threw

Rules:
- import { record } from "./record.mts"; import app code only from "../src/..." (no file
  extension); for HTTP routes use `import request from "supertest"` if it is a dependency, against
  an exported app (never start a server or import a file that calls listen).
- For every exported function, schema, constant and route, add several probes: typical valid
  input, boundary values, missing and extra fields, wrong types, empty and unusual strings,
  special numbers, and for routes several paths, methods, params and query strings.
- If the app is assembled from parts (route modules, plugins, sub-routers), build one app per
  part, so a part that breaks does not hide the others.
- For a result object with methods (a parse result, an error), return the plain fields you can
  see the app use.
- For HTTP probes return { status, body, text, location } from the response.
- Each probe: `await record("<unique id>", () => ...)`, all inside probe().
- Deterministic: no dates, timers, randomness or network. No test framework.
- 40 to 80 probes. Output only the TypeScript code.
"""

_IMPORT = re.compile(r'^import\s+(.+?)\s+from\s+"(\.\./src/[^"]+)";?[ \t]*$', re.M)
_HEAD = re.compile(r"export\s+async\s+function\s+probe\s*\(\s*\)\s*(:\s*Promise<void>\s*)?\{\n")
_SETUP = re.compile(r"^(  )const (\w+) = (?!.*=>)(?!await )(.+?);[ \t]*$", re.M)
_CODE = re.compile(r"```(?:ts|typescript|mts)?\n(.*?)```", re.S)
_LITERAL = re.compile(r"""(["'`])((?:(?!\1)[^\\\n$]|\\.){4,200})\1""")
_PRE = re.compile(r"<pre>(.*?)</pre>", re.S)


def probe_request(bundle: str) -> LLMRequest:
    return LLMRequest(
        messages=[
            Message(role="system", content="You write characterization probes in TypeScript."),
            Message(role="user", content=PROMPT + "\n" + bundle),
        ],
        max_output_tokens=PROBE_MAX_OUTPUT_TOKENS,
    )


def extract_code(text: str) -> str:
    m = _CODE.search(text)
    return (m.group(1) if m else text).strip() + "\n"


def bundle(files: dict[str, str], packages: list[str]) -> str:
    """package.json, then the files that import an upgraded package, then the rest, until the
    budget runs out."""

    def uses(content: str) -> bool:
        return any(
            re.search(rf"""from\s+["']{re.escape(p)}(/[^"']*)?["']""", content) for p in packages
        )

    order = sorted((p for p in files if p != "package.json"), key=lambda p: (not uses(files[p]), p))
    parts = [f"--- package.json\n{files.get('package.json', '{}')}"]
    used, left = len(parts[0]), 0
    for path in order:
        part = f"--- {path}\n{files[path]}"
        if used + len(part) > BUNDLE_CHARS:
            left += 1
            continue
        parts.append(part)
        used += len(part)
    if left:
        parts.append(f"[{left} more source files left out for length]")
    return "\n".join(parts)


def guard(probe: str) -> str | None:
    """The probe made safe to run: app imports become guarded loads (a module that throws while
    loading is recorded, the rest still run), one-line setup values in probe() are built lazily
    (an app that throws at construction fails only its own probes). None if there is no probe()."""
    head = _HEAD.search(probe)
    if head is None:
        return None

    def to_load(m: re.Match[str]) -> str:
        what, path = m.group(1).strip(), m.group(2)
        mod = f'(await load("{path}"))'
        if what.startswith("* as "):
            return f"const {what[5:].strip()} = {mod};"
        if what.startswith("{"):
            names = what.strip("{} ").replace(" as ", ": ")
            return f"const {{ {names} }} = {mod};"
        return f"const {what} = {mod}.default;"

    body = _SETUP.sub(r"\1const \2 = lazy(() => \3);", probe[head.end() :])
    text = probe[: head.end()] + body
    return 'import { lazy, load } from "./record.mts";\n' + _IMPORT.sub(to_load, text)


# --- comparing runs -------------------------------------------------------------------------


@dataclass(frozen=True)
class Change:
    probe: str
    old: Any
    new: Any


def source_literals(files: dict[str, str]) -> set[str]:
    """String literals in the app's source: an error message the app wrote itself."""
    found: set[str] = set()
    for path, content in files.items():
        if path.endswith((".ts", ".tsx", ".mts", ".cts", ".js", ".mjs", ".cjs")):
            found.update(m.group(2) for m in _LITERAL.finditer(content) if " " in m.group(2))
    return found


def _is_error(v: dict[str, Any]) -> bool:
    return isinstance(v.get("message"), str) and (
        isinstance(v.get("name"), str) or set(v) <= {"message", "code", "issues"}
    )


def signature(value: object, literals: set[str]) -> object:
    """What a result means to the app, without the library's wording: an error becomes the set of
    the app's own messages inside it; other sentences become a placeholder unless the app wrote
    them. Data (numbers, ids, paths, flags) is kept as it is."""
    if isinstance(value, dict):
        v: dict[str, Any] = value  # pyright: ignore[reportUnknownVariableType]
        if "<thrown>" in v:
            return {"<thrown>": signature(v["<thrown>"], literals)}
        if _is_error(v):
            text = json.dumps(v, sort_keys=True)
            return {"<error>": sorted(lit for lit in literals if lit in text)}
        return {k: signature(x, literals) for k, x in sorted(v.items()) if k != "text"}
    if isinstance(value, list):
        items: list[object] = value  # pyright: ignore[reportUnknownVariableType]
        return [signature(x, literals) for x in items]
    if isinstance(value, str) and " " in value and value not in literals:
        return "<text>"
    return value


def compare(
    old: dict[str, Any], again: dict[str, Any], new: dict[str, Any], literals: set[str]
) -> list[Change]:
    """Probes whose meaning changed between the old version and now. A probe whose two old runs
    disagree is dropped as nondeterministic; one the new run never reached counts as changed."""
    out: list[Change] = []
    for pid, before in old.items():
        if again.get(pid) != before:
            continue
        after = new.get(pid, "<not reached>")
        if signature(before, literals) != signature(after, literals):
            out.append(Change(pid, before, after))
    for pid in new:
        if pid not in old and (pid.startswith("load ") or pid == PROBE_FAILED):
            out.append(Change(pid, "<loaded fine>", new[pid]))
    return out


_MESSAGE = re.compile(r'"message":\s*"((?:[^"\\]|\\.){1,160})"')


def _compact(value: object) -> object:
    """Errors shown as `Name: message(s)`; a JSON list of issues becomes its messages."""
    if isinstance(value, dict):
        v: dict[str, Any] = value  # pyright: ignore[reportUnknownVariableType]
        if _is_error(v):
            msg = str(v["message"])
            inner = _MESSAGE.findall(msg)
            text = "; ".join(inner) if inner else msg.split("; visit ")[0][:160]
            return f"{v.get('name', 'Error')}: {text}"
        return {k: _compact(x) for k, x in v.items()}
    if isinstance(value, list):
        items: list[object] = value  # pyright: ignore[reportUnknownVariableType]
        return [_compact(x) for x in items]
    return value


def _show(value: object) -> str:
    value = _compact(value)
    if isinstance(value, dict):
        v: dict[str, Any] = dict(value)  # pyright: ignore[reportUnknownArgumentType]
        text = v.get("text")
        if isinstance(text, str) and (m := _PRE.search(text)):
            v["text"] = m.group(1).split("<br>")[0]
        elif isinstance(text, str) and v.get("body") not in (None, {}, ""):
            v.pop("text")
        value = v
    s = json.dumps(value, sort_keys=True, ensure_ascii=False)
    return s if len(s) <= SHOW_CHARS else s[:SHOW_CHARS] + "..."


# A JavaScript access error: after the app passes tsc, these usually come from the probe's own
# (untyped) code reading a shape the library changed, not from the app.
_ACCESS_ERROR = re.compile(
    r"Cannot read propert(y|ies) of (undefined|null)|is not a function|is not iterable"
    r"|is not defined|Cannot destructure"
)
PROBE_OWN = "  (may be the probe's own code)"


def _failed(value: object) -> bool:
    if not isinstance(value, dict):
        return False
    v: dict[str, Any] = value  # pyright: ignore[reportUnknownVariableType]
    return "<thrown>" in v or _is_error(v)


def rank(c: Change, literals: set[str]) -> int:
    """Most telling first, for the reviewer and the agent: 0 the app's own message changed or
    vanished, 1 something that worked now fails, 2 any other change (data, codes, wording kept),
    3 a JavaScript access error that is likely the probe's own code."""
    text = json.dumps(c.new, ensure_ascii=False)
    if _failed(c.new) and _ACCESS_ERROR.search(text):
        return 3
    old_lits = {lit for lit in literals if lit in json.dumps(c.old, ensure_ascii=False)}
    if old_lits and not old_lits <= {lit for lit in literals if lit in text}:
        return 0
    if _failed(c.new) and not _failed(c.old):
        return 1
    return 2


def summary(changes: list[Change], literals: set[str]) -> str:
    """Changes grouped by what they turned into (three routes failing the same way are one item),
    most telling groups first (`rank`)."""
    groups: dict[str, list[Change]] = {}
    for c in changes:
        key = json.dumps(signature(c.new, literals), sort_keys=True)[:400] + _show(c.new)[:80]
        groups.setdefault(key, []).append(c)
    ordered = sorted(groups.values(), key=lambda items: min(rank(c, literals) for c in items))
    lines: list[str] = []
    for n, items in enumerate(ordered, 1):
        if n > MAX_SHOWN:
            lines.append(f"[{len(groups) - MAX_SHOWN} more groups not shown]")
            break
        first = items[0]
        ids = ", ".join(c.probe for c in items[:4]) + (
            f" (+{len(items) - 4} more)" if len(items) > 4 else ""
        )
        own = PROBE_OWN if min(rank(c, literals) for c in items) == 3 else ""
        lines.append(f"{n}. {ids}{own}\n   old: {_show(first.old)}\n   new: {_show(first.new)}")
    return "\n".join(lines)


def behaviour_note(changes: list[Change], literals: set[str], probes: int) -> str:
    if not changes:
        return (
            f"\n\nBehaviour snapshot: Warden ran {probes} probes of the app's functions and routes "
            "on the old version and on the new one after the codemod; none changed."
        )
    return (
        f"\n\nBehaviour snapshot. Warden ran {probes} probes of the app's functions and routes on "
        f"the old version and on the new one after the codemod. {len(changes)} now behave "
        "differently: the app should behave as it did before the upgrade, unless the guide says "
        "the new behaviour is intended. These breaks may not show as a compiler error or a "
        "failing test. Check each against the guide: fix what it does not explain (a value that "
        "is now rejected, data or a message the app relied on), and leave what it describes as "
        "intended (renamed library codes or wording). check_behaviour reruns the probes on your "
        "current code. Never trade passing tests for a probe: Warden keeps the last state whose "
        "tests passed. The first git_push is held once while any remain.\n"
        + summary(changes, literals)
    )


def check_text(changes: list[Change], literals: set[str], probes: int) -> str:
    if not changes:
        return f"All {probes} probes behave as they did on the old version."
    return (
        f"{len(changes)} of {probes} probes still behave differently from the old version:\n"
        + summary(changes, literals)
    )
