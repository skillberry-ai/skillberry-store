"""Swapping a running vMCP server's tools and prompts (docs/update-channel.md §11.7.1).

These use a real ``FastMCP`` instance with the transport stubbed out, so the
next ``tools/list`` / ``prompts/list`` FastMCP would answer is observable
directly, with no port and no uvicorn thread.
"""

import asyncio
import importlib.metadata
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from skillberry_store.modules.vmcp_server import (
    FastMCPInternalsError,
    VirtualMcpServer,
    fastmcp_replace_prompts,
    fastmcp_replace_tools,
)


def _tool(uuid, name, description="desc"):
    return {
        "uuid": uuid,
        "name": name,
        "description": description,
        "params": {
            "type": "object",
            "properties": {"x": {"type": "string", "description": "x"}},
            "required": ["x"],
        },
        "module_name": f"{name}.py",
    }


class Sources:
    """In-memory tool and snippet sources the server reads manifests from."""

    def __init__(self):
        self.tools = {}
        self.snippets = {}
        self.executed = []
        self.release = threading.Event()
        self.release.set()

    def tool_source(self):
        sources = self

        class _ToolSource:
            def get_manifest(self, uuid):
                return dict(sources.tools[uuid])

            def read_module(self, manifest):
                return f"# {manifest['name']}\n"

            async def execute(self, manifest, parameters, env_id):
                while not sources.release.is_set():
                    await asyncio.sleep(0.01)
                sources.executed.append(manifest)
                return {"return value": manifest["description"]}

        return _ToolSource()

    def snippet_source(self):
        sources = self

        class _SnippetSource:
            def get_manifest(self, uuid):
                return dict(sources.snippets[uuid])

        return _SnippetSource()


@pytest.fixture()
def server(monkeypatch):
    monkeypatch.setattr(VirtualMcpServer, "_start_server", lambda self: None)
    sources = Sources()
    sources.tools["t1"] = _tool("t1", "alpha")
    sources.tools["t2"] = _tool("t2", "beta")
    sources.snippets["s1"] = {"uuid": "s1", "name": "guide", "description": "g", "content": "c1"}
    sources.snippets["s2"] = {"uuid": "s2", "name": "notes", "description": "n", "content": "c2"}
    srv = VirtualMcpServer(
        name="srv",
        description="",
        port=None,
        tools=["t1"],
        snippets=["s1"],
        tool_source=sources.tool_source(),
        snippet_source=sources.snippet_source(),
        metrics_enabled=False,
    )
    return srv, sources


def _listed(srv):
    async def go():
        tools = await srv.mcp.list_tools()
        prompts = await srv.mcp.list_prompts()
        return (
            {t.name: t.description for t in tools},
            {p.name: p.description for p in prompts},
        )

    return asyncio.run(go())


# ── pin tests: the FastMCP internals the swap relies on ─────────────


def test_pin_the_installed_fastmcp_internals():
    """§11.7.1: if an mcp upgrade moves these, this fails and the swap falls
    back to a restart on the same port. Checked against mcp 1.29-1.30."""
    from mcp.server.fastmcp import FastMCP

    version = importlib.metadata.version("mcp")
    mcp = FastMCP(name="pin")
    manager = mcp._tool_manager
    for attr in ("list_tools", "remove_tool", "add_tool"):
        assert callable(getattr(manager, attr)), (attr, version)
    assert isinstance(mcp._prompt_manager._prompts, dict), version


def test_pin_fastmcp_lists_from_its_managers_on_every_request():
    from mcp.server.fastmcp import FastMCP
    from mcp.server.fastmcp.prompts import Prompt

    mcp = FastMCP(name="pin")

    def a(x: str) -> str:
        return x

    fastmcp_replace_tools(mcp, [(a, SimpleNamespace(name="a", description="first"))])
    tools = asyncio.run(mcp.list_tools())
    assert [t.description for t in tools] == ["first"]

    def b(x: str) -> str:
        return x

    fastmcp_replace_tools(mcp, [(b, SimpleNamespace(name="b", description="second"))])
    assert [t.name for t in asyncio.run(mcp.list_tools())] == ["b"]

    prompt = Prompt.from_function(lambda: "hi", name="p", description="d")
    fastmcp_replace_prompts(mcp, [prompt])
    assert [p.name for p in asyncio.run(mcp.list_prompts())] == ["p"]
    fastmcp_replace_prompts(mcp, [])
    assert asyncio.run(mcp.list_prompts()) == []


def test_the_helpers_raise_when_the_internals_are_missing():
    with pytest.raises(FastMCPInternalsError):
        fastmcp_replace_tools(object(), [])
    with pytest.raises(FastMCPInternalsError):
        fastmcp_replace_prompts(object(), [])


# ── replace_surface ─────────────────────────────────────────────────


def test_replace_surface_adds_and_removes_tools_and_prompts(server):
    srv, _ = server
    assert _listed(srv) == ({"alpha": "desc"}, {"guide": "g"})
    srv.replace_surface(["t2"], ["s2"])
    assert _listed(srv) == ({"beta": "desc"}, {"notes": "n"})
    assert srv.tool_names() == ["beta"]
    assert srv.tool_uuids == ["t2"] and srv.snippet_uuids == ["s2"]
    srv.replace_surface(["t1", "t2"], [])
    tools, prompts = _listed(srv)
    assert set(tools) == {"alpha", "beta"} and prompts == {}


def test_replace_surface_changes_a_description_in_place(server):
    srv, sources = server
    sources.tools["t1"] = _tool("t1", "alpha", description="edited")
    srv.replace_surface(["t1"], ["s1"])
    assert _listed(srv)[0] == {"alpha": "edited"}
    assert srv.tool_manifest("alpha")["description"] == "edited"


def test_a_swapped_in_tool_is_invokable(server):
    srv, _ = server
    srv.replace_surface(["t2"], [])
    result = asyncio.run(srv.invoke_tool("beta", {"x": "1"}, ""))
    assert result == {"return value": "desc"}
    with pytest.raises(ValueError, match="not found"):
        asyncio.run(srv.invoke_tool("alpha", {"x": "1"}, ""))


def test_a_call_already_running_completes_on_the_old_manifest(server):
    srv, sources = server
    sources.release.clear()

    async def scenario():
        call = asyncio.create_task(srv.invoke_tool("alpha", {"x": "1"}, ""))
        await asyncio.sleep(0.05)  # the call is now inside execute()
        sources.tools["t1"] = _tool("t1", "alpha", description="new manifest")
        srv.replace_surface(["t1"], [])
        sources.release.set()
        return await call

    result = asyncio.run(scenario())
    assert result == {"return value": "desc"}
    assert sources.executed[0]["description"] == "desc"
    assert srv.tool_manifest("alpha")["description"] == "new manifest"


def test_replace_surface_runs_on_the_server_loop(server):
    srv, _ = server
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    seen = []
    import skillberry_store.modules.vmcp_server as mod

    real = mod.fastmcp_replace_tools

    def recording(mcp, handlers):
        seen.append(threading.get_ident())
        real(mcp, handlers)

    mod.fastmcp_replace_tools = recording
    try:
        srv._loop = loop
        srv.replace_surface(["t2"], [])
        assert seen == [thread.ident]
    finally:
        mod.fastmcp_replace_tools = real
        srv._loop = None
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=5)
        loop.close()


def test_in_process_mode_swaps_manifests_only(monkeypatch):
    sources = Sources()
    sources.tools["t1"] = _tool("t1", "alpha")
    sources.tools["t2"] = _tool("t2", "beta")
    srv = VirtualMcpServer(
        name="inproc",
        description="",
        port=None,
        tools=["t1"],
        snippets=[],
        tool_source=sources.tool_source(),
        snippet_source=sources.snippet_source(),
        serve=False,
        metrics_enabled=False,
    )
    srv.replace_surface(["t2"], [])
    assert srv.mcp is None
    assert srv.tool_names() == ["beta"]


# ── the fallback: restart on the same port ──────────────────────────


def test_apply_surface_falls_back_to_a_restart_on_the_same_port(monkeypatch):
    from skillberry_store.modules import vmcp_server_manager as mgr_mod
    from skillberry_store.modules.vmcp_server_manager import VirtualMcpServerManager

    manager = VirtualMcpServerManager.__new__(VirtualMcpServerManager)
    manager.servers = {}
    manager.sts_url = "http://x"
    manager.app = None
    manager._lock = threading.RLock()
    old = MagicMock()
    old.name = "srv_u1"
    old.port = 12345
    old.description = "d"
    old.env_id = ""
    old.vmcp_uuid = "u1"
    old.skill_uuid_or_name = "pdf"
    old.update_policy = "notify"
    old.replace_surface.side_effect = FastMCPInternalsError("moved")
    manager.servers[old.name] = old
    created = {}

    class FakeServer:
        def __init__(self, **kwargs):
            created.update(kwargs)
            self.name = kwargs["name"]
            self.port = kwargs["port"]

    monkeypatch.setattr(mgr_mod, "VirtualMcpServer", FakeServer)
    replacement = manager.apply_surface(old, "s2", ["t2"], ["n2"], "sha256:x")
    old.stop.assert_called_once()
    assert created["port"] == 12345
    assert created["tools"] == ["t2"] and created["snippets"] == ["n2"]
    assert manager.servers["srv_u1"] is replacement
    assert replacement.vmcp_uuid == "u1"
    assert replacement.served_uuid == "s2" and replacement.served_digest == "sha256:x"
