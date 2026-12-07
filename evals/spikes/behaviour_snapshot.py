"""Spike: do behaviour snapshots expose the breaks that compile and pass the visible tests?

    cd api && DATABASE_URL=postgresql://warden:warden@localhost:5432/warden \
        uv run python ../evals/spikes/behaviour_snapshot.py zod-v3-app [--probe FILE]

1. Copy demo-repos/<repo> (no hidden tests), `npm ci` on the old version.
2. One LLM request (Gemini, eval/dev pool): from package.json and src/ only, write a vitest file
   that calls every exported function, schema and route with varied inputs through `record()`.
   `--probe FILE` reuses a saved probe instead (no request).
3. Run it twice on the old version (ids whose output differs between the two runs are dropped as
   nondeterministic), then bump the package, run the official codemod, run it again.
4. Print every probe whose output changed. Scoring against breaks.json is for the reader: the
   model never sees it.
"""

import argparse
import json
import re
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "evals" / "runner"))
sys.path.insert(0, str(ROOT / "api"))

from demo_breaks import sh  # noqa: E402

from warden.config import Settings  # noqa: E402
from warden.llm.router import RouteChoice  # noqa: E402
from warden.llm.runtime import build_router  # noqa: E402
from warden.llm.types import LLMRequest, Message  # noqa: E402

RECORDER = r"""import { writeFileSync } from "node:fs";
import { afterAll } from "vitest";

const out: Record<string, unknown> = {};

function ser(v: unknown, depth = 0): unknown {
  if (depth > 6) return "<deep>";
  if (v === undefined) return "<undefined>";
  if (typeof v === "number" && !Number.isFinite(v)) return `<${v}>`;
  if (typeof v === "bigint") return `<bigint ${v}>`;
  if (typeof v === "function") return "<function>";
  if (v instanceof Date) return `<date ${v.toISOString()}>`;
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

export function save(): void {
  writeFileSync("probe-out.json", JSON.stringify(out, null, 1));
}

afterAll(save); // probes recorded before a stray throw are still saved

// A module that throws while loading is recorded once; every use of it then throws the same error.
function broken(err: unknown): any {
  const f = () => {
    throw err;
  };
  return new Proxy(f, { get: (_t, k) => (k === "then" ? undefined : broken(err)), apply: f });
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

export async function load(path: string): Promise<any> {
  try {
    return await import(path);
  } catch (e) {
    out[`load ${path}`] = { "<thrown>": ser(e) };
    return new Proxy({}, { get: (_t, k) => (k === "then" ? undefined : broken(e)) });
  }
}
"""

PROMPT = """Below are package.json and every file under src/ of a small TypeScript app.

Write ONE vitest file, saved as probe/probe.test.ts, that records the app's current behaviour so
it can be compared after a dependency upgrade. A helper probe/record.ts already exists:
  record(id: string, fn: () => unknown): Promise<void>  // stores fn's result or what it threw
  save(): void                                          // writes everything to probe-out.json

Rules:
- import app code only from "../src/..."; for HTTP routes use `import request from "supertest"`
  against the exported app (never start a server or import a file that calls listen).
- For every exported function, schema, constant and route, add several probes: typical valid
  input, boundary values, missing and extra fields, wrong types, empty and unusual strings,
  special numbers, and for routes several paths, methods, params and query strings.
- For a result object with methods (for example a parse result or an error), return the plain
  fields you can see the app use, so they are recorded.
- If the app is assembled from parts (route modules, plugins, sub-routers), build one app per
  part inside its probes, so a part that breaks does not hide the others.
- For HTTP probes return { status, body, text, location } from the response.
- Each probe: `await record("<unique id>", () => ...)`. One `test("probe", async () => {...},
  60000)` holding all probes, calling save() at the end.
- Deterministic: no dates, timers, randomness or network.
- 40 to 80 probes. Output only the TypeScript code, no explanation.
"""


def source_bundle(work: Path) -> str:
    parts = [f"--- package.json\n{(work / 'package.json').read_text(encoding='utf-8')}"]
    for f in sorted((work / "src").rglob("*.ts")):
        rel = f.relative_to(work).as_posix()
        parts.append(f"--- {rel}\n{f.read_text(encoding='utf-8')}")
    return "\n".join(parts)


def write_probe(work: Path, saved: Path | None) -> str:
    if saved is not None:
        return saved.read_text(encoding="utf-8")
    router = build_router(Settings(llm_cassette_mode="record"))
    request = LLMRequest(
        messages=[
            Message(role="system", content="You write characterization tests in TypeScript."),
            Message(role="user", content=PROMPT + "\n" + source_bundle(work)),
        ],
        max_output_tokens=8_000,
    )
    plan = router.plan(request, purpose="dev", policy="pinned_model", pinned="gemini")
    if not isinstance(plan, RouteChoice):
        sys.exit(f"no quota: {plan}")
    resp = router.providers["gemini"].generate(request)
    router.ledger.settle(plan.reservation, resp.usage)
    print(f"LLM: {resp.model} usage={resp.usage.model_dump()} finish={resp.finish_reason}")
    text = resp.text.strip()
    m = re.search(r"```(?:ts|typescript)?\n(.*?)```", text, re.S)
    return m.group(1) if m else text


IMPORT = re.compile(r'^import\s+(.+?)\s+from\s+"(\.\./src/[^"]+)";?[ \t]*$', re.M)
SETUP = re.compile(r"^(  )const (\w+) = (?!.*=>)(?!await )(.+?);[ \t]*$", re.M)
TEST_HEAD = re.compile(r'test\(\s*"probe"\s*,\s*async\s*\(\)\s*=>\s*\{\n')


def guard_imports(probe: str) -> str:
    """Static imports of app modules become guarded loads inside the test, so one module that
    throws at load time (zod 4: `.deepPartial()` at module level) does not stop every probe."""
    def to_load(m: re.Match[str]) -> str:  # in place, top-level await: the probe's scope is kept
        what, path = m.group(1).strip(), m.group(2)
        mod = f'(await load("{path}"))'
        if what.startswith("* as "):
            return f"const {what[5:].strip()} = {mod};"
        if what.startswith("{"):
            names = what.strip("{} ").replace(" as ", ": ")
            return f"const {{ {names} }} = {mod};"
        return f"const {what} = {mod}.default;"

    head = TEST_HEAD.search(probe)
    if head is None:
        sys.exit('probe has no test("probe", async () => {')
    # one-line setup values in the test body are built lazily (express 5: the full app throws
    # at construction, and with it every per-part app built on the lines below)
    body = SETUP.sub(r"\1const \2 = lazy(() => \3);", probe[head.end() :])
    probe = probe[: head.end()] + body
    return 'import { lazy, load } from "./record";\n' + IMPORT.sub(to_load, probe)


def run_probe(work: Path, *, must: bool = True) -> dict[str, Any]:
    out = work / "probe-out.json"
    out.unlink(missing_ok=True)
    proc = sh(["npx", "vitest", "run", "probe"], work, check=False)
    if not out.exists():
        log = proc.stdout + proc.stderr
        if must:
            print(log[-3000:])
            sys.exit("probe wrote no output")
        # after the upgrade: the app itself fails before any probe runs; that is the finding
        err = re.search(r"^(\w*Error: .+)$", log, re.M)
        return {"<probe module failed>": err.group(1) if err else log[-500:]}
    return json.loads(out.read_text(encoding="utf-8"))


def short(v: Any, n: int = 260) -> str:
    s = json.dumps(v, sort_keys=True)
    return s if len(s) <= n else s[:n] + "..."


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("repo")
    parser.add_argument("--probe", type=Path, help="reuse a saved probe file (no LLM request)")
    parser.add_argument("--overlay", type=Path, help="files to lay over the upgraded repo")
    args = parser.parse_args()

    manifest = json.loads(
        (ROOT / "evals" / "hidden-tests" / args.repo / "breaks.json").read_text(encoding="utf-8")
    )
    work = Path(tempfile.mkdtemp(prefix=f"snap-{args.repo}-"))
    shutil.copytree(
        ROOT / "demo-repos" / args.repo,
        work,
        dirs_exist_ok=True,
        ignore=shutil.ignore_patterns("node_modules"),
    )
    print(f"checkout: {work}")
    sh(["npm", "ci", "--no-audit", "--no-fund"], work)

    raw = write_probe(work, args.probe)
    if args.probe is None:
        keep = ROOT / "evals" / "spikes" / f"probe-{args.repo}.test.ts"
        keep.write_text(raw, encoding="utf-8")
        print(f"probe saved: {keep}")
    probe = guard_imports(raw)
    (work / "probe").mkdir()
    (work / "probe" / "record.ts").write_text(RECORDER, encoding="utf-8")
    (work / "probe" / "probe.test.ts").write_text(probe, encoding="utf-8")

    old1, old2 = run_probe(work), run_probe(work)
    flaky = {k for k in old1 if old1.get(k) != old2.get(k)}
    sh(["npm", "install", "--save-exact", "--no-audit", "--no-fund", *manifest["bump"]], work)
    if manifest.get("codemod"):
        sh(manifest["codemod"]["command"], work, check=False)
        sh(["git", "checkout", "--", "probe"], work, check=False)  # codemod must not touch probes
        (work / "probe" / "record.ts").write_text(RECORDER, encoding="utf-8")
        (work / "probe" / "probe.test.ts").write_text(probe, encoding="utf-8")
    if args.overlay:  # a mid-way state, e.g. a Warden job exported with export_job.py
        shutil.copytree(args.overlay, work, dirs_exist_ok=True)
    new = run_probe(work, must=False)

    changed = [k for k in old1 if k not in flaky and k in new and old1[k] != new[k]]
    missing = [k for k in old1 if k not in new]
    added = [k for k in new if k not in old1]
    print(
        f"\nprobes: {len(old1)} recorded, {len(flaky)} nondeterministic, {len(changed)} changed, "
        f"{len(missing)} not reached after the upgrade; new entries: {added}\n"
    )
    for k in added:
        print(f"* {k}\n    new: {short(new[k])}")
    for k in changed:
        print(f"* {k}\n    old: {short(old1[k])}\n    new: {short(new.get(k))}")
    print("\nbreaks (for the reader; the model never saw these):")
    for bid, what in manifest["breaks"].items():
        print(f"  {bid}: {what}")


if __name__ == "__main__":
    main()
