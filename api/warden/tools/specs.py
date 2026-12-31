"""Tool definitions the agent can call: argument models, JSON schemas for the LLM, side-effect flag.

Schemas are written by hand (not generated) so every token sent to the model is deliberate
(context budgets, D-04) and they stay inside the JSON-schema subset Gemini and Groq both accept.
A unit test keeps each schema in step with its argument model.
"""

from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from warden.llm.types import ToolSpec


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ReadFileArgs(_Args):
    path: str
    # D-58: part of a file, 1-based and inclusive; both optional
    start_line: int | None = Field(default=None, ge=1)
    end_line: int | None = Field(default=None, ge=1)


class WriteFileArgs(_Args):
    path: str
    content: str


class SearchCodeArgs(_Args):
    query: str


class RunCommandArgs(_Args):
    command: str


class RunTestsArgs(_Args):
    pass


class CheckBehaviourArgs(_Args):
    pass


class GitPushArgs(_Args):
    branch: str


class OpenPrArgs(_Args):
    branch: str
    title: str
    body: str


class PostCommentArgs(_Args):
    pr_number: int
    body: str


class ReplaceInFileArgs(_Args):
    path: str
    old_text: str
    new_text: str


class ReadReleaseNotesArgs(_Args):
    page: int = 1


class ReadGuideArgs(_Args):
    section: int = 0


class ApiLookupArgs(_Args):
    name: str


class WaitForCiArgs(_Args):
    branch: str


class ResolveItemArgs(_Args):
    status: Literal["done", "no_change", "give_up"]
    reason: str


class FinishArgs(_Args):
    status: Literal["succeeded", "failed"]
    summary: str


@dataclass(frozen=True)
class ToolDef:
    name: str
    description: str
    args_model: type[_Args]
    parameters: dict[str, Any]
    # Changes something outside the workspace (remote branch, PR, comment). Needs an
    # idempotency key, and the policy gate denies unknown side-effecting tools (2.2).
    side_effecting: bool

    def spec(self) -> ToolSpec:
        return ToolSpec(name=self.name, description=self.description, parameters=self.parameters)


def _obj(required: list[str], **props: dict[str, Any]) -> dict[str, Any]:
    return {"type": "object", "properties": props, "required": required}


def _s(description: str) -> dict[str, Any]:
    return {"type": "string", "description": description}


def _i(description: str) -> dict[str, Any]:
    return {"type": "integer", "description": description}


FINISH = "finish"
# Item phase only (D-37): the model reports that its current work-order group is finished.
RESOLVE_ITEM = "resolve_item"
RUN_COMMAND = "run_command"  # D-66: only for jobs with `AgentTask.commands`
CHECK_BEHAVIOUR = "check_behaviour"  # D-40: only for jobs with a behaviour snapshot
# Handled by the workflow itself: a durable wait for the check_suite webhook (3.3).
WAIT_FOR_CI = "wait_for_ci"

TOOLS: dict[str, ToolDef] = {
    t.name: t
    for t in [
        ToolDef(
            "read_file",
            "Read a file from the repository, or some of its lines. A long file is shown in parts.",
            ReadFileArgs,
            _obj(
                ["path"],
                path=_s("Path in the repo."),
                start_line=_i("First line to show (optional)."),
                end_line=_i("Last line to show (optional)."),
            ),
            side_effecting=False,
        ),
        ToolDef(
            "write_file",
            "Create or overwrite a file with its full content.",
            WriteFileArgs,
            _obj(
                ["path", "content"],
                path=_s("Path in the repo."),
                content=_s("Full file content."),
            ),
            side_effecting=False,
        ),
        ToolDef(
            "replace_in_file",
            "Replace one unique piece of text in a file. Prefer this for edits.",
            ReplaceInFileArgs,
            _obj(
                ["path", "old_text", "new_text"],
                path=_s("Path in the repo."),
                old_text=_s("Exact text; must be unique in the file."),
                new_text=_s("Replacement text."),
            ),
            side_effecting=False,
        ),
        ToolDef(
            "search_code",
            "Find lines containing a text query across the repository.",
            SearchCodeArgs,
            _obj(["query"], query=_s("Exact text (case-sensitive).")),
            side_effecting=False,
        ),
        ToolDef(
            "run_tests",
            "Run the test suite (typecheck plus tests).",
            RunTestsArgs,
            _obj([]),
            side_effecting=False,
        ),
        ToolDef(
            RUN_COMMAND,
            "Run one shell command in the repository's root (bash, no input, 2 minutes) and read "
            "its output: a build, a script of the project, or a small experiment with node. File "
            "changes are put back afterwards, except in .warden-scratch/, so join steps that need "
            "each other with &&. Edit files with write_file and replace_in_file.",
            RunCommandArgs,
            _obj(["command"], command=_s("The command, e.g. npm run build && node dist/cli.js.")),
            side_effecting=False,
        ),
        ToolDef(
            "git_push",
            "Commit the working tree and push it to a branch.",
            GitPushArgs,
            _obj(["branch"], branch=_s("Branch to push to.")),
            side_effecting=True,
        ),
        ToolDef(
            "open_pr",
            "Open a pull request from a pushed branch.",
            OpenPrArgs,
            _obj(
                ["branch", "title", "body"],
                branch=_s("Pushed branch."),
                title=_s("Pull request title."),
                body=_s("Description."),
            ),
            side_effecting=True,
        ),
        ToolDef(
            "post_comment",
            "Post a comment on a pull request.",
            PostCommentArgs,
            _obj(
                ["pr_number", "body"],
                pr_number={"type": "integer", "description": "Pull request number."},
                body=_s("Comment text."),
            ),
            side_effecting=True,
        ),
        ToolDef(
            "read_release_notes",
            "Read the upgrade's release notes, one page at a time.",
            ReadReleaseNotesArgs,
            _obj([], page={"type": "integer", "description": "Page number, from 1."}),
            side_effecting=False,
        ),
        ToolDef(
            "read_guide",
            "Read a section of the package's official migration guide (0 lists sections).",
            ReadGuideArgs,
            _obj([], section={"type": "integer", "description": "Section number."}),
            side_effecting=False,
        ),
        ToolDef(
            "api_lookup",
            "Find a name's declarations in the new version's type definitions.",
            ApiLookupArgs,
            _obj(["name"], name=_s("One identifier, e.g. partial.")),
            side_effecting=False,
        ),
        ToolDef(
            CHECK_BEHAVIOUR,
            "Rerun Warden's behaviour probes on your current code; lists what still behaves "
            "differently from the old version.",
            CheckBehaviourArgs,
            _obj([]),
            side_effecting=False,
        ),
        ToolDef(
            WAIT_FOR_CI,
            "Wait for CI on your last push to a branch.",
            WaitForCiArgs,
            _obj(["branch"], branch=_s("Branch you pushed.")),
            side_effecting=False,
        ),
        ToolDef(
            RESOLVE_ITEM,
            "Report the current work-order group as done, no change needed, or given up.",
            ResolveItemArgs,
            _obj(
                ["status", "reason"],
                status={"type": "string", "enum": ["done", "no_change", "give_up"]},
                reason=_s("Short reason."),
            ),
            side_effecting=False,
        ),
        ToolDef(
            FINISH,
            "End the job: when done, or when it cannot be done.",
            FinishArgs,
            _obj(
                ["status", "summary"],
                status={"type": "string", "enum": ["succeeded", "failed"]},
                summary=_s("What was done, or why not."),
            ),
            side_effecting=False,
        ),
    ]
}


# What read_file was before D-58. The rule-retention eval's episodes keep offering exactly this, so
# their prompts, and results before and after D-58, stay comparable.
WHOLE_FILE_READ = ToolSpec(
    name="read_file",
    description="Read a file from the repository.",
    parameters=_obj(["path"], path=_s("Path in the repo.")),
)


def tool_specs(
    only: frozenset[str] | None = None, *, behaviour: bool = False, commands: bool = False
) -> list[ToolSpec]:
    """Specs for the agent loop (every tool except `resolve_item`; `check_behaviour` only with a
    behaviour snapshot, `run_command` only with `commands`), or for `only` these tools."""
    if only is not None:
        return [t.spec() for t in TOOLS.values() if t.name in only]
    hidden = {RESOLVE_ITEM}
    if not behaviour:
        hidden.add(CHECK_BEHAVIOUR)
    if not commands:
        hidden.add(RUN_COMMAND)
    return [t.spec() for t in TOOLS.values() if t.name not in hidden]


class ToolArgsError(Exception):
    """The model called an unknown tool or sent arguments that do not fit its schema."""


def parse_args(name: str, raw: dict[str, Any]) -> _Args:
    tool = TOOLS.get(name)
    if tool is None:
        raise ToolArgsError(f"unknown tool '{name}'. Available: {', '.join(TOOLS)}")
    try:
        return tool.args_model.model_validate(raw)
    except ValidationError as e:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in err['loc']) or 'arguments'}: {err['msg']}"
            for err in e.errors()
        )
        raise ToolArgsError(f"invalid arguments for {name}: {problems}") from None
