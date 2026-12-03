# Copyright 2025 IBM Corp.
# Licensed under the Apache License, Version 2.0

"""The vNFS content digest (docs/update-channel.md §11.3).

The digest decides whether a server's content changed (R6), so it must move
for every change that affects what vNFS serves, including in-place edits of a
skill and of its member tools and snippets (A2), and must not move for metadata
that never reaches the served files.
"""

from __future__ import annotations

import copy
from pathlib import Path

import pytest

from skillberry_store.tools.anthropic.exporter import (
    build_skill_files,
    export_skill_to_directory,
    tree_digest,
)

SKILL = {
    "uuid": "s-1",
    "name": "pdf",
    "description": "Fill PDF forms",
    "tags": ["docs"],
    "state": "approved",
    "extra": {"k": "v"},
}
TOOLS = [
    {
        "uuid": "t-1",
        "name": "fill",
        "description": "Fill a form",
        "module_name": "fill.py",
        "programming_language": "python",
        "tags": [],
        "state": "approved",
        "extra": {},
    }
]
SNIPPETS = [
    {
        "uuid": "n-1",
        "name": "guide",
        "content": "# Guide\nUse fill.",
        "tags": ["file:reference/guide.md"],
        "state": "approved",
        "extra": {},
    }
]
MODULES = {"fill": "def fill():\n    return 1\n"}


def _digest(skill=SKILL, tools=TOOLS, snippets=SNIPPETS, modules=MODULES) -> str:
    return tree_digest(build_skill_files(skill, tools, snippets, modules))


def test_digest_has_the_sha256_prefix():
    assert _digest().startswith("sha256:")


def test_digest_is_deterministic():
    assert _digest() == _digest()
    assert _digest(skill=copy.deepcopy(SKILL)) == _digest()


def test_digest_ignores_dict_order():
    files = build_skill_files(SKILL, TOOLS, SNIPPETS, MODULES)
    reordered = {k: files[k] for k in reversed(list(files))}
    assert tree_digest(reordered) == tree_digest(files)


def test_an_in_place_description_change_changes_it():
    skill = {**SKILL, "description": "Fill and sign PDF forms"}
    assert _digest(skill=skill) != _digest()


def test_a_snippet_content_change_changes_it():
    snippets = [{**SNIPPETS[0], "content": "# Guide\nUse fill twice."}]
    assert _digest(snippets=snippets) != _digest()


def test_a_tool_module_change_changes_it():
    modules = {"fill": "def fill():\n    return 2\n"}
    assert _digest(modules=modules) != _digest()


@pytest.mark.parametrize(
    "field, value",
    [("tags", ["docs", "pdf"]), ("state", "deprecated"), ("extra", {"k": "w"})],
)
def test_skill_metadata_that_is_not_served_does_not_change_it(field, value):
    skill = {**SKILL, field: value}
    assert _digest(skill=skill) == _digest()


@pytest.mark.parametrize(
    "field, value", [("state", "deprecated"), ("extra", {"k": "w"})]
)
def test_member_metadata_that_is_not_served_does_not_change_it(field, value):
    tools = [{**TOOLS[0], field: value}]
    snippets = [{**SNIPPETS[0], field: value}]
    assert _digest(tools=tools, snippets=snippets) == _digest()


def test_it_equals_the_hash_of_what_export_skill_to_directory_writes(tmp_path):
    export_skill_to_directory(SKILL, TOOLS, SNIPPETS, str(tmp_path), MODULES)
    written = {
        str(p.relative_to(tmp_path)): p.read_bytes()
        for p in Path(tmp_path).rglob("*")
        if p.is_file()
    }
    assert written == build_skill_files(SKILL, TOOLS, SNIPPETS, MODULES)
    assert tree_digest(written) == _digest()


def test_an_empty_skill_builds_an_empty_tree(tmp_path):
    assert build_skill_files({}, [], [], {}) == {}
    export_skill_to_directory({}, [], [], str(tmp_path / "out"), {})
    assert list((tmp_path / "out").iterdir()) == []
    assert tree_digest({}) != _digest()
