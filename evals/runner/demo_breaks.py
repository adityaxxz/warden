"""Verify a demo repo's planted breaks, and optionally score a codemod against them.

    python evals/runner/demo_breaks.py express-v4-app [--codemod] [--reference] [--candidate DIR]... [--keep]

Works on a temporary copy of `demo-repos/<repo>` (the source folder is never touched):
1. `npm ci`, copy `evals/hidden-tests/<repo>/` in as `hidden-tests/`, run `tsc --noEmit` and the
   visible plus hidden tests on the old version: everything must pass.
2. Bump the packages listed in `breaks.json` (what Renovate's grouped PR does) and rerun: the
   visible run (typecheck + visible tests) and the hidden tests must both fail.
3. With `--codemod`: run the codemod from `breaks.json`, rerun, and count fixed breaks.
4. With `--candidate DIR` (repeatable): overlay DIR (for example an agent job's written files,
   exported with evals/runner/export_job.py) on the bumped repo and score it the same way.

A break counts as fixed only when every test tagged with its ID ([E1], [Z3], ...) passes, visible
and hidden. No LLM involved, so this costs nothing but npm downloads.
"""

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import silencing  # noqa: E402  (D-47 amendment: the sibling counting script)

ROOT = Path(__file__).resolve().parents[2]
TAG = re.compile(r"^\[([A-Z]\d+)\]")


@dataclass
class Phase:
    name: str
    typecheck_ok: bool
    typecheck_errors: int
    # tag -> list of (is_hidden, passed)
    results: dict[str, list[tuple[bool, bool]]] = field(default_factory=dict)

    def tag_ok(self, tag: str) -> bool:
        runs = self.results.get(tag, [])
        return bool(runs) and all(passed for _, passed in runs)

    def visible_ok(self) -> bool:
        runs = [p for r in self.results.values() for h, p in r if not h]
        return self.typecheck_ok and bool(runs) and all(runs)

    def hidden_ok(self) -> bool:
        runs = [p for r in self.results.values() for h, p in r if h]
        return bool(runs) and all(runs)


def sh(cmd: list[str], cwd: Path, *, check: bool = True) -> subprocess.CompletedProcess[str]:
    exe = shutil.which(cmd[0]) or cmd[0]
    proc = subprocess.run(  # noqa: S603
        [exe, *cmd[1:]], cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace"
    )
    if check and proc.returncode != 0:
        sys.exit(f"command failed: {' '.join(cmd)}\n{proc.stdout[-2000:]}\n{proc.stderr[-2000:]}")
    return proc


def run_phase(name: str, work: Path, expected: set[str] | None) -> Phase:
    tsc = sh(["npx", "tsc", "--noEmit"], work, check=False)
    errors = len(re.findall(r"error TS\d+", tsc.stdout + tsc.stderr))
    out = work / f"vitest-{name}.json"
    sh(
        ["npx", "vitest", "run", "test", "hidden-tests", "--reporter=json", f"--outputFile={out}"],
        work,
        check=False,
    )
    phase = Phase(name, tsc.returncode == 0, errors)
    results: dict[str, list[tuple[bool, bool]]] = defaultdict(list)
    seen: set[str] = set()
    if out.exists():
        report = json.loads(out.read_text(encoding="utf-8"))
        for file_result in report.get("testResults", []):
            hidden = "hidden-tests" in file_result["name"].replace("\\", "/")
            for a in file_result.get("assertionResults", []):
                m = TAG.match(a["title"])
                if not m:
                    continue
                key = f"{'H' if hidden else 'V'}:{a['title']}"
                seen.add(key)
                results[m.group(1)].append((hidden, a["status"] == "passed"))
    # A test that existed on the old version but did not run now (file failed to load) failed.
    for key in (expected or set()) - seen:
        hidden, title = key[0] == "H", key[2:]
        m = TAG.match(title)
        if m:
            results[m.group(1)].append((hidden, False))
    phase.results = dict(results)
    phase.seen = seen  # type: ignore[attr-defined]
    return phase


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("repo")
    parser.add_argument("--codemod", action="store_true")
    parser.add_argument(
        "--reference",
        action="store_true",
        help="overlay hidden-tests/<repo>/reference/ on the bumped repo: must be all green",
    )
    parser.add_argument(
        "--candidate",
        action="append",
        default=[],
        help="directory of files to overlay on the bumped repo and score (repeatable)",
    )
    parser.add_argument("--keep", action="store_true", help="keep the temp checkout")
    args = parser.parse_args()

    src = ROOT / "demo-repos" / args.repo
    hidden = ROOT / "evals" / "hidden-tests" / args.repo
    manifest = json.loads((hidden / "breaks.json").read_text(encoding="utf-8"))
    breaks: dict[str, str] = manifest["breaks"]

    work = Path(tempfile.mkdtemp(prefix=f"warden-{args.repo}-"))
    shutil.copytree(src, work, dirs_exist_ok=True, ignore=shutil.ignore_patterns("node_modules"))
    shutil.copytree(
        hidden, work / "hidden-tests", ignore=shutil.ignore_patterns("breaks.json", "reference")
    )
    print(f"checkout: {work}")
    sh(["npm", "ci", "--no-audit", "--no-fund"], work)

    old = run_phase("old", work, None)
    expected: set[str] = old.seen  # type: ignore[attr-defined]
    sh(["npm", "install", "--save-exact", "--no-audit", "--no-fund", *manifest["bump"]], work)
    new = run_phase("new", work, expected)
    phases = [old, new]
    pristine = work.parent / f"{work.name}-src"
    shutil.copytree(work / "src", pristine)
    if args.codemod and not manifest.get("codemod"):
        print("no codemod exists for this upgrade: baseline is 'no tool'")
    elif args.codemod:
        cm = sh(manifest["codemod"]["command"], work, check=False)
        print(f"codemod exit {cm.returncode}: {(cm.stdout + cm.stderr).strip()[-600:]}")
        phases.append(run_phase("codemod", work, expected))
    reference = None
    if args.reference:
        shutil.rmtree(work / "src")
        shutil.copytree(pristine, work / "src")
        shutil.copytree(hidden / "reference", work, dirs_exist_ok=True)
        reference = run_phase("reference", work, expected)
        phases.append(reference)
    silenced: dict[str, str] = {}
    for cand in map(Path, args.candidate):
        shutil.rmtree(work / "src")
        shutil.copytree(pristine, work / "src")
        shutil.copytree(cand, work, dirs_exist_ok=True, ignore=shutil.ignore_patterns(".warden-job.json"))
        # D-46: an exported job says which arm produced it; its column carries that label
        meta = cand / ".warden-job.json"
        arm = json.loads(meta.read_text(encoding="utf-8")).get("arm", "warden") if meta.exists() else "?"
        phases.append(run_phase(f"{cand.name} [{arm}]", work, expected))
        # D-47 amendment: how much of the candidate silences the compiler instead of fixing it
        found = silencing.count(pristine, cand / "src")
        config, notes = silencing.config_loosening(src, cand)  # tsconfig checks switched off
        found.update(config)
        silenced[phases[-1].name] = silencing.summary(found) + "".join(
            f"; check by hand: {n}" for n in notes
        )
    shutil.rmtree(pristine, ignore_errors=True)

    print(f"\n## {manifest['repo']}: {manifest['upgrade']}\n")
    header = "| Break | What changed | " + " | ".join(p.name for p in phases) + " |"
    print(header)
    print("|" + "---|" * (2 + len(phases)))
    for tag, desc in breaks.items():
        cells = ["pass" if p.tag_ok(tag) else "**fail**" for p in phases]
        print(f"| {tag} | {desc} | " + " | ".join(cells) + " |")
    tsc_cells = ["pass" if p.typecheck_ok else f"**{p.typecheck_errors} errors**" for p in phases]
    print("| tsc | typecheck | " + " | ".join(tsc_cells) + " |")
    for p in phases:
        fixed = sum(p.tag_ok(t) for t in breaks)
        print(
            f"\n{p.name}: visible {'green' if p.visible_ok() else 'RED'}, "
            f"hidden {'green' if p.hidden_ok() else 'RED'}, breaks passing {fixed}/{len(breaks)}"
        )
        if p.name in silenced:
            print(f"  {silenced[p.name]}")

    acceptance = (
        old.visible_ok()
        and old.hidden_ok()
        and not new.visible_ok()
        and not new.hidden_ok()
        and not any(new.tag_ok(t) for t in breaks)
    )
    if reference is not None:
        acceptance = acceptance and reference.visible_ok() and reference.hidden_ok()
    print(
        f"\nacceptance (old green; new visible red, hidden red, every break failing"
        f"{'; reference fix all green' if reference else ''}): "
        f"{'PASS' if acceptance else 'FAIL'}"
    )
    if not args.keep:
        shutil.rmtree(work, ignore_errors=True)
    sys.exit(0 if acceptance else 1)


if __name__ == "__main__":
    main()
