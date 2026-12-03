import pytest
from unittest.mock import patch, MagicMock, Mock
from pathlib import Path
import socket
import tempfile
import shutil


@patch("skillberry_store.modules.vnfs_server.VirtualNfsServer.start")
def test_init_with_port(mock_start):
    """Test that VirtualNfsServer can be initialized with a specific port."""
    from skillberry_store.modules.vnfs_server import VirtualNfsServer

    server = VirtualNfsServer(
        name="test_server",
        skill_uuid="test-skill-uuid",
        port=11001,
        protocol="webdav",
        description="Test Server",
    )

    assert server.port == 11001
    assert server.name == "test_server"
    assert server.description == "Test Server"
    assert server.skill_uuid == "test-skill-uuid"
    assert server.protocol == "webdav"
    assert server.running == False


@patch("skillberry_store.modules.vnfs_server.VirtualNfsServer.start")
def test_init_without_port(mock_start):
    """Test that VirtualNfsServer can find an available port automatically."""
    from skillberry_store.modules.vnfs_server import VirtualNfsServer

    server = VirtualNfsServer(
        name="test_server",
        skill_uuid="test-skill-uuid",
        port=None,
        protocol="webdav",
        description="Test Server",
    )

    assert server.port is not None
    assert server.port >= 11000  # Default start port for VNFS


@patch("skillberry_store.modules.vnfs_server.VirtualNfsServer.start")
def test_init_with_unavailable_port(mock_start):
    """Test that VirtualNfsServer raises ValueError when port is unavailable."""
    from skillberry_store.modules.vnfs_server import VirtualNfsServer

    # Create a socket to occupy a port
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("", 0))  # Bind to any available port
    _, occupied_port = sock.getsockname()

    try:
        with pytest.raises(ValueError, match=f"Port {occupied_port} is not available"):
            VirtualNfsServer(
                name="test_server",
                skill_uuid="test-skill-uuid",
                port=occupied_port,
                protocol="webdav",
                description="Test Server",
            )
    finally:
        sock.close()


@patch("skillberry_store.modules.vnfs_server.VirtualNfsServer.start")
def test_to_dict(mock_start):
    """Test that VirtualNfsServer.to_dict() returns correct dictionary representation."""
    from skillberry_store.modules.vnfs_server import VirtualNfsServer

    server = VirtualNfsServer(
        name="test_server",
        skill_uuid="test-skill-uuid",
        port=11111,
        protocol="webdav",
        description="Test Server",
    )

    server_dict = server.to_dict()
    assert server_dict["name"] == "test_server"
    assert server_dict["skill_uuid"] == "test-skill-uuid"
    assert server_dict["description"] == "Test Server"
    assert server_dict["port"] == 11111
    assert server_dict["protocol"] == "webdav"
    assert server_dict["running"] == False
    assert "export_path" in server_dict


@patch("skillberry_store.modules.vnfs_server.VirtualNfsServer.start")
def test_nfs_protocol_selection(mock_start):
    """Test that VirtualNfsServer correctly selects NFS backend."""
    from skillberry_store.modules.vnfs_server import (
        VirtualNfsServer,
        ShenanigaNFSBackend,
    )

    server = VirtualNfsServer(
        name="test_nfs_server",
        skill_uuid="test-skill-uuid",
        port=11003,
        protocol="nfs",
        description="NFS Test Server",
    )

    assert isinstance(server.backend, ShenanigaNFSBackend)
    assert server.protocol == "nfs"


@patch("skillberry_store.modules.vnfs_server.VirtualNfsServer.start")
def test_webdav_protocol_selection(mock_start):
    """Test that VirtualNfsServer correctly selects WebDAV backend."""
    from skillberry_store.modules.vnfs_server import VirtualNfsServer, WebDavBackend

    server = VirtualNfsServer(
        name="test_webdav_server",
        skill_uuid="test-skill-uuid",
        port=11004,
        protocol="webdav",
        description="WebDAV Test Server",
    )

    assert isinstance(server.backend, WebDavBackend)
    assert server.protocol == "webdav"


@patch("skillberry_store.modules.vnfs_server.VirtualNfsServer.start")
def test_export_path_creation(mock_start):
    """Test that VirtualNfsServer creates a temporary export path."""
    from skillberry_store.modules.vnfs_server import VirtualNfsServer

    server = VirtualNfsServer(
        name="test_server",
        skill_uuid="test-skill-uuid",
        port=11005,
        protocol="webdav",
        description="Test Server",
    )

    assert server.export_path is not None
    assert isinstance(server.export_path, Path)
    assert server.export_path.exists()
    assert "vnfs_" in str(server.export_path)

    # Cleanup
    shutil.rmtree(server.export_path, ignore_errors=True)


@patch("skillberry_store.modules.vnfs_server.VirtualNfsServer._is_port_available")
@patch("skillberry_store.modules.vnfs_server.VirtualNfsServer.start")
def test_find_available_port(mock_start, mock_is_port_available):
    """Test that VirtualNfsServer finds the next available port."""
    from skillberry_store.modules.vnfs_server import VirtualNfsServer

    # Simulate first two ports being unavailable, third one available
    mock_is_port_available.side_effect = [False, False, True]

    server = VirtualNfsServer(
        name="test_server",
        skill_uuid="test-skill-uuid",
        port=None,
        protocol="webdav",
        description="Test Server",
    )

    # Should have tried 3 times and found port on third attempt
    assert mock_is_port_available.call_count == 3
    assert server.port is not None


def test_webdav_backend_initialization():
    """Test WebDAV backend can be initialized."""
    from skillberry_store.modules.vnfs_server import WebDavBackend

    backend = WebDavBackend()
    assert backend._server is None
    assert backend._thread is None


def test_shenaniganfs_backend_initialization():
    """Test ShenanigaNFS backend can be initialized."""
    from skillberry_store.modules.vnfs_server import ShenanigaNFSBackend

    backend = ShenanigaNFSBackend()
    assert backend._thread is None
    assert backend._loop is None


@patch("skillberry_store.modules.vnfs_server.VirtualNfsServer.start")
def test_uuid_defaults_to_name(mock_start):
    """Test that UUID defaults to name if not provided."""
    from skillberry_store.modules.vnfs_server import VirtualNfsServer

    server = VirtualNfsServer(
        name="test_server",
        skill_uuid="test-skill-uuid",
        port=11006,
        protocol="webdav",
        description="Test Server",
        uuid=None,
    )

    assert server.uuid == "test_server"


@patch("skillberry_store.modules.vnfs_server.VirtualNfsServer.start")
def test_uuid_can_be_set(mock_start):
    """Test that UUID can be explicitly set."""
    from skillberry_store.modules.vnfs_server import VirtualNfsServer

    server = VirtualNfsServer(
        name="test_server",
        skill_uuid="test-skill-uuid",
        port=11007,
        protocol="webdav",
        description="Test Server",
        uuid="custom-uuid-123",
    )

    assert server.uuid == "custom-uuid-123"


# Made with Bob


# ── VirtualNfsServerManager: skill references (docs/update-channel.md §11.2) ──

import uuid as _uuidlib
from types import SimpleNamespace

from skillberry_store.modules.object_handler import ObjectHandler


@pytest.fixture()
def vnfs_env(tmp_path, monkeypatch):
    """Real object handlers in a temp dir; the network backend is stubbed."""
    from skillberry_store.modules import vnfs_server_manager as mgr_mod
    from skillberry_store.modules.vnfs_server import WebDavBackend

    handlers = {
        t: ObjectHandler(str(tmp_path / t), t)
        for t in ("skill", "tool", "snippet", "vnfs")
    }
    monkeypatch.setattr(mgr_mod, "get_object_handler", lambda t: handlers[t])
    monkeypatch.setattr(mgr_mod, "get_vnfs_directory", lambda: str(tmp_path / "vnfs"))
    monkeypatch.setattr(WebDavBackend, "start", lambda self, path, port: None)
    monkeypatch.setattr(WebDavBackend, "stop", lambda self: None)
    return handlers


def _skill_version(handlers, name, description="Fill PDF forms"):
    tools = handlers["tool"]
    tool_uuid = str(_uuidlib.uuid4())
    tools.write_dict(
        tool_uuid,
        {
            "uuid": tool_uuid,
            "name": f"{name}_tool",
            "module_name": "fill.py",
            "programming_language": "python",
        },
    )
    tools.write_file(tool_uuid, "fill.py", "def fill():\n    return 1\n")
    skills = handlers["skill"]
    uuid = str(_uuidlib.uuid4())
    skills.write_dict(
        uuid,
        {
            "uuid": uuid,
            "name": name,
            "description": description,
            "parent": skills.get_cache_parent_for_head(uuid, name),
            "tool_uuids": [tool_uuid],
            "snippet_uuids": [],
        },
    )
    skills.update_cache(uuid, new_name=name)
    return uuid


def _exported(server) -> dict:
    root = Path(server.export_path)
    return {
        str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()
    }


def test_a_vnfs_created_with_a_name_exports_the_skill(vnfs_env):
    from skillberry_store.modules.vnfs_server_manager import VirtualNfsServerManager

    head = _skill_version(vnfs_env, "pdf", description="Version two")
    manager = VirtualNfsServerManager()
    ns = SimpleNamespace(
        name="f",
        uuid=str(_uuidlib.uuid4()),
        port=None,
        skill_uuid=None,
        skill_uuid_or_name="pdf",
        description="",
        protocol="webdav",
    )
    server = manager.add_server(ns)
    try:
        files = _exported(server)
        assert "pdf/SKILL.md" in files
        assert b"Version two" in files["pdf/SKILL.md"]
        assert server.served_uuid == head
        assert server.skill_uuid_or_name == "pdf"
        assert server.served_digest and server.served_digest.startswith("sha256:")
    finally:
        manager.cleanup_all_servers()


def test_a_vnfs_whose_reference_resolves_to_nothing_serves_an_empty_tree(vnfs_env):
    from skillberry_store.modules.vnfs_server_manager import VirtualNfsServerManager

    manager = VirtualNfsServerManager()
    ns = SimpleNamespace(
        name="f",
        uuid=str(_uuidlib.uuid4()),
        port=None,
        skill_uuid_or_name="nope",
        description="",
        protocol="webdav",
    )
    server = manager.add_server(ns)
    try:
        assert server.running
        assert server.served_uuid is None
        assert _exported(server) == {}
    finally:
        manager.cleanup_all_servers()


def test_load_servers_migrates_a_legacy_record_and_persists_its_state(vnfs_env):
    from skillberry_store.modules.vnfs_server_manager import VirtualNfsServerManager

    head = _skill_version(vnfs_env, "pdf")
    vnfs_uuid = str(_uuidlib.uuid4())
    # Written before this feature: a name in skill_uuid, no skill_uuid_or_name.
    vnfs_env["vnfs"].write_dict(
        vnfs_uuid, {"uuid": vnfs_uuid, "name": "legacy", "skill_uuid": "pdf"}
    )
    manager = VirtualNfsServerManager()
    try:
        server = manager.get_server("legacy", vnfs_uuid)
        assert server is not None
        assert "pdf/SKILL.md" in _exported(server)
        stored = vnfs_env["vnfs"].read_dict(vnfs_uuid)
        assert stored["skill_uuid_or_name"] == "pdf"
        assert stored["served_uuid"] == stored["skill_uuid"] == head
        assert stored["served_digest"] == server.served_digest
        assert stored["follow_status"] == "ok"
    finally:
        manager.cleanup_all_servers()


def test_load_servers_does_not_rewrite_an_unchanged_record(vnfs_env):
    from skillberry_store.modules.vnfs_server_manager import VirtualNfsServerManager

    _skill_version(vnfs_env, "pdf")
    vnfs_uuid = str(_uuidlib.uuid4())
    vnfs_env["vnfs"].write_dict(
        vnfs_uuid, {"uuid": vnfs_uuid, "name": "f", "skill_uuid_or_name": "pdf"}
    )
    VirtualNfsServerManager().cleanup_all_servers()
    first = dict(vnfs_env["vnfs"].read_dict(vnfs_uuid))
    with patch.object(vnfs_env["vnfs"], "write_dict") as write:
        VirtualNfsServerManager().cleanup_all_servers()
    write.assert_not_called()
    assert vnfs_env["vnfs"].read_dict(vnfs_uuid) == first
