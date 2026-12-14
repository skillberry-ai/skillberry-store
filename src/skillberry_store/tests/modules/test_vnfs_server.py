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
    """The files the server serves, without the version marker."""
    from skillberry_store.modules.vnfs_server import VERSION_MARKER

    root = Path(server.served_path)
    return {
        str(p.relative_to(root)): p.read_bytes()
        for p in root.rglob("*")
        if p.is_file() and p.name != VERSION_MARKER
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


# ── Version directories and swaps (docs/update-channel.md §11.6, stage 2) ──

import json
import threading as _threading
import time


def _tree(description: str, extra_file: bool = True) -> dict:
    files = {"pdf/SKILL.md": f"---\nname: pdf\ndescription: {description}\n---\n".encode()}
    if extra_file:
        files["pdf/reference/guide.md"] = f"guide for {description}\n".encode()
    return files


@pytest.fixture()
def dav_server(monkeypatch):
    """A VirtualNfsServer whose WebDAV backend builds the real provider but
    binds no socket, so the provider can be driven directly."""
    from skillberry_store.modules.vnfs_server import (
        VirtualNfsServer,
        WebDavBackend,
        swappable_filesystem_provider_class,
    )

    def fake_start(self, export_path, port):
        self._provider = swappable_filesystem_provider_class()(
            export_path, jail_folder=self._jail_root
        )

    monkeypatch.setattr(WebDavBackend, "start", fake_start)
    monkeypatch.setattr(WebDavBackend, "stop", lambda self: None)
    server = VirtualNfsServer(
        name="s", skill_uuid=None, port=None, protocol="webdav", uuid="u-1"
    )
    server.skill_uuid_or_name = "pdf"
    server.start({}, [], [], {})
    yield server
    server.stop()


def _marker(digest="sha256:x"):
    from skillberry_store.modules.vnfs_server import version_marker

    return version_marker("pdf", "pdf", "11111111-1111-4111-8111-111111111111", digest, "t")


def _read_tree(root: str) -> dict:
    from skillberry_store.modules.vnfs_server import VERSION_MARKER

    base = Path(root)
    return {
        str(p.relative_to(base)): p.read_bytes()
        for p in base.rglob("*")
        if p.is_file() and p.name != VERSION_MARKER
    }


def test_apply_serves_the_new_tree_through_the_provider(dav_server):
    provider = dav_server.backend._provider
    dav_server.apply(_tree("one"), _marker())
    path = provider._loc_to_file_path("/pdf/SKILL.md")
    assert path.startswith(str(dav_server.served_path))
    assert b"one" in Path(path).read_bytes()
    dav_server.apply(_tree("two"), _marker())
    assert b"two" in Path(provider._loc_to_file_path("/pdf/SKILL.md")).read_bytes()


def test_a_swap_is_atomic_a_reader_sees_the_old_or_new_tree_in_full(dav_server):
    provider = dav_server.backend._provider
    old, new = _tree("old"), _tree("new")
    dav_server.apply(old, _marker())
    seen, errors = [], []
    stop = _threading.Event()

    def reader():
        while not stop.is_set():
            try:
                # One "request": resolve the root once, then read every file.
                seen.append(_read_tree(provider._loc_to_file_path("/")))
            except Exception as exc:  # pragma: no cover - reported below
                errors.append(exc)

    thread = _threading.Thread(target=reader)
    thread.start()
    try:
        for i in range(40):
            dav_server.apply(new if i % 2 == 0 else old, _marker())
            time.sleep(0.005)
    finally:
        stop.set()
        thread.join()
    assert not errors
    assert seen
    assert all(tree in (old, new) for tree in seen)


def test_files_removed_upstream_disappear(dav_server):
    provider = dav_server.backend._provider
    dav_server.apply(_tree("one", extra_file=True), _marker())
    assert Path(provider._loc_to_file_path("/pdf/reference/guide.md")).exists()
    dav_server.apply(_tree("two", extra_file=False), _marker())
    assert not Path(provider._loc_to_file_path("/pdf/reference/guide.md")).exists()


def test_the_previous_version_directory_is_kept_for_one_swap(dav_server):
    first = dav_server.served_path
    second = dav_server.apply(_tree("two"), _marker())
    assert first.exists() and second.exists()
    third = dav_server.apply(_tree("three"), _marker())
    assert not first.exists()
    assert second.exists() and third.exists()
    versions = sorted(p.name for p in dav_server.export_path.iterdir())
    assert versions == sorted([second.name, third.name])
    # export_path keeps its meaning: the server root holding the versions.
    assert third.parent == dav_server.export_path


def test_the_marker_contents(dav_server):
    from skillberry_store.modules.vnfs_server import VERSION_MARKER, version_marker

    marker = version_marker(
        "pdf", "pdf", "11111111-1111-4111-8111-111111111111", "sha256:abc", "2026-01-01"
    )
    path = dav_server.apply(_tree("one"), marker)
    stored = json.loads((path / VERSION_MARKER).read_text())
    assert stored == {
        "skill_uuid_or_name": "pdf",
        "skill_name": "pdf",
        "skill_uuid": "11111111-1111-4111-8111-111111111111",
        "content_digest": "sha256:abc",
        "served_at": "2026-01-01",
        "binding": "follow",
    }
    assert dav_server.served_digest == "sha256:abc"
    # The marker sits at the version root, next to <skill-name>/.
    assert sorted(p.name for p in path.iterdir()) == [VERSION_MARKER, "pdf"]


def test_the_marker_binding():
    from skillberry_store.modules.vnfs_server import version_marker

    pinned = version_marker("11111111-1111-4111-8111-111111111111", "pdf", None, None, "t")
    assert pinned["binding"] == "pinned"
    assert version_marker(None, None, None, None, "t")["binding"] is None


def test_the_marker_is_not_part_of_the_digest(dav_server):
    """start() hashes the built files; the marker is written afterwards."""
    from skillberry_store.tools.anthropic.exporter import tree_digest

    assert dav_server.served_digest == tree_digest({})


def test_the_provider_refuses_parent_segments_and_swaps_outside_its_jail(dav_server, tmp_path):
    from wsgidav.dav_error import DAVError

    provider = dav_server.backend._provider
    dav_server.apply(_tree("one"), _marker())
    with pytest.raises(DAVError):
        provider._loc_to_file_path("/../v1/pdf/SKILL.md")
    with pytest.raises(ValueError):
        provider.swap(str(tmp_path))


def test_wsgidav_resolves_root_folder_path_per_request(tmp_path):
    """Pin test (§11.6.2): the swap relies on this wsgidav behaviour.

    ``FilesystemProvider._loc_to_file_path`` must read ``root_folder_path`` on
    every call, and check containment against ``root_folder_path_real``. If an
    upgrade caches the root elsewhere, a swap would silently stop working.
    """
    from wsgidav.dav_error import DAVError
    from wsgidav.fs_dav_provider import FilesystemProvider

    jail = tmp_path / "jail"
    (jail / "a").mkdir(parents=True)
    (jail / "b").mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    provider = FilesystemProvider(str(jail / "a"), readonly=True, fs_opts={})
    assert provider._loc_to_file_path("/x") == str(jail / "a" / "x")
    provider.root_folder_path_real = str(jail.resolve())
    provider.root_folder_path = str(jail / "b")
    assert provider._loc_to_file_path("/x") == str(jail / "b" / "x")
    provider.root_folder_path = str(outside)
    with pytest.raises(DAVError):
        provider._loc_to_file_path("/x")


def test_nfs_swap_points_new_mounts_at_the_new_tree():
    from skillberry_store.modules.vnfs_server import ShenanigaNFSBackend

    backend = ShenanigaNFSBackend()
    backend.swap("/tmp/v2")
    assert backend._export_path == "/tmp/v2"


# ── NFS: live refresh of mounted PathFS instances (§11.6.2, stage 3) ──


def _write_tree(root: Path, files: dict) -> Path:
    for rel, content in files.items():
        dest = root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(content)
    return root


@pytest.fixture()
def nfs_trees(tmp_path):
    a = _write_tree(tmp_path / "v1", {"pdf/SKILL.md": b"one", "pdf/old.md": b"old"})
    b = _write_tree(tmp_path / "v2", {"pdf/SKILL.md": b"two", "pdf/new.md": b"new"})
    return str(a), str(b)


def _read(fs, *names):
    entry = fs.root_dir
    for name in names:
        entry = fs.lookup(entry, name.encode())
        if entry is None:
            return None
    return bytes(fs.read(entry, 0, 1 << 20))


def _non_root_ids(fs):
    return {fid for fid, e in fs.entries.items() if not getattr(e, "root_dir", False)}


def test_after_replace_tree_lookup_finds_the_new_files(nfs_trees):
    from skillberry_store.modules.vnfs_server import path_fs_class

    a, b = nfs_trees
    fs = path_fs_class()(a)
    assert _read(fs, "pdf", "SKILL.md") == b"one"
    fs.replace_tree(b)
    assert _read(fs, "pdf", "SKILL.md") == b"two"
    assert _read(fs, "pdf", "new.md") == b"new"
    assert _read(fs, "pdf", "old.md") is None


def test_removed_fileids_resolve_to_none(nfs_trees):
    from skillberry_store.modules.vnfs_server import path_fs_class

    a, b = nfs_trees
    fs = path_fs_class()(a)
    old_ids = _non_root_ids(fs)
    fs.replace_tree(b)
    assert old_ids
    assert all(fs.get_entry_by_id(fid) is None for fid in old_ids)


def test_fileids_are_never_reused(nfs_trees):
    from skillberry_store.modules.vnfs_server import path_fs_class

    a, b = nfs_trees
    fs = path_fs_class()(a)
    seen = _non_root_ids(fs)
    for path in (b, a, b):
        fs.replace_tree(path)
        current = _non_root_ids(fs)
        # A stale handle can only ever miss, never land on a different file.
        assert not (current & seen)
        seen |= current


def test_the_root_survives_and_sanity_check_passes(nfs_trees):
    from skillberry_store.modules.vnfs_server import path_fs_class

    a, b = nfs_trees
    fs = path_fs_class()(a)
    root_id = fs.root_dir.fileid
    fs.replace_tree(b)
    fs.sanity_check()
    assert fs.root_dir.fileid == root_id
    assert fs.get_entry_by_id(root_id) is fs.root_dir


def test_two_mounts_from_the_factory_are_both_updated(nfs_trees):
    from skillberry_store.modules.vnfs_server import ShenanigaNFSBackend

    a, b = nfs_trees
    backend = ShenanigaNFSBackend()
    backend._export_path = a
    first, second = backend.make_filesystem(), backend.make_filesystem()
    backend.swap(b)
    for fs in (first, second):
        assert _read(fs, "pdf", "SKILL.md") == b"two"


def test_a_factory_call_after_a_swap_reads_the_new_tree(nfs_trees):
    from skillberry_store.modules.vnfs_server import ShenanigaNFSBackend

    a, b = nfs_trees
    backend = ShenanigaNFSBackend()
    backend._export_path = a
    backend.swap(b)
    assert _read(backend.make_filesystem(), "pdf", "SKILL.md") == b"two"


def test_a_swap_mutates_mounts_on_the_nfs_loop(nfs_trees):
    """Every filesystem mutation happens on the thread that serves NFS."""
    import asyncio

    from skillberry_store.modules.vnfs_server import ShenanigaNFSBackend

    a, b = nfs_trees
    backend = ShenanigaNFSBackend()
    backend._export_path = a
    fs = backend.make_filesystem()
    loop = asyncio.new_event_loop()
    thread = _threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    threads = []
    original = fs.replace_tree

    def recording(path):
        threads.append(_threading.get_ident())
        original(path)

    fs.replace_tree = recording
    try:
        backend._loop = loop
        backend.swap(b)
        assert threads == [thread.ident]
        assert _read(fs, "pdf", "SKILL.md") == b"two"
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=5)
        loop.close()


def test_a_mount_that_is_gone_is_not_refreshed(nfs_trees):
    import gc

    from skillberry_store.modules.vnfs_server import ShenanigaNFSBackend

    a, b = nfs_trees
    backend = ShenanigaNFSBackend()
    backend._export_path = a
    backend.make_filesystem()  # dropped at once: nothing holds it
    gc.collect()
    assert len(backend._filesystems) == 0
    backend.swap(b)  # nothing to refresh, and no error


def test_a_swap_on_a_started_nfs_backend_refreshes_its_mounts(nfs_trees):
    """The real backend: its own serving loop runs the refresh."""
    from skillberry_store.modules.vnfs_server import ShenanigaNFSBackend

    a, b = nfs_trees
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    backend = ShenanigaNFSBackend()
    backend.start(a, port)
    try:
        deadline = time.monotonic() + 5
        while not (backend._loop and backend._loop.is_running()):
            assert time.monotonic() < deadline, "NFS loop did not start"
            time.sleep(0.01)
        mount = backend.make_filesystem()  # what a MOUNT call does
        assert _read(mount, "pdf", "SKILL.md") == b"one"
        backend.swap(b)
        assert _read(mount, "pdf", "SKILL.md") == b"two"
        assert _read(backend.make_filesystem(), "pdf", "new.md") == b"new"
    finally:
        backend.stop()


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
    from skillberry_store.modules.vnfs_server import VirtualNfsServer

    probe = VirtualNfsServer.__new__(VirtualNfsServer)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("0.0.0.0", 0))
        listener.listen()
        assert probe._is_port_available(listener.getsockname()[1]) is False


def test_port_probe_accepts_a_port_in_time_wait():
    from skillberry_store.modules.vnfs_server import VirtualNfsServer

    probe = VirtualNfsServer.__new__(VirtualNfsServer)
    assert probe._is_port_available(_port_in_time_wait()) is True
