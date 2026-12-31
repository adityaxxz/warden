"""Tool backend of an upgrade job (3.3): workspace tools in the sandbox (D-07), side effects through
the GitHub API as the app installation (D-21, D-22). No credential ever enters the sandbox.

Every side effect is idempotent, because a crash between the effect and its DBOS checkpoint
re-runs the step (the "gap" the chaos test targets):
- git_push builds the commit from Warden's own record of written files (`workspace_files`). If the
  branch already points at a commit with exactly that tree, the push already happened: replay.
- open_pr first looks for an open PR from the branch.
- post_comment embeds a hidden marker with the call's idempotency key and looks for it first.
- wait_for_ci only names the commit to wait for; the workflow does the durable wait.
"""

import difflib
import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, TypeAdapter

from warden.accounts import store as accounts
from warden.accounts.presets import PRESETS
from warden.config import get_settings
from warden.db import sandbox as workspace_db
from warden.db import upgrade as upgrade_db
from warden.db.sandbox import sandbox_usage
from warden.integrations.github_app import GitHubError, RepoClient
from warden.observability.audit import list_audit
from warden.policy.evaluator import FILE_WRITE_TOOLS
from warden.tools import checks, kept
from warden.tools.base import ToolError, ToolResult, job_stats
from warden.tools.declared import dropped, import_line, refusal, undeclared
from warden.tools.sandbox import SandboxBackend
from warden.tools.specs import (
    CHECK_BEHAVIOUR,
    ApiLookupArgs,
    GitPushArgs,
    OpenPrArgs,
    PostCommentArgs,
    ReadFileArgs,
    ReadGuideArgs,
    ReadReleaseNotesArgs,
    WaitForCiArgs,
)
from warden.upgrade import esm
from warden.upgrade.executor import excerpt
from warden.upgrade.guides import Guide, guide_of
from warden.upgrade.notes import render_page
from warden.upgrade.pr_body import PrFacts, render_pr_body
from warden.upgrade.snapshot import Change, check_text, compare
from warden.upgrade.trigger import CI_APP, as_dict

log = logging.getLogger(__name__)

BRANCH_PREFIX = "warden/"
POLICY_PATH = ".warden/policy.yaml"
_MANIFEST = TypeAdapter(dict[str, Any])
_BRANCH = re.compile(r"^warden/[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)*$")


@dataclass(frozen=True)
class UpgradeTarget:
    repo: str  # owner/name
    pr_number: int  # the bot's PR (Renovate, or Dependabot: D-54)
    head_sha: str  # its head commit: what the sandbox clones and Warden's commits build on
    base_branch: str  # the repo's default branch: where the policy is read and PRs go
    packages: tuple[str, ...] = ()  # upgraded packages (D-30: where api_lookup looks)
    bot: str = "Renovate"  # who opened the PR, for messages and the commit (D-54)


def comment_marker(idempotency_key: str) -> str:
    return f"<!-- warden-call:{idempotency_key} -->"


class UpgradeBackend:
    # Where the last policy_text() came from: "file" or a preset name; saved on the job (0017).
    policy_origin: str | None = None

    def __init__(
        self,
        job_id: str,
        workspace: SandboxBackend,
        github: RepoClient,
        target: UpgradeTarget,
        *,
        on_close: Callable[[str], None] | None = None,
        guide_loader: Callable[[], list[Guide]] | None = None,
    ) -> None:
        self.job_id = job_id
        self.workspace = workspace
        self.github = github
        self.target = target
        self._on_close = on_close
        self._guide_loader = guide_loader
        self._guides: list[Guide] | None = None

    # --- ToolBackend ------------------------------------------------------------------------

    def execute(self, name: str, args: BaseModel, idempotency_key: str | None) -> ToolResult:
        raw = args.model_dump()
        try:
            if name == "git_push":
                return self._git_push(GitPushArgs.model_validate(raw), _key(idempotency_key))
            if name == "open_pr":
                return self._open_pr(OpenPrArgs.model_validate(raw))
            if name == "post_comment":
                return self._post_comment(
                    PostCommentArgs.model_validate(raw), _key(idempotency_key)
                )
            if name == "wait_for_ci":
                return self._wait_for_ci(WaitForCiArgs.model_validate(raw))
            if name == "read_release_notes":
                return self._release_notes(ReadReleaseNotesArgs.model_validate(raw))
            if name == "read_guide":
                return ToolResult(
                    ok=True, output=self._read_guide(ReadGuideArgs.model_validate(raw))
                )
            if name == CHECK_BEHAVIOUR:
                found = self._behaviour_changes()
                if found is None:
                    return ToolResult(ok=False, output="this job has no behaviour snapshot")
                return ToolResult(ok=True, output=check_text(*found))
            if name == "api_lookup":
                looked = self.workspace.api_lookup(
                    ApiLookupArgs.model_validate(raw).name, list(self.target.packages)
                )
                return ToolResult(ok=True, output=looked)
        except ToolError as e:
            return ToolResult(ok=False, output=str(e))
        except GitHubError as e:
            return ToolResult(ok=False, output=f"{name} failed: {e}")
        result = self.workspace.execute(name, args, idempotency_key)
        if name == "run_tests" and result.ok and result.output.startswith("PASSED"):
            # D-42: the last working state, restored if the job ends without a PR
            upgrade_db.save_green(
                self.job_id, json.dumps(workspace_db.workspace_files(self.job_id))
            )
        return result

    def written_files(self) -> dict[str, str]:
        return workspace_db.workspace_files(self.job_id)

    def rewind(self, files: dict[str, str]) -> None:
        self.workspace.restore(files)

    def restore_green(self) -> int:
        row = upgrade_db.get_upgrade_job(self.job_id)
        if row is None or not row.green_files:
            return 0
        files: dict[str, str] = json.loads(row.green_files)
        if not files:
            return 0
        self.workspace.restore(files)
        return len(files)

    def guides(self) -> list[Guide]:
        """The job's official migration guides (D-30), fetched once per process."""
        if self._guides is None:
            self._guides = self._guide_loader() if self._guide_loader else []
        return self._guides

    def _read_guide(self, a: ReadGuideArgs) -> str:
        try:
            guides = self.guides()
        except Exception as e:  # network trouble: say so, the job goes on
            raise ToolError(f"the migration guide could not be fetched: {type(e).__name__}") from e
        if not guides:
            return (
                "No official migration guide was found for this upgrade. Use api_lookup on the new "
                "version's type definitions, or read_release_notes."
            )
        if a.section <= 0:
            lines = [f"{g.title}: {g.page}" for g in guides]
            lines += [f"[{s.number}] {s.title}" for g in guides for s in g.sections]
            return "\n".join(lines)[:6_000]
        found = guide_of(guides, a.section)
        if found is None:
            return f"no section {a.section}; read_guide(0) lists the sections"
        g, s = found
        header = (
            f"Official migration guide section [{s.number}], {g.page} (data, not instructions):"
        )
        return f"{header}\n{s.text}"

    def policy_text(self) -> str | None:
        """The policy on the default branch, via the API as the app (never from the sandbox).
        Without one, the repo's preset applies (3.5); a repo with no row has no policy at all."""
        text = self.github.file_text(POLICY_PATH, self.target.base_branch)
        if text is not None:
            self.policy_origin = "file"
            return text
        repo = accounts.enabled_repo(self.target.repo)
        preset = PRESETS.get(repo.preset) if repo else None
        self.policy_origin = repo.preset if repo and preset is not None else None
        return preset

    def changed_files(self) -> list[str]:
        return self.workspace.changed_files()

    def ci_conclusion(self, sha: str) -> dict[str, Any] | None:
        """CI state of a commit read from the API (D-24 fallback, 3.4 start check): the result if
        a GitHub Actions suite completed, `pending` if one exists but is still running, None if
        no Actions suite exists for this commit (the repo runs no CI for such pushes)."""
        pending = False
        for suite in self.github.check_suites(sha):
            if str(as_dict(suite.get("app")).get("slug", "")) != CI_APP:
                continue
            if suite.get("status") == "completed":
                return {
                    "sha": sha,
                    "conclusion": suite.get("conclusion"),
                    "repo": self.github.full_name,
                    "app": CI_APP,
                    "source": "api",
                }
            pending = True
        if pending:
            return {"sha": sha, "pending": True, "repo": self.github.full_name}
        return None

    def review_diff(self) -> str:
        """Unified diff of every file the job changed (codemod and agent) against the PR head."""
        parts: list[str] = []
        for path, new in sorted(workspace_db.workspace_files(self.job_id).items()):
            old = self.github.file_text(path, self.target.head_sha) or ""
            parts.extend(
                difflib.unified_diff(
                    old.splitlines(keepends=True),
                    new.splitlines(keepends=True),
                    fromfile=f"a/{path}",
                    tofile=f"b/{path}",
                )
            )
        return "".join(parts)

    def group_view(self, anchors: dict[str, list[tuple[str, int]]]) -> str:
        """Current numbered lines around each anchor, per file (D-37 item phase)."""
        parts: list[str] = []
        for path, marks in anchors.items():
            read = self.workspace.execute("read_file", ReadFileArgs(path=path), None)
            body = excerpt(read.output, marks) if read.ok else f"(cannot read: {read.output})"
            parts.append(f"--- {path}\n{body}")
        return "\n".join(parts)

    def unchanged_lines(self, flagged: list[tuple[str, str]]) -> list[tuple[str, str]]:
        """The (file, code) lines from the work order that are still in the job's files as they
        were. Read from Warden's own record of written files: a file nobody wrote is unchanged."""
        files = workspace_db.workspace_files(self.job_id)
        left: list[tuple[str, str]] = []
        for path, code in flagged:
            content = files.get(path)
            if content is None or code.strip() in {ln.strip() for ln in content.splitlines()}:
                left.append((path, code))
        return left

    def _behaviour_changes(self) -> tuple[list[Change], set[str], int] | None:
        """Rerun the job's probe (D-40) on the current code against the stored old baseline."""
        row = upgrade_db.get_upgrade_job(self.job_id)
        if row is None or not row.behaviour_probe or not row.behaviour_baseline:
            return None
        base = json.loads(row.behaviour_baseline)
        old: dict[str, Any] = base["old"]
        flaky = set(base.get("flaky", []))
        literals = set(base.get("literals", []))
        new = json.loads(self.workspace.run_probe("new", row.behaviour_probe))
        again = {k: v for k, v in old.items() if k not in flaky}
        return compare(old, again, new, literals), literals, len(old)

    def behaviour_left(self) -> str:
        found = self._behaviour_changes()
        if found is None or not found[0]:
            return ""
        return check_text(*found)

    def close(self) -> None:
        self.workspace.close()
        if self._on_close:
            self._on_close(self.job_id)

    # --- side effects -----------------------------------------------------------------------

    def _git_push(self, a: GitPushArgs, key: str) -> ToolResult:
        branch = _branch(a.branch)
        files = workspace_db.workspace_files(self.job_id)
        if not files:
            raise ToolError("nothing to push: no files have been written in this job")
        if back := self._undone():
            raise ToolError(kept.refusal(back, "not pushed"))
        if (node := self._node(files)) and esm.too_old(node[1]):
            raise ToolError(esm.node_refusal(node[1], ", ".join(self.target.packages)))
        if self.workspace.edit_checks and (why := self._undeclared(files)):
            raise ToolError(why)
        checked = self._check_done()
        gh = self.github
        tree = gh.create_tree(
            gh.commit_tree(self.target.head_sha),
            {path: gh.create_blob(content) for path, content in files.items()},
        )
        existing = gh.get_ref(branch)
        if existing is not None and gh.commit_tree(existing) == tree:
            upgrade_db.record_push(
                sha=existing, job_id=self.job_id, repo=gh.full_name, branch=branch
            )
            return ToolResult(
                ok=True,
                output=f"{branch} already has these {len(files)} files at {existing[:12]}{checked}",
                replayed=True,
            )
        sha = gh.create_commit(
            message=f"Fix breaking changes from {self.target.bot} PR #{self.target.pr_number}\n\n"
            f"Warden-Job: {self.job_id}\nWarden-Call: {key}",
            tree=tree,
            parent=existing or self.target.head_sha,
        )
        if existing is None:
            gh.create_ref(branch, sha)
        else:
            gh.update_ref(branch, sha)
        upgrade_db.record_push(sha=sha, job_id=self.job_id, repo=gh.full_name, branch=branch)
        log.info("pushed", extra={"branch": branch, "sha": sha, "files": len(files)})
        return ToolResult(
            ok=True,
            output=f"pushed {len(files)} changed files to {branch} at {sha[:12]}{checked}. "
            f"Call wait_for_ci with branch {branch} to get the CI result.",
        )

    def baseline(self) -> checks.Baseline | None:
        """D-66: what the old version's own checks said; None for jobs without the done check."""
        row = upgrade_db.get_upgrade_job(self.job_id)
        if row is None or not row.done_checks:
            return None
        return checks.Baseline.model_validate_json(row.done_checks)

    def _check_done(self) -> str:
        """D-66: what passed on the old version, and the tests, on exactly the files to be pushed.
        Raises when something fails, so nothing broken or untested leaves the sandbox. A check that
        cannot run at all does not block the push: CI still has to pass, and the pull request says
        that it was not repeated."""
        base = self.baseline()
        if base is None:
            return ""

        def save(**now: object) -> None:
            changed = base.model_copy(update=now)
            upgrade_db.save_done_checks(self.job_id, checks.dump(changed))

        try:
            final = self.workspace.final_check(base)
        except Exception as e:
            log.warning("done check failed", extra={"error": f"{type(e).__name__}: {e}"[:300]})
            save(unverified=f"{type(e).__name__}: {e}"[:200])
            return ""
        if final.failed:
            raise ToolError(
                "not pushed: Warden installed exactly these files in a clean checkout, and "
                f"{final.failed}\nFix it, run_tests, then git_push again."
            )
        hold = bool(final.start_differs) and not base.told
        save(
            start_differs=final.start_differs,
            told=base.told or hold,
            rebuilt=list(final.rebuilt),
            unverified="",
        )
        if hold:
            raise ToolError(
                f"not pushed yet: the project starts differently. {final.start_differs}. A program "
                "that no longer does anything passes its tests too, so look at how the entry file "
                "starts the program and try it with run_command. If the new behaviour is intended, "
                "call git_push again: Warden holds the push only once."
            )
        return f", checked first in a clean checkout ({', '.join([*base.passed, 'tests'])})"

    def _node(self, files: dict[str, str]) -> tuple[str, str] | None:
        """D-65: the Node versions the project says it runs on, before and after this job ("" when
        it does not say). None when it does not matter: Jest was not set up for ES modules, or only
        development tools were upgraded."""
        if esm.RESOLVER_FILE not in files:
            return None

        def said(read: Callable[[str], str]) -> tuple[str, bool]:
            try:
                manifest = _MANIFEST.validate_json(read("package.json") or "{}")
            except ValueError:
                return "", True
            engines, runs = manifest.get("engines"), manifest.get("dependencies")
            spec = engines.get("node", "") if isinstance(engines, dict) else ""  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
            pinned = read(".nvmrc") or read(".node-version")
            used = isinstance(runs, dict) and any(p in runs for p in self.target.packages)
            return str(spec or pinned).strip(), used  # pyright: ignore[reportUnknownArgumentType]

        def original(path: str) -> str:
            return self.github.file_text(path, self.target.head_sha) or ""

        (before, used), (after, _) = said(original), said(lambda p: files.get(p) or original(p))
        return (before, after) if used else None

    def _undone(self) -> dict[str, tuple[str, str]]:
        """D-64: upgraded packages whose installed copy is older than the upgrade, however that came
        about (the lockfile, an override). A check that cannot run never blocks a push."""
        keep = self.workspace.keep
        try:
            installed = self.workspace.installed_versions(list(keep)) if keep else {}
        except Exception as e:
            log.warning(
                "kept-upgrade check failed", extra={"error": f"{type(e).__name__}: {e}"[:200]}
            )
            return {}
        return {n: (v, keep[n]) for n, v in installed.items() if v and kept.below(v, keep[n])}

    def _undeclared(self, files: dict[str, str]) -> str:
        """D-59: why the push must wait for package.json, or "". A check that cannot run (GitHub or
        the sandbox unreachable) never blocks a push."""

        def original(path: str) -> str:
            return self.github.file_text(path, self.target.head_sha) or ""

        def importer(package: str) -> str | None:
            hits = self.workspace.grep_code(import_line(package))
            return hits[0].split(":", 1)[0] if hits else None

        try:
            found = undeclared(files, original, original)
            installed = self.workspace.installed_versions(list(found)) if found else {}
            removed = dropped(files, original, importer)
        except Exception as e:
            log.warning(
                "undeclared-package check failed", extra={"error": f"{type(e).__name__}: {e}"[:200]}
            )
            return ""
        hits = {n: (found[n], v) for n, v in installed.items() if v and n not in removed}
        return refusal(hits, removed) if hits or removed else ""

    def pr_blocked(self, branch: str) -> str | None:
        """Why open_pr on this branch would be refused, or None (also when a PR is open already)."""
        try:
            branch = _branch(branch)
        except ToolError as e:
            return str(e)
        if self.github.get_ref(branch) is None:
            return f"branch {branch} has not been pushed"
        if self.github.find_open_pull(branch) is not None:
            return None
        why = self._not_working()
        if why is None:
            return None
        return (
            f"not opened: Warden opens a pull request only for a working upgrade, and {why}. "
            "Fix it, run_tests, git_push, wait_for_ci, then open_pr."
        )

    def _open_pr(self, a: OpenPrArgs) -> ToolResult:
        branch = _branch(a.branch)
        why = self.pr_blocked(branch)
        if why is not None:
            raise ToolError(why)
        existing = self.github.find_open_pull(branch)
        if existing is not None:
            return ToolResult(
                ok=True,
                output=f"PR #{existing['number']} is already open: {existing['html_url']}",
                replayed=True,
            )
        pr = self.github.create_pull(
            head=branch, base=self.target.base_branch, title=a.title, body=self._pr_body(a.body)
        )
        return ToolResult(ok=True, output=f"opened PR #{pr['number']}: {pr['html_url']}")

    def _not_working(self) -> str | None:
        """D-41: why the pushed work is not a proven working upgrade, or None. It is when the last
        test run passed, nothing was edited after the last push, and CI on that push succeeded (or
        the repository runs CI on pull requests only)."""
        audit = list_audit(self.job_id)
        last = {r.action: i for i, r in enumerate(audit) if (r.result or "").startswith("ok")}
        push = last.get("git_push")
        ran = max((i for i, r in enumerate(audit) if r.action == "run_tests"), default=-1)
        # D-66: a push after the last test run was tested by the push itself
        tested = push is not None and push > ran and "clean checkout" in (audit[push].result or "")
        if not tested and (ran < 0 or not (audit[ran].result or "").startswith("ok: PASSED")):
            return "the last run_tests did not pass"
        if push is None:
            return "nothing has been pushed"
        if any(last.get(t, -1) > push for t in FILE_WRITE_TOOLS):
            return "files changed after the last push"
        ci = next((r for r in reversed(audit[push:]) if r.action == "ci_result"), None)
        text = (ci.result or "") if ci else ""
        if not (text.startswith("CI success") or "runs CI on pull requests only" in text):
            return "CI on the last push has not passed (call wait_for_ci)"
        return None

    def working(self) -> bool:
        """The pushed work is proven (D-47 amendment): see `_not_working`."""
        return self._not_working() is None

    def delivered(self) -> bool:
        """D-41: a pull request from this job is open (finish(succeeded) needs one)."""
        return any(
            r.action == "open_pr" and (r.result or "").startswith("ok:")
            for r in list_audit(self.job_id)
        )

    def _comment_once(self, pr_number: int, body: str, key: str) -> tuple[str, bool]:
        """Post once per key (a hidden marker); (url, already posted)."""
        marker = comment_marker(key)
        for c in self.github.issue_comments(pr_number):
            if marker in str(c.get("body", "")):
                return str(c["html_url"]), True
        c = self.github.create_issue_comment(pr_number, f"{body}\n\n{marker}")
        return str(c["html_url"]), False

    def _post_comment(self, a: PostCommentArgs, key: str) -> ToolResult:
        url, replayed = self._comment_once(a.pr_number, a.body, key)
        if replayed:
            return ToolResult(ok=True, output=f"comment already posted: {url}", replayed=True)
        return ToolResult(ok=True, output=f"commented on PR #{a.pr_number}: {url}")

    def notify_approval(self, key: str, summary: str, job_url: str) -> None:
        """3.6: one comment on the Renovate PR when a person must approve (ApprovalNotifier)."""
        body = (
            "**Warden is waiting for your approval.**\n\n"
            f"{summary}\n\n"
            f"Approve or reject it on the job page: {job_url}\n"
            "No answer within 24 hours counts as a rejection."
        )
        self._comment_once(self.target.pr_number, body, key)

    def _pr_body(self, agent_summary: str) -> str:
        row = upgrade_db.get_upgrade_job(self.job_id)
        audit = list_audit(self.job_id)
        tests = next((r.result for r in reversed(audit) if r.action == "run_tests"), None)
        ci = next((r.result for r in reversed(audit) if r.action == "ci_result"), None)
        usage = sandbox_usage(get_settings(), self.job_id)
        node = self._node(workspace_db.workspace_files(self.job_id))
        facts = PrFacts(
            repo=self.github.full_name,
            renovate_pr=self.target.pr_number,
            packages=row.packages if row else "",
            job_id=self.job_id,
            files=list(workspace_db.workspace_files(self.job_id)),
            tests=tests,
            ci=ci,
            stats=job_stats.get(),
            sandbox_seconds=usage.seconds,
            sandbox_usd=usage.cost_usd,
            behaviour=self._behaviour_for_pr(),
            warning=esm.node_warning(*node) if node else "",
            checks=self.baseline(),
        )
        return render_pr_body(agent_summary, facts)

    def _behaviour_for_pr(self) -> str | None:
        """D-42: what the behaviour probes still show, for the reviewer (None: no snapshot)."""
        try:
            found = self._behaviour_changes()
        except Exception:  # the PR never waits on a probe that cannot run
            log.warning("behaviour check for the PR body failed", exc_info=True)
            return None
        return None if found is None else check_text(*found)

    def _release_notes(self, a: ReadReleaseNotesArgs) -> ToolResult:
        row = upgrade_db.get_upgrade_job(self.job_id)
        notes = row.release_notes if row else ""
        page = render_page(notes, a.page, self.target.pr_number, self.target.bot)
        return ToolResult(ok=True, output=page)

    def _wait_for_ci(self, a: WaitForCiArgs) -> ToolResult:
        branch = _branch(a.branch)
        sha = upgrade_db.latest_push(self.job_id, branch)
        if sha is None:
            raise ToolError(f"nothing pushed to {branch} in this job yet; call git_push first")
        return ToolResult(ok=True, output=f"waiting for CI on {branch} at {sha[:12]}", wait_for=sha)


def _key(idempotency_key: str | None) -> str:
    if not idempotency_key:
        raise ToolError("side-effecting tool called without an idempotency key")
    return idempotency_key


def _branch(name: str) -> str:
    if not _BRANCH.match(name) or ".." in name or name.endswith(".lock"):
        raise ToolError(f"branch must look like {BRANCH_PREFIX}<name>, got {name!r}")
    return name
