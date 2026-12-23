"""Packages the code imports but package.json does not list (D-59).

Node finds any package that happens to sit in node_modules, also one that only another package
needs. The tests then pass here and the project breaks for whoever installs it: a chokidar fix
that passed tests and CI required `minimatch`, present only through a development tool, and
crashed on a production install (practice run, 2026-12-23).

Only imports the job added are looked at, and only packages that are installed without being
listed: a name that is not installed fails the compile or the tests by itself, or is a path alias.
"""

import json
import re
from collections.abc import Callable

from warden.upgrade.imports import package_of

CODE = re.compile(r"\.[cm]?[jt]sx?$")
TEST = re.compile(r"(^|/)(tests?|__tests__|__mocks__|e2e)/|\.(test|spec)\.|\.d\.[cm]?ts$")
_COMMENT = re.compile(r"/\*[\s\S]*?\*/|^[ \t]*//[^\n]*", re.MULTILINE)
_IMPORT = re.compile(
    r"""\b(?:import|export)\s+(?P<type>type\s+(?!from\b))?[^'";]*?\bfrom\s*['"](?P<a>[^'"]+)['"]"""
    r"""|\bimport\s*['"](?P<b>[^'"]+)['"]"""
    r"""|\b(?:require|import)\s*\(\s*['"](?P<c>[^'"]+)['"]\s*\)"""
)
_NAME = re.compile(r"(@[a-z0-9~][\w.~-]*/)?[a-z0-9~][\w.~-]*")
# Node's own modules, importable without the node: prefix
_BUILTIN = frozenset(
    [
        "assert",
        "async_hooks",
        "buffer",
        "child_process",
        "cluster",
        "console",
        "constants",
        "crypto",
        "dgram",
        "diagnostics_channel",
        "dns",
        "domain",
        "events",
        "fs",
        "http",
        "http2",
        "https",
        "inspector",
        "module",
        "net",
        "os",
        "path",
        "perf_hooks",
        "process",
        "punycode",
        "querystring",
        "readline",
        "repl",
        "stream",
        "string_decoder",
        "sys",
        "timers",
        "tls",
        "trace_events",
        "tty",
        "url",
        "util",
        "v8",
        "vm",
        "wasi",
        "worker_threads",
        "zlib",
    ]
)
_GROUPS = ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies")


def imported_packages(source: str) -> set[str]:
    """Packages a source file loads when it runs (type-only imports disappear in the build)."""
    out: set[str] = set()
    for m in _IMPORT.finditer(_COMMENT.sub("", source)):
        if m["type"]:
            continue
        name = package_of(m["a"] or m["b"] or m["c"])
        if name and _NAME.fullmatch(name) and name not in _BUILTIN:
            out.add(name)
    return out


def declared_packages(manifest: str) -> set[str]:
    """Everything one package.json lists, and its own name (a project may import itself)."""
    try:
        data = json.loads(manifest)
    except ValueError:
        return set()
    if not isinstance(data, dict):
        return set()
    names = {str(data.get("name", ""))}  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
    for group in _GROUPS:
        found = data.get(group)  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        if isinstance(found, dict):
            names |= {str(k) for k in found}  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
    return names


def manifests_for(path: str) -> list[str]:
    """The package.json files that apply to a source file: its folder's and every parent's."""
    parts = path.split("/")[:-1]
    return ["/".join([*parts[:n], "package.json"]) for n in range(len(parts), -1, -1)]


def undeclared(
    files: dict[str, str], before: Callable[[str], str], read: Callable[[str], str]
) -> dict[str, str]:
    """{package: file} for packages the written `files` newly import that no applicable
    package.json lists. `before` gives a file's original text, `read` its current text ("" when
    there is none)."""
    out: dict[str, str] = {}
    for path, text in sorted(files.items()):
        if not CODE.search(path) or TEST.search(path):
            continue
        added = imported_packages(text) - imported_packages(before(path))
        if not added:
            continue
        listed: set[str] = set()
        for manifest in manifests_for(path):
            listed |= declared_packages(files.get(manifest) or read(manifest))
        if not listed:  # no readable package.json: nothing to compare with
            continue
        for name in sorted(added - listed):
            out.setdefault(name, path)
    return out


def refusal(found: dict[str, tuple[str, str]]) -> str:
    """{package: (file, installed version)} -> why the push was not made, and what to do."""
    lines = "\n".join(
        f'- {path} imports {name}: add "{name}": "^{version}" to "dependencies"'
        for name, (path, version) in found.items()
    )
    return (
        "not pushed: the code now imports packages that package.json does not list. They are here "
        "only because another package needs them, so the project would crash where it is installed "
        f"normally:\n{lines}\nEither do that in package.json, or use what the project already "
        "has. Then run_tests and git_push again."
    )
