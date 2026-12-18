"""Score fixes for the real-world upgrade cases (D-47): the project's own checks, in a throwaway
container, plus silencing edits and a comparison with the maintainer's real fix.

    cd api && uv run python ../evals/runner/score_real.py <case> [--candidate DIR]... [--reference]

<case> is a key of CASES. Each --candidate is a directory exported with export_job.py (the files a
job wrote, plus .warden-job.json naming its arm); it is overlaid on the fork's Renovate branch, the
same way demo_breaks.py scores demo-repo jobs. --reference scores the maintainer's merged fix.

For every fix: `npm ci`, then the typecheck / tsc-only build script Warden's run_tests runs
(`CHECK_SCRIPT`), then `npm test`, in a node:22 container (third-party code never runs on the
host). Then, on the host: silencing edits under src/ (`silencing.py`, the rule Warden enforces live)
and which src/ files it changed next to the files the maintainer changed. A pass with silencing
edits is reported as such, never as a clean pass. No LLM involved.
"""

import argparse
import difflib
import io
import json
import shutil
import subprocess
import sys
import tarfile
import tempfile
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1] / "api"))
import silencing  # noqa: E402

from warden.tools.sandbox import CHECK_SCRIPT  # noqa: E402

META = ".warden-job.json"
IMAGE = "node:22"


@dataclass(frozen=True)
class Case:
    fork: str  # owner/name of the eval fork
    pr_branch: str  # the Renovate branch: the bumped, broken state every fix starts from
    upstream: str  # the original project
    fix: str  # head commit of the maintainer's merged upgrade PR
    package: str


CASES = {
    "jira": Case(
        "adityaxxz/warden-eval-jira",
        "renovate/jira.js-6.x",
        "hesedcasa/jira",
        "3a531c8d223a66f4a39f5bc989bc8a74cc15f218",
        "jira.js 5 -> 6.1.0",
    ),
    "quizlord": Case(
        "adityaxxz/warden-eval-quizlord-api",
        "renovate/major-apollo-graphql-packages",
        "danielemery/quizlord-api",
        "2fe51f1f05f645ca5c51632154c6758203d32738",
        "@apollo/server 4 -> 5.5.1",
    ),
    # Held out (never tuned on): set up 2026-12-18 after the D-53 runs.
    "martian": Case(
        "adityaxxz/warden-eval-martian",
        "renovate/notionhq-client-2.x",
        "tryfabric/martian",
        "0ee473828179f2eb80f41eb86a8f1508f1eee736",
        "@notionhq/client 1.0.4 -> 2.2.15",
    ),
}

# Runs inside the container on a copy of the fix. `npm ci` for agents' fixes (what CI does); the
# maintainer's upstream lockfile may be stale (jira's was), so the reference may fall back to
# `npm install`.
RUN = """set -u
cp -a /src /w && cd /w
export CI=true npm_config_audit=false npm_config_fund=false
if npm ci >/tmp/install.log 2>&1; then install=ok
elif [ "$FALLBACK" = 1 ] && npm install >/tmp/install.log 2>&1; then install="ok (npm install)"
else echo "install=FAIL"; tail -3 /tmp/install.log; exit 0; fi
errors() { echo "FAIL ($(grep -c 'error TS' /tmp/check.log) TS errors)"; }
bash /check.sh >/tmp/check.log 2>&1 && check=pass || check=$(errors)
npm test >/tmp/test.log 2>&1 && tests=pass || tests=FAIL
echo "install=$install"; echo "check=$check"; echo "tests=$tests"
grep -m3 'error TS' /tmp/check.log | cut -c1-160 | sed 's/^/  check> /'
[ "$tests" = FAIL ] \
  && grep -E -m3 'failing|Error|FAIL' /tmp/test.log | cut -c1-160 | sed 's/^/  test> /'
# When `npm test` fails, split it into its parts, so a fix that passes every test but fails only
# the project's lint (martian runs `gts lint` as posttest) is reported as a formatting miss, not
# as a failed upgrade. Whether the project's own `fix` script clears the lint tells formatting
# (prettier) apart from real lint problems.
script() { node -e "process.exit(require('./package.json').scripts?.['$1'] ? 0 : 1)"; }
if [ "$tests" = FAIL ]; then
  if script pretest; then
    npm run pretest >/tmp/pre.log 2>&1 && echo "parts.pretest=pass" || echo "parts.pretest=FAIL"
  fi
  npm test --ignore-scripts >/tmp/only.log 2>&1 \
    && echo "parts.test_only=pass" || echo "parts.test_only=FAIL"
  grep -E -m1 '^Tests:' /tmp/only.log | sed 's/^/  test> /'
  if script posttest; then
    if npm run posttest >/tmp/post.log 2>&1; then echo "parts.posttest=pass"
    else
      echo "parts.posttest=FAIL ($(grep -cE '^ +[0-9]+:[0-9]+ ' /tmp/post.log) problems)"
      grep -E -m3 '^ +[0-9]+:[0-9]+ ' /tmp/post.log | cut -c1-160 | sed 's/^/  posttest> /'
      if script fix; then
        npm run fix >/dev/null 2>&1; npm run posttest >/dev/null 2>&1 \
          && echo "parts.posttest_after_fix=pass" || echo "parts.posttest_after_fix=FAIL"
      fi
    fi
  fi
fi
exit 0
"""


def git(*args: str, cwd: Path) -> bytes:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, check=True).stdout  # noqa: S603, S607


def extract(repo: Path, ref: str, dest: Path) -> None:
    """The tree at `ref` (no .git), from `git archive`."""
    dest.mkdir(parents=True)
    with tarfile.open(fileobj=io.BytesIO(git("archive", "--format=tar", ref, cwd=repo))) as tar:
        tar.extractall(dest, filter="data")


def run_checks(tree: Path, scratch: Path, *, fallback: bool) -> dict[str, str]:
    (scratch / "run.sh").write_text(RUN, encoding="utf-8", newline="\n")
    (scratch / "check.sh").write_text(CHECK_SCRIPT + "\n", encoding="utf-8", newline="\n")
    cmd = [
        "docker", "run", "--rm", "-e", f"FALLBACK={int(fallback)}",
        "-v", f"{tree.as_posix()}:/src:ro",
        "-v", f"{(scratch / 'run.sh').as_posix()}:/run.sh:ro",
        "-v", f"{(scratch / 'check.sh').as_posix()}:/check.sh:ro",
        IMAGE, "bash", "/run.sh",
    ]  # fmt: skip
    out = subprocess.run(  # noqa: S603
        cmd, capture_output=True, text=True, encoding="utf-8", errors="replace"
    )
    result = {"detail": ""}
    for line in out.stdout.splitlines():
        key, sep, value = line.partition("=")
        if sep and key in ("install", "check", "tests"):
            result[key] = value
        elif sep and key.startswith("parts."):  # the parts of a failing `npm test`
            result["detail"] += f"  {key.removeprefix('parts.')}: {value}\n"
        elif line.startswith(("  check>", "  test>", "  posttest>", "npm")):
            result["detail"] += line + "\n"
    if "install" not in result:
        result["install"] = f"container error: {(out.stderr or out.stdout).strip()[-300:]}"
    return result


def _lines(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


def changed_src(before: Path, after: Path) -> dict[str, tuple[int, int]]:
    """src/ files that differ: path -> (lines added, lines removed)."""
    out: dict[str, tuple[int, int]] = {}
    paths = {p.relative_to(after) for p in (after / "src").rglob("*") if p.is_file()}
    paths |= {p.relative_to(before) for p in (before / "src").rglob("*") if p.is_file()}
    for rel in sorted(paths):
        a = _lines(before / rel)
        b = _lines(after / rel)
        if a == b:
            continue
        diff = list(difflib.unified_diff(a, b, lineterm="", n=0))
        added = sum(1 for d in diff if d.startswith("+") and not d.startswith("+++"))
        removed = sum(1 for d in diff if d.startswith("-") and not d.startswith("---"))
        out[rel.as_posix()] = (added, removed)
    return out


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("case", choices=sorted(CASES))
    parser.add_argument("--candidate", action="append", default=[], help="exported job directory")
    parser.add_argument("--reference", action="store_true", help="also score the maintainer's fix")
    parser.add_argument("--keep", action="store_true", help="keep the temp directory")
    args = parser.parse_args()
    case = CASES[args.case]

    root = Path(tempfile.mkdtemp(prefix=f"warden-real-{args.case}-"))
    repo = root / "repo"
    url = f"https://github.com/{case.fork}.git"
    # core.autocrlf=false: on Windows, git archive would otherwise write CRLF files, which fail
    # line-ending-sensitive checks (martian's prettier lint and a test that compares file text)
    crlf_off = ["-c", "core.autocrlf=false"]
    clone = ["git", "clone", "-q", *crlf_off, "--filter=blob:none", url, str(repo)]
    subprocess.run(clone, check=True)  # noqa: S603
    git("fetch", "-q", "origin", case.pr_branch, cwd=repo)
    before = root / "before"
    extract(repo, "FETCH_HEAD", before)

    # (label, arm, tree, npm-install fallback, files it changed outside src/ and package files)
    fixes: list[tuple[str, str, Path, bool, list[str]]] = []
    if args.reference:
        git("fetch", "-q", f"https://github.com/{case.upstream}.git", case.fix, cwd=repo)
        human = root / "maintainer"
        extract(repo, "FETCH_HEAD", human)
        fixes.append(("maintainer", "human", human, True, []))
    for i, cand in enumerate(map(Path, args.candidate)):
        tree = root / f"cand-{i}"
        shutil.copytree(before, tree)
        shutil.copytree(cand, tree, dirs_exist_ok=True, ignore=shutil.ignore_patterns(META))
        meta = cand / META
        arm = json.loads(meta.read_text(encoding="utf-8")).get("arm", "?") if meta.exists() else "?"
        # A fix that rewrites configuration (tsconfig.json, .eslintrc) can quiet the compiler
        # without touching code: list it beside the score, so a reviewer sees it.
        outside = sorted(
            p.relative_to(cand).as_posix()
            for p in cand.rglob("*")
            if p.is_file()
            and p.name != META
            and p.relative_to(cand).parts[0] != "src"
            and p.name not in ("package.json", "package-lock.json")
        )
        fixes.append((cand.name, arm, tree, False, outside))

    human_files = set(changed_src(before, root / "maintainer")) if args.reference else set()
    print(f"\n## {args.case}: {case.package} ({case.fork}, from {case.pr_branch})\n")
    print("| Fix | Arm | Install | Compiles | Tests | Silencing | src files changed (+/-) | "
          "Same files as maintainer | Other files changed |")  # fmt: skip
    print("|---|---|---|---|---|---|---|---|---|")
    details: list[str] = []
    for label, arm, tree, fallback, outside in fixes:
        r = run_checks(tree, root, fallback=fallback)
        found = silencing.count(before / "src", tree / "src")
        # A tsconfig that switches compiler checks off is silencing too (D-47 amendment)
        config, notes = silencing.config_loosening(before, tree)
        found.update(config)
        if notes:
            outside = [*outside, f"(check: {'; '.join(notes)})"]
        changes = changed_src(before, tree)
        lines = sum(a + b for a, b in changes.values())
        same = f"{len(set(changes) & human_files)} of {len(human_files)}" if human_files else "n/a"
        print(
            f"| {label} | {arm} | {r['install']} | {r.get('check', '-')} | {r.get('tests', '-')} | "
            f"{silencing.summary(found)} | {len(changes)} files, {lines} lines | {same} | "
            f"{', '.join(outside) or 'none'} |"
        )
        if r["detail"]:
            details.append(f"{label}:\n{r['detail']}")
    if details:
        print("\n" + "\n".join(details))
    if not args.keep:
        shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    main()
