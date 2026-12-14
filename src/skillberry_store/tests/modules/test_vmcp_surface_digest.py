"""The vMCP content digest (docs/update-channel.md §11.3).

The digest moves for every change to what a vMCP serves (the MCP tools, how
they execute, and the prompts) and for nothing else, so metadata edits never
cause a refresh while in-place edits (A2) always do.
"""

import copy
from unittest.mock import MagicMock

import pytest

from skillberry_store.modules.vmcp_server import (
    SURFACE_SNIPPET_FIELDS,
    SURFACE_TOOL_FIELDS,
    VirtualMcpServer,
    surface_digest,
)

TOOL = {
    "uuid": "t-1",
    "name": "fill",
    "description": "Fill a form",
    "params": {"type": "object", "properties": {"x": {"type": "string"}}},
    "returns": {"type": "string"},
    "packaging_format": "code",
    "packaging_params": {},
    "module_name": "fill.py",
    "dependencies": [],
    "tags": ["docs"],
    "state": "approved",
    "extra": {"k": "v"},
    "version": "1.0.0",
    "created_at": "2024-01-01",
    "modified_at": "2024-01-02",
}
SNIPPET = {
    "uuid": "n-1",
    "name": "guide",
    "description": "How to fill",
    "content": "Use fill.",
    "tags": ["docs"],
    "state": "approved",
    "extra": {},
    "modified_at": "2024-01-02",
}
MODULES = {"fill": "def fill(x):\n    return x\n"}


def _digest(tool=TOOL, snippet=SNIPPET, modules=MODULES):
    return surface_digest({tool["name"]: tool}, modules, [snippet])


def test_the_allowlist_is_pinned():
    # Changing this list changes what counts as a content change; do it on
    # purpose, with docs/update-channel.md §11.3 updated to match.
    assert SURFACE_TOOL_FIELDS == (
        "uuid",
        "name",
        "description",
        "params",
        "returns",
        "packaging_format",
        "packaging_params",
        "module_name",
        "dependencies",
    )
    assert SURFACE_SNIPPET_FIELDS == ("name", "description", "content")


def test_digest_has_the_sha256_prefix_and_is_deterministic():
    assert _digest().startswith("sha256:")
    assert _digest() == _digest(tool=copy.deepcopy(TOOL))


def test_mapping_and_iterable_inputs_agree():
    assert surface_digest([TOOL], MODULES, [SNIPPET]) == _digest()


def test_order_does_not_matter():
    other = {**TOOL, "uuid": "t-2", "name": "sign", "module_name": "sign.py"}
    other_snippet = {**SNIPPET, "name": "notes"}
    modules = {**MODULES, "sign": "def sign():\n    pass\n"}
    a = surface_digest({"fill": TOOL, "sign": other}, modules, [SNIPPET, other_snippet])
    b = surface_digest({"sign": other, "fill": TOOL}, modules, [other_snippet, SNIPPET])
    assert a == b


@pytest.mark.parametrize(
    "field, value",
    [
        ("uuid", "t-9"),
        ("name", "fill2"),
        ("description", "Fill a PDF form"),
        ("params", {"type": "object", "properties": {}}),
        ("returns", {"type": "object"}),
        ("packaging_format", "mcp"),
        ("packaging_params", {"url": "x"}),
        ("module_name", "fill2.py"),
        ("dependencies", ["t-0"]),
    ],
)
def test_every_allowlisted_tool_field_changes_it(field, value):
    assert _digest(tool={**TOOL, field: value}) != _digest()


@pytest.mark.parametrize(
    "field, value",
    [
        ("tags", ["other"]),
        ("state", "deprecated"),
        ("extra", {"k": "w"}),
        ("version", "2.0.0"),
        ("modified_at", "2025-01-01"),
        ("brand_new_metadata", "x"),
    ],
)
def test_tool_metadata_does_not_change_it(field, value):
    assert _digest(tool={**TOOL, field: value}) == _digest()


def test_an_in_place_module_edit_changes_it():
    assert _digest(modules={"fill": "def fill(x):\n    return x * 2\n"}) != _digest()


@pytest.mark.parametrize(
    "field, value",
    [("name", "guide2"), ("description", "Other"), ("content", "Use sign.")],
)
def test_every_allowlisted_snippet_field_changes_it(field, value):
    assert _digest(snippet={**SNIPPET, field: value}) != _digest()


@pytest.mark.parametrize(
    "field, value", [("tags", ["x"]), ("state", "deprecated"), ("uuid", "n-9")]
)
def test_snippet_metadata_does_not_change_it(field, value):
    assert _digest(snippet={**SNIPPET, field: value}) == _digest()


def test_adding_or_removing_a_tool_or_prompt_changes_it():
    assert surface_digest({}, {}, [SNIPPET]) != _digest()
    assert surface_digest({"fill": TOOL}, MODULES, []) != _digest()


def test_gather_surface_reads_modules_through_the_tool_source():
    tool_source = MagicMock()
    tool_source.get_manifest.side_effect = lambda uuid: {**TOOL, "uuid": uuid}
    tool_source.read_module.return_value = MODULES["fill"]
    snippet_source = MagicMock()
    snippet_source.get_manifest.return_value = SNIPPET
    server = VirtualMcpServer(
        name="s",
        description="",
        port=None,
        tools=["t-1"],
        snippets=["n-1"],
        tool_source=tool_source,
        snippet_source=snippet_source,
        serve=False,
        metrics_enabled=False,
    )
    manifests, modules, snippets = server.gather_surface()
    assert list(manifests) == ["fill"]
    assert modules == {"fill": MODULES["fill"]}
    assert snippets == [SNIPPET]
    assert server.compute_surface_digest() == _digest()
    # gather_surface never mutates the pinned manifests a call executes.
    pinned = dict(server._tool_manifests)
    server.gather_surface(["t-2"], [])
    assert server._tool_manifests == pinned
