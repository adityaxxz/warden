"""Tool definitions the agent can call: argument models, JSON schemas for the LLM, side-effect flag.

Schemas are written by hand (not generated) so every token sent to the model is deliberate
(context budgets, D-04) and they stay inside the JSON-schema subset Gemini and Groq both accept.
A unit test keeps each schema in step with its argument model.
"""

from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from warden.llm.types import ToolSpec


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ReadFileArgs(_Args):
    path: str


class WriteFileArgs(_Args):
    path: str
    content: str


class SearchCodeArgs(_Args):
    query: str


class RunTestsArgs(_Args):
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


class ReadReleaseNotesArgs(_Args):
    page: int = 1


class WaitForCiArgs(_Args):
    branch: str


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


FINISH = "finish"
# Handled by the workflow itself: a durable wait for the check_suite webhook (3.3).
WAIT_FOR_CI = "wait_for_ci"

TOOLS: dict[str, ToolDef] = {
    t.name: t
    for t in [
        ToolDef(
            "read_file",
            "Read a file from the repository.",
            ReadFileArgs,
            _obj(["path"], path=_s("Repository-relative path.")),
            side_effecting=False,
        ),
        ToolDef(
            "write_file",
            "Create or overwrite a file in the working tree with the full new content.",
            WriteFileArgs,
            _obj(
                ["path", "content"],
                path=_s("Repository-relative path."),
                content=_s("Complete new file content."),
            ),
            side_effecting=False,
        ),
        ToolDef(
            "search_code",
            "Find lines containing a text query across the repository.",
            SearchCodeArgs,
            _obj(["query"], query=_s("Plain text to search for (case-sensitive).")),
            side_effecting=False,
        ),
        ToolDef(
            "run_tests",
            "Run the project's test suite on the working tree and report the result.",
            RunTestsArgs,
            _obj([]),
            side_effecting=False,
        ),
        ToolDef(
            "git_push",
            "Commit the working tree and push it to a branch.",
            GitPushArgs,
            _obj(["branch"], branch=_s("Branch name to push to.")),
            side_effecting=True,
        ),
        ToolDef(
            "open_pr",
            "Open a pull request from a pushed branch into the default branch.",
            OpenPrArgs,
            _obj(
                ["branch", "title", "body"],
                branch=_s("Pushed branch to merge from."),
                title=_s("Pull request title."),
                body=_s("Pull request description."),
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
            "Read the upgraded package's release notes from the Renovate PR, one page at a time.",
            ReadReleaseNotesArgs,
            _obj([], page={"type": "integer", "description": "Page number, from 1."}),
            side_effecting=False,
        ),
        ToolDef(
            WAIT_FOR_CI,
            "Wait for CI on the last commit pushed to a branch and report the result.",
            WaitForCiArgs,
            _obj(["branch"], branch=_s("Branch you pushed with git_push.")),
            side_effecting=False,
        ),
        ToolDef(
            FINISH,
            "End the job. Call once the task is done, or when it cannot be done.",
            FinishArgs,
            _obj(
                ["status", "summary"],
                status={"type": "string", "enum": ["succeeded", "failed"]},
                summary=_s("What was done, or why it could not be done."),
            ),
            side_effecting=False,
        ),
    ]
}


def tool_specs() -> list[ToolSpec]:
    return [t.spec() for t in TOOLS.values()]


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
