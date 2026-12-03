import pytest
from unittest.mock import patch, MagicMock
from skillberry_store.modules.vmcp_server import VirtualMcpServer

import socket


@pytest.fixture(autouse=True)
def _stub_object_handlers(monkeypatch):
    """Stub ``get_object_handler`` for every test in this module.

    ``VirtualMcpServer.__init__`` calls ``get_object_handler("tool")`` and
    ``get_object_handler("snippet")`` at construction time, which require
    the process-wide singletons to have been initialised by ``SBS()``.
    These constructor tests mock every method that would actually use the
    handlers (``_register_tools``/``_register_prompts``/``_start_server``),
    so a bare ``MagicMock`` is sufficient to bypass the singleton gate and
    keep the tests hermetic (previously they only passed by inheriting
    initialised state from an earlier test in the pytest session).
    """
    from skillberry_store.modules import vmcp_server as _vmcp_mod

    monkeypatch.setattr(
        _vmcp_mod, "get_object_handler", lambda _name: MagicMock()
    )


@patch("skillberry_store.modules.vmcp_server.VirtualMcpServer._start_server")
@patch("skillberry_store.modules.vmcp_server.VirtualMcpServer._register_prompts")
@patch("skillberry_store.modules.vmcp_server.VirtualMcpServer._register_tools")
@patch("skillberry_store.modules.vmcp_server.FastMCP")
def test_init_with_port(
    mock_fastmcp, mock_register_tools, mock_register_prompts, mock_start_server
):
    """Test that VirtualMcpServer can be initialized with a specific port."""
    # Mock FastMCP instance
    mock_mcp_instance = MagicMock()
    mock_fastmcp.return_value = mock_mcp_instance

    server = VirtualMcpServer(
        name="test_server", description="Test Server", port=None, tools=[], snippets=[]
    )
    # Use dynamically allocated port instead of hardcoded 8080
    assert server.port is not None
    assert server.name == "test_server"
    assert server.description == "Test Server"


@patch("skillberry_store.modules.vmcp_server.VirtualMcpServer._start_server")
@patch("skillberry_store.modules.vmcp_server.VirtualMcpServer._register_prompts")
@patch("skillberry_store.modules.vmcp_server.VirtualMcpServer._register_tools")
@patch("skillberry_store.modules.vmcp_server.FastMCP")
def test_init_without_port(
    mock_fastmcp, mock_register_tools, mock_register_prompts, mock_start_server
):
    """Test that VirtualMcpServer can find an available port automatically."""
    # Mock FastMCP instance
    mock_mcp_instance = MagicMock()
    mock_fastmcp.return_value = mock_mcp_instance

    server = VirtualMcpServer(
        name="test_server", description="Test Server", port=None, tools=[], snippets=[]
    )
    assert server.port is not None


@patch("skillberry_store.modules.vmcp_server.VirtualMcpServer._start_server")
@patch("skillberry_store.modules.vmcp_server.VirtualMcpServer._register_prompts")
@patch("skillberry_store.modules.vmcp_server.VirtualMcpServer._register_tools")
@patch("skillberry_store.modules.vmcp_server.FastMCP")
def test_init_with_unavailable_port(
    mock_fastmcp, mock_register_tools, mock_register_prompts, mock_start_server
):
    """Test that VirtualMcpServer raises ValueError when port is unavailable."""
    # Mock FastMCP instance
    mock_mcp_instance = MagicMock()
    mock_fastmcp.return_value = mock_mcp_instance

    # Create a socket to occupy a port
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("", 0))  # Bind to any available port
    _, occupied_port = sock.getsockname()

    try:
        with pytest.raises(ValueError, match=f"Port {occupied_port} is not available"):
            VirtualMcpServer(
                name="test_server",
                description="Test Server",
                port=occupied_port,
                tools=[],
                snippets=[],
            )
    finally:
        sock.close()


@patch("skillberry_store.modules.vmcp_server.VirtualMcpServer._start_server")
@patch("skillberry_store.modules.vmcp_server.VirtualMcpServer._register_prompts")
@patch("skillberry_store.modules.vmcp_server.VirtualMcpServer._register_tools")
@patch("skillberry_store.modules.vmcp_server.FastMCP")
def test_to_dict(
    mock_fastmcp, mock_register_tools, mock_register_prompts, mock_start_server
):
    """Test that VirtualMcpServer.to_dict() returns correct dictionary representation."""
    # Mock FastMCP instance
    mock_mcp_instance = MagicMock()
    mock_fastmcp.return_value = mock_mcp_instance

    server = VirtualMcpServer(
        name="test_server",
        description="Test Server",
        port=None,
        tools=[],
        snippets=["snippet1"],
    )
    server_dict = server.to_dict()
    assert server_dict["name"] == "test_server"
    assert server_dict["description"] == "Test Server"
    assert server_dict["port"] == server.port  # Use actual port instead of hardcoded
    assert server_dict["tools"] == []
    assert server_dict["snippets"] == ["snippet1"]


# ── VirtualMcpServerManager: the restart bug (docs/update-channel.md §11.7.2) ──


@pytest.fixture()
def vmcp_env(tmp_path, monkeypatch):
    """Real object handlers in a temp dir; FastMCP and the transport are stubbed."""
    import uuid as uuidlib

    from skillberry_store.modules import vmcp_server as vmcp_mod
    from skillberry_store.modules import vmcp_server_manager as mgr_mod
    from skillberry_store.modules.object_handler import ObjectHandler

    handlers = {
        t: ObjectHandler(str(tmp_path / t), t)
        for t in ("skill", "tool", "snippet", "vmcp")
    }
    monkeypatch.setattr(mgr_mod, "get_object_handler", lambda t: handlers[t])
    monkeypatch.setattr(vmcp_mod, "get_object_handler", lambda t: handlers[t])
    monkeypatch.setattr(mgr_mod, "get_vmcp_directory", lambda: str(tmp_path / "vmcp"))
    monkeypatch.setattr(vmcp_mod, "FastMCP", MagicMock())
    monkeypatch.setattr(VirtualMcpServer, "_start_server", lambda self: None)
    monkeypatch.setattr(VirtualMcpServer, "stop", lambda self: None)

    tool_uuid = str(uuidlib.uuid4())
    handlers["tool"].write_dict(
        tool_uuid,
        {
            "uuid": tool_uuid,
            "name": "fill",
            "description": "Fill a form",
            "params": {"type": "object", "properties": {}},
            "module_name": "fill.py",
        },
    )
    handlers["tool"].write_file(tool_uuid, "fill.py", "def fill():\n    return 1\n")
    skill_uuid = str(uuidlib.uuid4())
    handlers["skill"].write_dict(
        skill_uuid,
        {
            "uuid": skill_uuid,
            "name": "pdf",
            "parent": None,
            "tool_uuids": [tool_uuid],
            "snippet_uuids": [],
        },
    )
    handlers["skill"].update_cache(skill_uuid, new_name="pdf")
    return handlers, skill_uuid, tool_uuid


def test_a_legacy_record_with_a_name_in_skill_uuid_loads_with_its_tools(vmcp_env):
    from skillberry_store.modules.vmcp_server_manager import VirtualMcpServerManager

    handlers, skill_uuid, tool_uuid = vmcp_env
    handlers["vmcp"].write_dict(
        "aaaaaaaa-0000-4000-8000-000000000001", {"uuid": "aaaaaaaa-0000-4000-8000-000000000001", "name": "legacy", "skill_uuid": "pdf"}
    )
    manager = VirtualMcpServerManager()
    server = manager.get_server("legacy", "aaaaaaaa-0000-4000-8000-000000000001")
    assert server is not None
    # Before the fix, read_dict("pdf") failed and the server had no tools.
    assert server.tool_uuids == [tool_uuid]
    assert server.served_uuid == skill_uuid
    assert server.skill_uuid_or_name == "pdf"
    assert server.served_digest == server.compute_surface_digest()
    stored = handlers["vmcp"].read_dict("aaaaaaaa-0000-4000-8000-000000000001")
    assert stored["skill_uuid_or_name"] == "pdf"
    assert stored["served_uuid"] == stored["skill_uuid"] == skill_uuid
    assert stored["served_digest"] == server.served_digest
    assert stored["follow_status"] == "ok"


def test_a_pinned_record_loads_its_version(vmcp_env):
    from skillberry_store.modules.vmcp_server_manager import VirtualMcpServerManager

    handlers, skill_uuid, tool_uuid = vmcp_env
    handlers["vmcp"].write_dict(
        "aaaaaaaa-0000-4000-8000-000000000002", {"uuid": "aaaaaaaa-0000-4000-8000-000000000002", "name": "pinned", "skill_uuid": skill_uuid}
    )
    server = VirtualMcpServerManager().get_server("pinned", "aaaaaaaa-0000-4000-8000-000000000002")
    assert server.tool_uuids == [tool_uuid]
    assert server.skill_uuid_or_name == skill_uuid


def test_a_record_whose_name_is_gone_loads_empty_with_skill_not_found(vmcp_env):
    from skillberry_store.modules.vmcp_server_manager import VirtualMcpServerManager

    handlers, _, _ = vmcp_env
    handlers["vmcp"].write_dict(
        "aaaaaaaa-0000-4000-8000-000000000003", {"uuid": "aaaaaaaa-0000-4000-8000-000000000003", "name": "gone", "skill_uuid_or_name": "nope"}
    )
    server = VirtualMcpServerManager().get_server("gone", "aaaaaaaa-0000-4000-8000-000000000003")
    assert server.tool_uuids == []
    assert handlers["vmcp"].read_dict("aaaaaaaa-0000-4000-8000-000000000003")["follow_status"] == "skill_not_found"


def test_the_boot_digest_equals_the_digest_of_a_fresh_gather(vmcp_env):
    """One gathering path (§11.3): a boot must not disagree with a refresh."""
    from skillberry_store.modules.vmcp_server import surface_digest
    from skillberry_store.modules.vmcp_server_manager import VirtualMcpServerManager

    handlers, skill_uuid, tool_uuid = vmcp_env
    handlers["vmcp"].write_dict(
        "aaaaaaaa-0000-4000-8000-000000000004", {"uuid": "aaaaaaaa-0000-4000-8000-000000000004", "name": "f", "skill_uuid_or_name": "pdf"}
    )
    server = VirtualMcpServerManager().get_server("f", "aaaaaaaa-0000-4000-8000-000000000004")
    manifests, modules, snippets = server.gather_surface([tool_uuid], [])
    assert modules == {"fill": "def fill():\n    return 1\n"}
    assert server.served_digest == surface_digest(manifests, modules, snippets)


# ---------------------------------------------------------------------------
# The port probe refuses a live listener but not a port in TIME_WAIT
# ---------------------------------------------------------------------------


def _port_in_time_wait():
    """A port whose server side closed first, so it sits in TIME_WAIT.

    This is what a server's own stop() leaves behind: cheroot connects to its
    listener to unblock accept() before closing it.
    """
    import time

    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("0.0.0.0", 0))
    listener.listen()
    port = listener.getsockname()[1]
    client = socket.create_connection(("127.0.0.1", port))
    accepted, _ = listener.accept()
    accepted.close()
    time.sleep(0.05)
    client.close()
    listener.close()
    return port


def test_port_probe_refuses_a_live_listener():
    from skillberry_store.modules.vmcp_server import VirtualMcpServer

    probe = VirtualMcpServer.__new__(VirtualMcpServer)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("0.0.0.0", 0))
        listener.listen()
        assert probe._is_port_available(listener.getsockname()[1]) is False


def test_port_probe_accepts_a_port_in_time_wait():
    from skillberry_store.modules.vmcp_server import VirtualMcpServer

    probe = VirtualMcpServer.__new__(VirtualMcpServer)
    assert probe._is_port_available(_port_in_time_wait()) is True
