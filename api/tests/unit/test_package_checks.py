"""D-59: undeclared packages, and what changed in the upgraded package."""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from warden.tools.declared import (
    dropped,
    import_line,
    imported_packages,
    manifests_for,
    refusal,
    undeclared,
)
from warden.upgrade.changes import (
    CHANGES,
    CHANGES_CHARS,
    ChangeFacts,
    NameChange,
    PackageChange,
    changes_summary,
    parse_changes_facts,
    render_changes,
)

# --- undeclared packages ----------------------------------------------------------------------


def test_imports_are_read_from_code_not_from_comments_types_or_paths() -> None:
    source = """
import a from 'alpha';
import type {T} from 'only-types';
import {type X, y} from "@scope/beta/deep/path";
import 'side-effect';
import type from 'named-type';
// import z from 'commented-out'
/* const q = require('in-a-block');
   import r from 'also-in-a-block'; */
const m = require('needed');
const fs = require('fs'), p = require('node:path');
export {q} from 'passed-on';
export * from './local';
const lazy = await import('loaded-late');
import i from '@/alias/x';
"""
    assert imported_packages(source) == {
        "alpha",
        "@scope/beta",
        "side-effect",
        "named-type",
        "needed",
        "passed-on",
        "loaded-late",
    }


def test_only_new_unlisted_imports_in_shipped_code_count() -> None:
    manifests = {
        "package.json": '{"name": "root", "devDependencies": {"tool": "1"}}',
        "packages/app/package.json": '{"name": "app", "dependencies": {"listed": "1"}}',
    }
    before = {"packages/app/src/a.ts": "import old from 'was-there';\n"}
    files = {
        "packages/app/src/a.ts": "import old from 'was-there';\nimport l from 'listed';\n"
        "import t from 'tool';\nimport me from 'app';\nimport n from 'new-one';\n",
        "packages/app/src/a.test.ts": "import x from 'test-only';\n",
        "README.md": "import y from 'docs';\n",
    }
    found = undeclared(files, lambda p: before.get(p, ""), lambda p: manifests.get(p, ""))
    assert found == {"new-one": "packages/app/src/a.ts"}
    # the job's own package.json counts, as soon as it lists the package
    listed = files | {"package.json": '{"dependencies": {"new-one": "^1.0.0", "tool": "1"}}'}
    assert undeclared(listed, lambda p: before.get(p, ""), lambda p: manifests.get(p, "")) == {}
    # no package.json could be read: nothing to compare with, so nothing is blocked
    assert undeclared(files, lambda p: before.get(p, ""), lambda _p: "") == {}
    assert manifests_for("a/b/c.ts") == ["a/b/package.json", "a/package.json", "package.json"]
    assert 'add "new-one": "^2.1.0" to "dependencies"' in refusal(
        {"new-one": ("src/a.ts", "2.1.0")}
    )


def test_a_package_taken_out_while_the_code_still_imports_it_is_named() -> None:
    before = '{"dependencies": {"@acme/server": "^5.5.1", "unused": "1", "moved": "2"}, '
    before += '"devDependencies": {"@types/x": "1"}}'
    after = '{"dependencies": {"@acme/express5": "^1.0.0"}, "devDependencies": {"moved": "2"}}'
    users = {"@acme/server": "src/index.ts", "moved": "src/b.ts", "@types/x": "src/c.ts"}
    found = dropped({"package.json": after, "src/a.ts": ""}, lambda _p: before, users.get)
    assert found == {"@acme/server": ("src/index.ts", "^5.5.1")}
    text = refusal({}, found)
    assert text.startswith("not pushed: your change took packages out of package.json")
    assert 'still imported by src/index.ts: put back "@acme/server": "^5.5.1"' in text
    both = refusal({"glob": ("src/a.ts", "3.0.0")}, found)
    assert "does not list" in both and "Also, your change took packages out" in both


def test_the_import_pattern_finds_real_imports_only() -> None:
    pattern = import_line("@acme/server").replace("[[:space:]]", r"\s")
    hits = [
        "import { A } from '@acme/server';",
        '} from "@acme/server/plugin/drain";',
        "const a = require('@acme/server')",
        "import '@acme/server';",
    ]
    misses = ["import x from '@acme/server-extra';", "// see @acme/server", "'@acme/server'"]
    assert all(re.search(pattern, line) for line in hits)
    assert not any(re.search(pattern, line) for line in misses)


# --- what changed in the package ----------------------------------------------------------------


def _change(**kw: object) -> PackageChange:
    base = {"package": "lib", "old_version": "1.0.0", "version": "2.0.0"}
    return PackageChange.model_validate(base | {"load": "commonjs", "old_load": "commonjs"} | kw)


def test_nothing_to_say_says_nothing() -> None:
    assert render_changes(ChangeFacts(packages=[_change()])) == ""
    # it was an ES module before the upgrade too: not what broke
    same = _change(load="esm", old_load="esm")
    assert render_changes(ChangeFacts(packages=[same], runner="jest")) == ""


def test_how_the_package_loads_and_what_that_means_for_jest() -> None:
    gone = _change(load="none")
    text = render_changes(ChangeFacts(packages=[gone], runner="jest"))
    assert "no entry point for require() (the old version did)" in text and "with Jest" in text
    assert "Jest" not in render_changes(ChangeFacts(packages=[gone], runner="vitest"))
    esm = render_changes(ChangeFacts(packages=[_change(load="esm")]))
    assert "an ES module only" in esm and "Node 22.12" in esm


def test_names_the_project_uses_come_first_with_their_likely_replacements() -> None:
    c = _change(
        exports_gone=["Unused", "OldClient"],
        used_gone=["OldClient"],
        exports_new=["Zebra", "Apple", "createClient"],
        names=[NameChange(name="Thing", old_kind="class", kind="type", gone=["a"], fresh=["b"])],
        globals_gone=["node"],
    )
    text = render_changes(ChangeFacts(packages=[c]))
    assert "gone, and this project imports them: OldClient" in text
    assert "other exports that are gone: Unused" in text
    assert "exports that are new: createClient, Zebra, Apple" in text  # shares a word with it
    assert "Thing was a class and is now a type" in text and "Thing lost: a; new: b" in text
    assert "global types of node" in text
    assert "2 exports gone (1 used here)" in changes_summary(ChangeFacts(packages=[c]))


def test_the_report_stays_inside_its_budget() -> None:
    many = [f"SomeRatherLongExportName{n}" * 12 for n in range(12)]
    text = render_changes(ChangeFacts(packages=[_change(exports_gone=many, exports_new=many)]))
    assert len(text) < CHANGES_CHARS + 60 and "more changes cut" in text


_TS = Path(__file__).parents[3] / "dashboard" / "node_modules"


@pytest.mark.skipif(
    shutil.which("node") is None or not (_TS / "typescript").is_dir(),
    reason="needs node and dashboard/node_modules/typescript",
)
def test_the_script_compares_two_installed_versions(tmp_path: Path) -> None:
    lib = "node_modules/lib/"
    old = {
        lib + "package.json": '{"name": "lib", "version": "1.2.0", "main": "index.js", '
        '"types": "index.d.ts", "engines": {"node": ">=14"}}',
        lib + "index.d.ts": '/// <reference types="globby" />\n'
        "export declare class Client { constructor(); send(): void; close(): void }\n"
        "export declare function run(a: string): void;\nexport declare const gone: 1;\n",
        "node_modules/@types/globby/package.json": '{"name": "@types/globby", "version": "1.0.0"}',
        "node_modules/@types/globby/index.d.ts": "declare const GLOBBY: 1;\n",
    }
    new = {
        "package.json": '{"name": "demo", "devDependencies": {"jest": "30"}}',
        lib + "package.json": '{"name": "lib", "version": "2.0.0", "type": "module", '
        '"exports": {".": {"types": "./index.d.ts", "import": "./index.js"}}, '
        '"engines": {"node": ">=20"}}',
        lib + "index.d.ts": "export interface Client { send(): void; stop(): void }\n"
        "export declare function run(a: string, b: number): void;\n"
        "export declare function createClient(): Client;\n",
        # a CommonJS build in its own folder, under an ES module package: still CommonJS
        "node_modules/dual/package.json": '{"name": "dual", "version": "2.0.0", "type": "module", '
        '"exports": {".": {"import": "./esm.js", "require": "./cjs/index.js"}}}',
        "node_modules/dual/cjs/package.json": '{"type": "commonjs"}',
    }
    for root, files in (("old", old), ("new", new)):
        for name, text in files.items():
            (tmp_path / root / name).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / root / name).write_text(text, encoding="utf-8")
    script = tmp_path / "changes.cjs"
    script.write_text(CHANGES, encoding="utf-8")
    arg = {
        "packages": ["lib", "dual", "not-installed"],
        "names": {"lib": ["Client", "run", "gone"]},
        "old": str(tmp_path / "old"),
    }
    out = subprocess.run(  # noqa: S603
        [str(shutil.which("node")), str(script), json.dumps(arg)],
        cwd=tmp_path / "new",
        env={**os.environ, "NODE_PATH": str(_TS)},
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=True,
    )
    facts = parse_changes_facts(out.stdout)
    assert facts.runner == "jest" and [c.package for c in facts.packages] == ["lib", "dual"]
    c, dual = facts.packages
    assert (c.old_load, c.load) == ("commonjs", "none"), out.stderr
    assert (dual.old_version, dual.load) == ("", "commonjs")
    assert c.globals_gone == ["globby"] and (c.old_node, c.node) == (">=14", ">=20")
    assert c.exports_gone == ["gone"] and c.exports_new == ["createClient"]
    assert c.used_gone == ["gone"]
    client, run = c.names
    assert (client.old_kind, client.kind, client.gone, client.fresh) == (
        "class",
        "type",
        ["close"],
        ["stop"],
    )
    assert "(a: string) => void" in run.old_text and "b: number" in run.text
    assert not list((tmp_path / "new/node_modules").glob(".warden-*"))  # nothing left behind
