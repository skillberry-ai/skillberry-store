"""MCP list-changed notifications from a vMCP server (docs/update-channel.md §11.7.4).

A real FastMCP instance with the transport stubbed: requests are dispatched to
its handlers directly, with the request context set as the low-level server
sets it, and sessions are fakes that record what they were sent.
"""

import asyncio
import gc
import threading
import time
from types import SimpleNamespace

import pytest
from mcp import types
from mcp.server.lowlevel.server import request_ctx

from skillberry_store.modules.vmcp_server import VirtualMcpServer


class FakeSession:
    def __init__(self, fail=False):
        self.fail = fail
        self.sent = []
        self.threads = []

    async def _record(self, what):
        self.threads.append(threading.get_ident())
        if self.fail:
            raise ConnectionResetError("client went away")
        self.sent.append(what)

    async def send_tool_list_changed(self):
        await self._record("tools/list_changed")

    async def send_prompt_list_changed(self):
        await self._record("prompts/list_changed")

    async def send_log_message(self, level, data, logger=None):
        await self._record(("message", level, data))


class _Sources:
    def __init__(self):
        self.tools = {
            "t1": {
                "uuid": "t1",
                "name": "alpha",
                "description": "a",
                "params": {"type": "object", "properties": {}},
                "module_name": "alpha.py",
            }
        }

    def tool_source(self):
        tools = self.tools

        class _Source:
            def get_manifest(self, uuid):
                return dict(tools[uuid])

            def read_module(self, manifest):
                return ""

            async def execute(self, manifest, parameters, env_id):
                return {"return value": "ok"}

        return _Source()

    def snippet_source(self):
        class _Source:
            def get_manifest(self, uuid):
                raise KeyError(uuid)

        return _Source()


@pytest.fixture()
def server(monkeypatch):
    monkeypatch.setattr(VirtualMcpServer, "_start_server", lambda self: None)
    sources = _Sources()
    return VirtualMcpServer(
        name="srv",
        description="",
        port=None,
        tools=["t1"],
        snippets=[],
        tool_source=sources.tool_source(),
        snippet_source=sources.snippet_source(),
        metrics_enabled=False,
    )


@pytest.fixture()
def loop_thread():
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    yield loop, thread
    loop.call_soon_threadsafe(loop.stop)
    thread.join(timeout=5)
    loop.close()


def _dispatch(server, request, session):
    """Call FastMCP's handler for ``request`` as the low-level server would."""
    handler = server.mcp._mcp_server.request_handlers[type(request)]

    async def go():
        token = request_ctx.set(SimpleNamespace(session=session))
        try:
            return await handler(request)
        finally:
            request_ctx.reset(token)

    return asyncio.run(go())


def _until(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "condition not met in time"
        time.sleep(0.01)


def test_list_and_call_requests_track_the_calling_session(server):
    a, b = FakeSession(), FakeSession()
    _dispatch(server, types.ListToolsRequest(method="tools/list"), a)
    _dispatch(server, types.ListPromptsRequest(method="prompts/list"), b)
    _dispatch(server, types.ListToolsRequest(method="tools/list"), a)
    assert set(map(id, server.tracked_sessions())) == {id(a), id(b)}


def test_the_wrapped_handlers_still_answer(server):
    result = _dispatch(server, types.ListToolsRequest(method="tools/list"), FakeSession())
    assert [t.name for t in result.root.tools] == ["alpha"]


def test_sessions_are_released_when_their_last_reference_dies(server):
    session = FakeSession()
    _dispatch(server, types.ListToolsRequest(method="tools/list"), session)
    assert len(server.tracked_sessions()) == 1
    del session
    gc.collect()
    assert server.tracked_sessions() == []


def test_notifications_are_scheduled_on_the_server_loop(server, loop_thread):
    loop, thread = loop_thread
    server._loop = loop
    session = FakeSession()
    _dispatch(server, types.ListToolsRequest(method="tools/list"), session)
    server.notify_list_changed()
    _until(lambda: len(session.sent) == 2)
    assert session.sent == ["tools/list_changed", "prompts/list_changed"]
    assert set(session.threads) == {thread.ident}


def test_a_disconnected_session_is_skipped_and_forgotten(server, loop_thread):
    loop, _ = loop_thread
    server._loop = loop
    gone, alive = FakeSession(fail=True), FakeSession()
    _dispatch(server, types.ListToolsRequest(method="tools/list"), gone)
    _dispatch(server, types.ListToolsRequest(method="tools/list"), alive)
    server.notify_list_changed()
    _until(lambda: len(alive.sent) == 2)
    _until(lambda: gone not in server.tracked_sessions())
    assert alive in server.tracked_sessions()


def test_a_swap_sends_list_changed(server, loop_thread):
    loop, _ = loop_thread
    session = FakeSession()
    _dispatch(server, types.ListToolsRequest(method="tools/list"), session)
    server._loop = loop
    server.replace_surface([], [])
    _until(lambda: session.sent == ["tools/list_changed", "prompts/list_changed"])


def test_a_pending_update_sends_an_info_message(server, loop_thread):
    loop, _ = loop_thread
    server._loop = loop
    session = FakeSession()
    _dispatch(server, types.ListToolsRequest(method="tools/list"), session)
    server.notify_pending("u2", "sha256:x")
    _until(lambda: len(session.sent) == 1)
    kind, level, data = session.sent[0]
    assert (kind, level) == ("message", "info")
    assert "u2" in data and "apply-update" in data


def test_no_loop_means_nothing_is_sent(server):
    session = FakeSession()
    _dispatch(server, types.ListToolsRequest(method="tools/list"), session)
    server.notify_list_changed()  # no running loop: nothing scheduled, no error
    assert session.sent == []


def test_list_changed_is_advertised_at_initialization(server):
    options = server.mcp._mcp_server.create_initialization_options()
    assert options.capabilities.tools.listChanged is True
    assert options.capabilities.prompts.listChanged is True
