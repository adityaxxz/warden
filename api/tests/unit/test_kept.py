"""D-64: a fix may not undo the upgrade it is for."""

import json

import pytest

from warden.tools.kept import below, refusal, undone

KEEP = {"@actions/core": "3.0.1"}


@pytest.mark.parametrize(
    ("spec", "version", "expected"),
    [
        ("1.11.1", "3.0.1", True),
        ("^2.0.0", "3.0.1", True),
        ("~2", "3.0.1", True),
        (">=1.0.0 <3.0.0", "3.0.1", True),
        ("1.x || 2.x", "3.0.1", True),
        ("2.0.0-beta.7", "3.0.1", True),  # the 7 is no version
        ("npm:@actions/core@1.11.1", "3.0.1", True),
        ("^3.0.0", "3.0.1", False),
        ("3.0.0", "3.0.1", False),  # an older 3 is still the upgrade
        ("^4.0.0", "3.0.1", False),
        ("^2.0.0 || ^3.0.0", "3.0.1", False),
        (">=1.0.0", "3.0.1", False),  # allows 3
        ("*", "3.0.1", False),
        ("latest", "3.0.1", False),
        ("workspace:^1.0.0", "3.0.1", False),
        ("github:actions/toolkit#v1", "3.0.1", False),
        ("^0.4.0", "0.5.2", True),  # 0.x: the minor is the breaking part
        ("^0.5.0", "0.5.2", False),
    ],
)
def test_ranges_below_the_new_major(spec: str, version: str, expected: bool) -> None:
    assert below(spec, version) is expected


def _manifest(version: str, **more: object) -> str:
    return json.dumps({"dependencies": {"@actions/core": version, "date-fns": "^4.4.0"}, **more})


def test_an_edit_that_takes_the_package_back_is_named() -> None:
    now, old = _manifest("^3.0.0"), _manifest("1.11.1")
    assert undone("package.json", now, old, KEEP) == {"@actions/core": ("1.11.1", "3.0.1")}
    assert undone("package.json", now, now, KEEP) == {}
    assert undone("src/index.ts", now, old, KEEP) == {}
    # forced through the back door, npm's, yarn's and pnpm's
    pin = {"@actions/core": "1.11.1"}
    for more in ({"overrides": pin}, {"resolutions": pin}, {"pnpm": {"overrides": pin}}):
        assert undone("package.json", now, _manifest("^3.0.0", **more), KEEP)
    assert undone("package.json", now, _manifest("^3.0.0", overrides={"undici": "^6"}), KEEP) == {}
    # another package.json that used the old version all along may be edited for other reasons
    assert undone("legacy/package.json", old, old.replace("^4.4.0", "^4.5.0"), KEEP) == {}
    assert undone("package.json", now, "{ not json", KEEP) == {}


def test_the_refusal_names_the_way_out() -> None:
    text = refusal({"@actions/core": ("1.11.1", "3.0.1")}, "edit to package.json rejected")
    assert text.startswith("edit to package.json rejected: it undoes the upgrade")
    assert "@actions/core would be at 1.11.1, not 3.0.1" in text and "status failed" in text
