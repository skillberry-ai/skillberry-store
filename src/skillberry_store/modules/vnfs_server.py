"""Virtual NFS server implementation with pluggable filesystem backends."""

import json
import logging
import os
import shutil
import socket
import tempfile
import threading
import weakref
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

# Written at the root of every version directory, next to ``<skill-name>/``
# (docs/update-channel.md §11.6.3). Agents look for skill directories, so a
# dotfile at the mount root is ignored by them, and a user can see which version
# is mounted. It is not part of the content digest (§11.3).
VERSION_MARKER = ".sbs-version.json"
VERSION_DIR_PREFIX = "v"
# How long an NFS swap waits for its mounts to be refreshed on the NFS loop.
SWAP_TIMEOUT_SECONDS = 30


def version_marker(
    skill_uuid_or_name: Optional[str],
    skill_name: Optional[str],
    skill_uuid: Optional[str],
    content_digest: Optional[str],
    served_at: str,
) -> Dict[str, Any]:
    """The contents of :data:`VERSION_MARKER` for one applied version."""
    from skillberry_store.modules.skill_binding import is_following

    if not skill_uuid_or_name:
        binding = None
    elif is_following({"skill_uuid_or_name": skill_uuid_or_name}):
        binding = "follow"
    else:
        binding = "pinned"
    return {
        "skill_uuid_or_name": skill_uuid_or_name,
        "skill_name": skill_name,
        "skill_uuid": skill_uuid,
        "content_digest": content_digest,
        "served_at": served_at,
        "binding": binding,
    }


class FilesystemServerBackend(ABC):
    """Abstract backend for serving a directory as a network filesystem."""

    @abstractmethod
    def start(self, export_path: str, port: int) -> None: ...

    @abstractmethod
    def stop(self) -> None: ...

    @abstractmethod
    def swap(self, export_path: str) -> None:
        """Serve ``export_path`` from now on, without restarting (§11.6.2).

        ``export_path`` is a fully written directory. Implementations must make
        the switch atomic: a reader sees either the old tree or the new one.
        """


_PATH_FS_CLASS = None


def path_fs_class():
    """The ``PathFS`` class: a read-only in-memory snapshot of a directory.

    Defined lazily because ShenanigaNFS is an optional import. ShenanigaNFS calls
    the filesystem factory **once per mount**, so every mounted client holds its
    own ``PathFS``. :meth:`replace_tree` refreshes one in place (§11.6.2):

    - every child of the root is removed (``remove_entry``) and the tree is
      repopulated, so the root entry, and with it the mount, survives;
    - ``SimpleFS._gen_fileid`` only counts up, so a handle to a removed file
      never resolves to a different file: it gets a stale-handle error. Stale
      handles are acceptable; serving the wrong file would not be.
    """
    global _PATH_FS_CLASS
    if _PATH_FS_CLASS is not None:
        return _PATH_FS_CLASS

    import math

    from shenaniganfs.fs import SimpleDirectory, SimpleFile, SimpleFS

    class PathFS(SimpleFS):
        """Read-only in-memory snapshot of a local directory."""

        def __init__(self, path: str, registry=None):
            super().__init__()
            self.read_only = True
            self.track_entry(SimpleDirectory(mode=0o0555, name=b"", root_dir=True))
            self.source_path = path
            self._populate(Path(path), self.root_dir)
            self.sanity_check()
            if registry is not None:
                registry.add(self)

        def replace_tree(self, path: str) -> None:
            """Replace everything under the root with the tree at ``path``."""
            for child_id in list(self.root_dir.child_ids):
                child = self.get_entry_by_id(child_id)
                if child is not None:
                    self.remove_entry(child)
            self.source_path = path
            self._populate(Path(path), self.root_dir)
            self.sanity_check()

        def _populate(self, dir_path: Path, parent) -> None:
            for item in sorted(dir_path.iterdir(), key=lambda p: p.name):
                if item.is_symlink():
                    continue
                if item.is_dir():
                    entry = SimpleDirectory(mode=0o0555, name=item.name.encode("utf-8"))
                    parent.link_child(entry)
                    self._populate(item, entry)
                elif item.is_file():
                    data = item.read_bytes()
                    entry = SimpleFile(
                        name=item.name.encode("utf-8"),
                        mode=0o0444,
                        contents=bytearray(data),
                        blocks=max(1, math.ceil(len(data) / self.block_size)),
                    )
                    parent.link_child(entry)

    _PATH_FS_CLASS = PathFS
    return PathFS


class ShenanigaNFSBackend(FilesystemServerBackend):
    """User-space NFSv3 via ShenanigaNFS. No root required."""

    def __init__(self):
        self._thread = None
        self._loop = None
        self._task = None
        # The directory a new mount snapshots. ShenanigaNFS calls the factory
        # once per mount, so reading it there makes new mounts see the current
        # version. Mounts that already exist are refreshed in place by
        # :meth:`swap`; a restart is deliberately not used, because it would
        # invalidate every mount (§11.6.2).
        self._export_path: Optional[str] = None
        # Every mounted PathFS. FileSystemManager holds the strong references,
        # so the set tracks exactly the live mounts.
        self._filesystems: "weakref.WeakSet" = weakref.WeakSet()

    def start(self, export_path: str, port: int) -> None:
        import asyncio
        import secrets

        try:
            from shenaniganfs.fs import VerifyingFileHandleEncoder
            from shenaniganfs.fs_manager import FileSystemManager
            from shenaniganfs.nfs3 import MountV3Service, NFSV3Service
            from shenaniganfs.server import TCPTransportServer

            path_fs_class()
        except ImportError as exc:
            raise RuntimeError(
                "ShenanigaNFS is not installed. "
                "Add 'git+https://github.com/JordanMilne/ShenanigaNFS.git#egg=shenanigaNFS' "
                "to your dependencies."
            ) from exc

        self._export_path = export_path
        handle_encoder = VerifyingFileHandleEncoder(hmac_secret=secrets.token_bytes(16))
        fs_manager = FileSystemManager(
            handle_encoder=handle_encoder,
            factories={b"/": self.make_filesystem},
        )

        transport_server = TCPTransportServer("0.0.0.0", port)
        transport_server.register_prog(MountV3Service(fs_manager))
        transport_server.register_prog(NFSV3Service(fs_manager))

        self._loop = asyncio.new_event_loop()
        self._task = None

        async def _serve():
            server = await transport_server.start()
            async with server:
                await server.serve_forever()

        async def _main():
            self._task = asyncio.current_task()
            await _serve()

        def _run():
            try:
                self._loop.run_until_complete(_main())
            except asyncio.CancelledError:
                pass  # clean shutdown

        self._thread = threading.Thread(target=_run, daemon=True)
        self._thread.start()
        logger.info(
            f"ShenanigaNFS backend started on port {port}, serving {export_path}"
        )

    def stop(self) -> None:
        if self._loop and self._loop.is_running() and self._task:
            self._loop.call_soon_threadsafe(self._task.cancel)
        logger.info("ShenanigaNFS backend stopped")

    def make_filesystem(self, call_ctx=None):
        """The mount factory: a ``PathFS`` of the current version, registered
        so that :meth:`swap` can refresh it in place."""
        return path_fs_class()(self._export_path, registry=self._filesystems)

    def swap(self, export_path: str) -> None:
        """Serve ``export_path`` to every mount, existing and new (§11.6.2).

        New mounts read the path in the factory. Existing mounts are refreshed
        with ``replace_tree``, scheduled on the backend's event loop so that
        every filesystem mutation happens on the thread that serves NFS; this
        waits until all of them are done.
        """
        self._export_path = export_path
        filesystems = list(self._filesystems)
        if not filesystems:
            return

        def _replace_all():
            for fs in filesystems:
                fs.replace_tree(export_path)

        loop = self._loop
        if loop is not None and loop.is_running():
            import concurrent.futures

            done: concurrent.futures.Future = concurrent.futures.Future()

            def _run():
                try:
                    _replace_all()
                    done.set_result(None)
                except Exception as exc:  # surfaced to the caller below
                    done.set_exception(exc)

            loop.call_soon_threadsafe(_run)
            done.result(timeout=SWAP_TIMEOUT_SECONDS)
        else:
            _replace_all()
        logger.info(
            f"ShenanigaNFS backend now serves {export_path} "
            f"({len(filesystems)} mount(s) refreshed in place)"
        )


_SWAPPABLE_PROVIDER_CLASS = None


def swappable_filesystem_provider_class():
    """The ``SwappableFilesystemProvider`` class (wsgidav is imported lazily).

    A read-only ``FilesystemProvider`` whose served directory can be swapped
    while requests are in flight (§11.6.2):

    - ``swap`` assigns ``root_folder_path``, which wsgidav's
      ``_loc_to_file_path`` reads once per request. A single attribute
      assignment is atomic in CPython, so every request resolves against either
      the old tree or the new one.
    - wsgidav (4.4) also checks each resolved path against
      ``root_folder_path_real``, captured once in ``__init__``. That is pinned to
      the *jail*, the server root that holds every version directory, so the
      check keeps passing after a swap without a second, non-atomic assignment.
    - Because the jail also holds the previous version directory, a ``..``
      segment is refused outright: a client must not reach another version.

    A unit test pins the wsgidav behaviour this relies on, so an upgrade that
    changes it fails loudly.
    """
    global _SWAPPABLE_PROVIDER_CLASS
    if _SWAPPABLE_PROVIDER_CLASS is not None:
        return _SWAPPABLE_PROVIDER_CLASS

    from wsgidav.dav_error import HTTP_FORBIDDEN, DAVError
    from wsgidav.fs_dav_provider import FilesystemProvider

    class SwappableFilesystemProvider(FilesystemProvider):
        def __init__(self, root_folder: str, jail_folder: Optional[str] = None):
            super().__init__(root_folder, readonly=True, fs_opts={})
            self.jail_folder = os.path.abspath(jail_folder or root_folder)
            self.root_folder_path_real = os.path.realpath(self.jail_folder)
            self._check_in_jail(self.root_folder_path)

        def _check_in_jail(self, folder: str) -> None:
            real = os.path.realpath(folder)
            if not self._is_equal_or_child_path(self.root_folder_path_real, real):
                raise ValueError(f"{folder!r} is outside {self.jail_folder!r}")

        def swap(self, root_folder: str) -> None:
            folder = os.path.abspath(root_folder)
            if not os.path.isdir(folder):
                raise ValueError(f"Invalid root path: {folder}")
            self._check_in_jail(folder)
            self.root_folder_path = folder

        def _loc_to_file_path(self, path: str, environ: dict = None):
            if ".." in path.split("/"):
                raise DAVError(HTTP_FORBIDDEN, "'..' is not allowed in a path")
            return super()._loc_to_file_path(path, environ)

    _SWAPPABLE_PROVIDER_CLASS = SwappableFilesystemProvider
    return SwappableFilesystemProvider


class WebDavBackend(FilesystemServerBackend):
    """WebDAV via wsgidav. Serves export_path as a read-only static file tree."""

    def __init__(self, jail_root: Optional[str] = None):
        self._server = None
        self._thread = None
        self._provider = None
        # The directory every served version lives under (§11.6.1).
        self._jail_root = jail_root

    def start(self, export_path: str, port: int) -> None:
        try:
            from wsgidav.wsgidav_app import WsgiDAVApp
            from cheroot import wsgi as cheroot_wsgi
        except ImportError as exc:
            raise RuntimeError(
                "wsgidav / cheroot is not installed. "
                "Add 'wsgidav>=4.3' to your dependencies."
            ) from exc

        self._provider = swappable_filesystem_provider_class()(
            export_path, jail_folder=self._jail_root
        )
        config = {
            "host": "0.0.0.0",
            "port": port,
            "provider_mapping": {"/": self._provider},
            "simple_dc": {"user_mapping": {"*": True}},
            "verbose": 0,
        }
        app = WsgiDAVApp(config)
        server_args = {
            "bind_addr": ("0.0.0.0", port),
            "wsgi_app": app,
        }
        self._server = cheroot_wsgi.Server(**server_args)

        def _run():
            self._server.start()

        self._thread = threading.Thread(target=_run, daemon=True)
        self._thread.start()
        logger.info(f"WebDAV backend started on port {port}, serving {export_path}")

    def stop(self) -> None:
        if self._server:
            try:
                self._server.stop()
            except Exception as exc:
                logger.warning(f"Error stopping WebDAV server: {exc}")
        logger.info("WebDAV backend stopped")

    def swap(self, export_path: str) -> None:
        """Serve ``export_path`` from the next request on (§11.6.2)."""
        if self._provider is None:
            raise RuntimeError("WebDAV backend is not started")
        self._provider.swap(export_path)
        logger.info(f"WebDAV backend now serves {export_path}")


class VirtualNfsServer:
    """Represents a virtual NFS endpoint that serves a skill as a filesystem."""

    def __init__(
        self,
        name: str,
        skill_uuid: Optional[str],
        port: Optional[int],
        protocol: str = "webdav",
        description: str = "",
        uuid: Optional[str] = None,
    ):
        self.name = name
        # The skill version this server serves (docs/update-channel.md §11.1).
        self.skill_uuid = skill_uuid
        self.description = description
        self.protocol = protocol
        self.uuid = uuid or name
        # Binding and served state, set by the manager. Kept on the runtime so
        # that finding the servers a skill change affects is a scan of the
        # runtime servers, with no separate index to keep consistent (§11.4).
        self.skill_uuid_or_name: Optional[str] = None
        self.update_policy: str = "auto"
        self.served_digest: Optional[str] = None

        if port is None:
            self.port = self._find_available_port()
        else:
            if not self._is_port_available(port):
                raise ValueError(f"Port {port} is not available")
            self.port = port

        # The server's root directory. Each applied version is written into a
        # fresh subdirectory, ``v<N>/``, and ``served_path`` is the current one
        # (§11.6.1).
        self.export_path = Path(tempfile.mkdtemp(prefix=f"vnfs_{self.uuid}_"))
        self.served_path: Optional[Path] = None
        self._version = 0
        self._apply_lock = threading.Lock()
        self.backend: FilesystemServerBackend = (
            ShenanigaNFSBackend()
            if protocol == "nfs"
            else WebDavBackend(jail_root=str(self.export_path))
        )
        self.running = False

    # ------------------------------------------------------------------
    # Port helpers (same logic as VirtualMcpServer)
    # ------------------------------------------------------------------

    def _is_port_available(self, port: int) -> bool:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            # SO_REUSEADDR, as cheroot and uvicorn set on their listeners: the
            # probe must refuse only a live listener, not a port in TIME_WAIT.
            # A server's own stop() leaves one (cheroot connects to itself to
            # unblock accept()), so without it an update that keeps the port
            # failed at random with "Port N is not available".
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("127.0.0.1", port))
                return True
            except socket.error:
                return False

    def _find_available_port(self, start_port: Optional[int] = None) -> int:
        if start_port is None:
            start_port = int(os.environ.get("VNFS_SERVERS_START_PORT", 11000))
        port = start_port
        while not self._is_port_available(port):
            port += 1
        return port

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def start(
        self,
        skill: Dict,
        tools: List[Dict],
        snippets: List[Dict],
        tool_modules: Optional[Dict[str, str]] = None,
    ) -> None:
        """Generate files then start the backend server.

        Builds the tree once and uses that one build for both the content digest
        and the files written, so the digest is exactly what is served (§11.3).
        An empty ``skill`` serves an empty tree.
        """
        from datetime import datetime, timezone

        from skillberry_store.tools.anthropic.exporter import (
            build_skill_files,
            tree_digest,
        )

        files = build_skill_files(skill, tools, snippets, tool_modules)
        digest = tree_digest(files)
        marker = version_marker(
            self.skill_uuid_or_name,
            (skill or {}).get("name"),
            self.skill_uuid,
            digest,
            datetime.now(timezone.utc).isoformat(),
        )
        with self._apply_lock:
            self.served_path = self._write_version(files, marker)
            self.served_digest = digest
        self.backend.start(str(self.served_path), self.port)
        self.running = True
        logger.info(
            f"VirtualNfsServer '{self.name}' started on port {self.port} "
            f"({self.protocol}), served_path={self.served_path}"
        )

    def _write_version(self, files: Dict[str, bytes], marker: Dict[str, Any]) -> Path:
        """Write one version into a fresh ``v<N>/`` directory and return it."""
        from skillberry_store.tools.anthropic.exporter import write_skill_files

        self._version += 1
        path = self.export_path / f"{VERSION_DIR_PREFIX}{self._version}"
        write_skill_files(files, str(path))
        (path / VERSION_MARKER).write_text(
            json.dumps(marker, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        return path

    def apply(self, files: Dict[str, bytes], marker: Dict[str, Any]) -> Path:
        """Serve a new version without restarting the server (§11.6.1).

        Writes ``files`` and the marker into a fresh version directory, then
        swaps the backend to it, so a reader sees the old tree or the new one in
        full, never a half-written one. The previous directory is kept until
        the next swap, so reads already in progress can finish; older ones are
        deleted.

        Returns:
            The new ``served_path``.
        """
        with self._apply_lock:
            path = self._write_version(files, marker)
            previous = self.served_path
            if self.running:
                self.backend.swap(str(path))
            self.served_path = path
            self.served_digest = marker.get("content_digest")
            self._prune(keep={path, previous})
        logger.info(f"VirtualNfsServer '{self.name}' now serves {path}")
        return path

    def _prune(self, keep) -> None:
        """Delete every version directory not in ``keep``."""
        for entry in self.export_path.iterdir():
            if (
                entry.is_dir()
                and entry.name.startswith(VERSION_DIR_PREFIX)
                and entry not in keep
            ):
                shutil.rmtree(entry, ignore_errors=True)

    def stop(self) -> None:
        """Stop backend and clean up temp directory."""
        try:
            self.backend.stop()
        except Exception as exc:
            logger.warning(f"Error stopping backend for '{self.name}': {exc}")
        shutil.rmtree(self.export_path, ignore_errors=True)
        self.running = False
        logger.info(f"VirtualNfsServer '{self.name}' stopped")

    @property
    def served_uuid(self) -> Optional[str]:
        """The skill version this server serves; the same as ``skill_uuid``."""
        return self.skill_uuid

    def to_dict(self) -> Dict:
        return {
            "name": self.name,
            "skill_uuid": self.skill_uuid,
            "port": self.port,
            "protocol": self.protocol,
            "description": self.description,
            "running": self.running,
            "export_path": str(self.export_path),
            "served_path": str(self.served_path) if self.served_path else None,
        }
