"""Lifecycle manager for virtual NFS servers."""

import json
import logging
import threading
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set, Tuple

from skillberry_store.modules.skill_binding import (
    is_following,
    migrate_legacy_record,
    record_restart_state,
    resolve_binding,
    restart_served_uuid,
    skill_reference,
)
from skillberry_store.modules.vnfs_server import VirtualNfsServer, version_marker
from skillberry_store.modules.object_handler import get_object_handler
from skillberry_store.tools.configure import get_vnfs_directory
from skillberry_store.utils.utils import make_name_with_uuid

logger = logging.getLogger(__name__)


class VirtualNfsServerManager:
    """Manages virtual NFS servers for the Skillberry Store service.

    Loads persisted vNFS configurations from JSON files on startup and starts
    each server's filesystem backend.
    """

    def __init__(self, sts_url: str = "http://localhost:8000", app=None):
        self.servers: Dict[str, VirtualNfsServer] = {}
        self.sts_url = sts_url
        self.app = app
        self._lock = threading.RLock()

        self.vnfs_directory = get_vnfs_directory()
        self.vnfs_handler = get_object_handler("vnfs")

        logger.info(f"Loading vnfs_servers from {self.vnfs_directory}")
        self.load_servers()

    # ------------------------------------------------------------------
    # CRUD helpers
    # ------------------------------------------------------------------

    def add_server(self, schema) -> VirtualNfsServer:
        """Create, start, and register a new vNFS server.

        Args:
            schema: An object with the server's configuration: ``name``,
                ``uuid``, ``port``, ``protocol``, ``description``, and the skill
                binding (``skill_uuid_or_name``, ``update_policy``). The caller
                may pass ``served_uuid``, the version it already resolved; when
                absent, the reference is resolved here through
                :func:`resolve_binding` (docs/update-channel.md §11.2).

        Returns:
            The started VirtualNfsServer. Its ``served_uuid`` and
            ``served_digest`` say what it serves.
        """
        # Generate unique runtime server name using composite name
        runtime_server_name = make_name_with_uuid(schema.name, schema.uuid)
        logger.info(f"Adding vnfs_server: {runtime_server_name}")
        binding = {
            "skill_uuid_or_name": getattr(schema, "skill_uuid_or_name", None),
            "skill_uuid": getattr(schema, "skill_uuid", None),
        }
        migrate_legacy_record(binding)
        if hasattr(schema, "served_uuid"):
            served_uuid = schema.served_uuid
        else:
            served_uuid = resolve_binding(binding, get_object_handler("skill"))
        skill, tools, snippets, tool_modules = self._resolve_skill(served_uuid)

        with self._lock:
            server = VirtualNfsServer(
                name=runtime_server_name,
                skill_uuid=served_uuid,
                port=schema.port,
                protocol=getattr(schema, "protocol", "webdav"),
                description=schema.description or "",
                uuid=schema.uuid,
            )
            server.skill_uuid_or_name = skill_reference(binding)
            server.update_policy = getattr(schema, "update_policy", None) or "auto"
            server.start(skill, tools, snippets, tool_modules)
            self.servers[runtime_server_name] = server

        logger.info(
            f"Added and started vnfs_server '{runtime_server_name}' on port {server.port}"
        )
        return server

    def remove_server(self, name: str, uuid: str) -> None:
        """Remove a virtual NFS server.

        Args:
            name: The human-readable name of the virtual NFS server.
            uuid: The UUID of the VNFS object.
        """
        runtime_server_name = make_name_with_uuid(name, uuid)

        with self._lock:
            if runtime_server_name in self.servers:
                logger.info(f"Removing vnfs_server: {runtime_server_name}")
                try:
                    self.servers[runtime_server_name].stop()
                except Exception as exc:
                    logger.warning(
                        f"Failed to stop vnfs_server '{runtime_server_name}': {exc}"
                    )
                del self.servers[runtime_server_name]
            else:
                logger.debug(f"vnfs_server '{runtime_server_name}' not found")

    def get_server(self, name: str, uuid: str) -> Optional[VirtualNfsServer]:
        """Get a virtual NFS server by name and UUID.

        Args:
            name: The human-readable name of the virtual NFS server.
            uuid: The UUID of the VNFS object.

        Returns:
            VirtualNfsServer: The virtual NFS server instance, or None if not found.
        """
        runtime_server_name = make_name_with_uuid(name, uuid)
        logger.debug(f"Getting vnfs_server with composite name: {runtime_server_name}")

        with self._lock:
            return self.servers.get(runtime_server_name)

    def list_servers(self) -> List[str]:
        with self._lock:
            return list(self.servers.keys())

    # ------------------------------------------------------------------
    # Skill follow (docs/update-channel.md §11.4, §11.5)
    # ------------------------------------------------------------------

    def all_servers(self) -> List[VirtualNfsServer]:
        """Every runtime server."""
        with self._lock:
            return list(self.servers.values())

    def get_server_by_uuid(self, uuid: str) -> Optional[VirtualNfsServer]:
        """The runtime server of the vNFS record ``uuid``, or ``None``."""
        with self._lock:
            for server in self.servers.values():
                if server.uuid == uuid:
                    return server
        return None

    def find_servers(
        self, names: Set[str], served_uuids: Set[str]
    ) -> List[VirtualNfsServer]:
        """Runtime servers that follow one of ``names`` or serve one of
        ``served_uuids`` (§11.4). There are few servers, so this is a scan
        rather than an index that would have to be kept consistent.
        """
        found = []
        with self._lock:
            for server in self.servers.values():
                ref = server.skill_uuid_or_name
                follows = ref in names and is_following({"skill_uuid_or_name": ref})
                if follows or (
                    server.served_uuid is not None
                    and server.served_uuid in served_uuids
                ):
                    found.append(server)
        return found

    def build_version(
        self, served_uuid: Optional[str]
    ) -> Tuple[Dict[str, bytes], str, Optional[str]]:
        """Build the tree a server would serve for ``served_uuid``.

        Gathers through :meth:`_resolve_skill`, the same path a startup build
        uses, so a refresh and a boot hash identical inputs (§11.3).

        Returns:
            ``(files, digest, skill_name)``.
        """
        from skillberry_store.tools.anthropic.exporter import (
            build_skill_files,
            tree_digest,
        )

        skill, tools, snippets, tool_modules = self._resolve_skill(served_uuid)
        files = build_skill_files(skill, tools, snippets, tool_modules)
        return files, tree_digest(files), (skill or {}).get("name")

    def apply_version(
        self,
        server: VirtualNfsServer,
        served_uuid: Optional[str],
        files: Dict[str, bytes],
        digest: str,
        skill_name: Optional[str],
        served_at: str,
    ) -> None:
        """Swap ``server`` to a tree built by :meth:`build_version`."""
        marker = version_marker(
            server.skill_uuid_or_name, skill_name, served_uuid, digest, served_at
        )
        server.apply(files, marker)
        server.skill_uuid = served_uuid

    def get_server_details(self, name: str, uuid: str) -> Dict[str, Any]:
        """Get detailed information about a virtual NFS server.

        Args:
            name: The human-readable name of the virtual NFS server.
            uuid: The UUID of the VNFS object.

        Returns:
            Dict[str, Any]: A dictionary containing server details.

        Raises:
            ValueError: If the virtual NFS server is not found.
        """
        runtime_server_name = make_name_with_uuid(name, uuid)
        logger.debug(f"Getting details of vnfs_server: {runtime_server_name}")

        with self._lock:
            server = self.get_server(name, uuid)
            if server is None:
                raise ValueError(f"vnfs_server '{name}' not found")
            return {
                "name": server.name,
                "description": server.description,
                "port": server.port,
                "protocol": server.protocol,
                "running": server.running,
                "export_path": str(server.export_path),
                "served_path": (
                    str(server.served_path) if server.served_path else None
                ),
            }

    # ------------------------------------------------------------------
    # Startup / shutdown
    # ------------------------------------------------------------------

    def load_servers(self) -> None:
        """Read persisted JSON files and start a runtime server for each."""
        try:
            # Get all VNFS server resources
            vnfs_resources = self.vnfs_handler.list_all_dicts()

            for data in vnfs_resources:
                # A copy: list_all_dicts hands out the live dict-cache entries,
                # and loading may migrate the record and update its state.
                data = dict(data)
                name = data.get("name")
                uuid = data.get("uuid")
                if not name or not uuid:
                    continue

                try:
                    # §11.7.2 / §11.2.1: migrate a legacy record, then resolve
                    # through the same lookup every other reference uses, so a
                    # name works (it used to start an empty export).
                    migrated = migrate_legacy_record(data)
                    # The restart rule (§11.5): under notify, rebuild the
                    # version already served, so a restart never applies a
                    # pending change silently (R7).
                    served_uuid = restart_served_uuid(data, get_object_handler("skill"))
                    skill, tools, snippets, tool_modules = self._resolve_skill(
                        served_uuid
                    )

                    # Use composite name for uniqueness
                    runtime_server_name = make_name_with_uuid(name, uuid)
                    server = VirtualNfsServer(
                        name=runtime_server_name,
                        skill_uuid=served_uuid,
                        port=data.get("port"),
                        protocol=data.get("protocol", "webdav"),
                        description=data.get("description", ""),
                        uuid=uuid,
                    )
                    server.skill_uuid_or_name = skill_reference(data)
                    server.update_policy = data.get("update_policy") or "auto"
                    server.start(skill, tools, snippets, tool_modules)
                    self.servers[runtime_server_name] = server
                    logger.info(
                        f"Loaded vnfs_server '{runtime_server_name}' on port {server.port}"
                    )
                    self._persist_served_state(
                        data, served_uuid, server.served_digest, migrated
                    )
                except Exception as exc:
                    logger.error(f"Failed to load vnfs_server '{name}': {exc}")

            logger.info(
                f"Loaded {len(self.servers)} vnfs_servers from {self.vnfs_directory}"
            )
        except Exception as exc:
            logger.error(f"Failed to load vnfs_servers: {exc}")

    def cleanup_all_servers(self) -> None:
        """Stop and clean up all running vNFS servers (called on shutdown)."""
        logger.info("Cleaning up all vNFS servers...")
        with self._lock:
            for name in list(self.servers.keys()):
                try:
                    self.servers[name].stop()
                except Exception as exc:
                    logger.warning(f"Error stopping vNFS server '{name}': {exc}")
            self.servers.clear()
        logger.info("All vNFS servers cleaned up")

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _persist_served_state(
        self,
        data: Dict[str, Any],
        served_uuid: Optional[str],
        served_digest: Optional[str],
        migrated: bool,
    ) -> None:
        """Write the served state of a loaded server back to its record.

        Records what is now served and, under ``notify``, any difference from
        the target as pending. Written only when something changed.
        """
        now = datetime.now(timezone.utc).isoformat()
        target = resolve_binding(data, get_object_handler("skill"))
        if target == served_uuid:
            target_digest = served_digest
        else:
            _, target_digest, _ = self.build_version(target)
        changed = record_restart_state(
            data, served_uuid, served_digest, target, target_digest, now
        )
        if not (changed or migrated):
            return
        try:
            self.vnfs_handler.write_dict(data["uuid"], data)
        except Exception as exc:
            logger.warning(
                f"Could not persist the served state of vnfs_server "
                f"'{data.get('name')}': {exc}"
            )

    def _resolve_skill(self, skill_uuid: Optional[str]):
        """Return (skill_dict, tools_list, snippets_list, tool_modules) for a skill UUID.

        ``skill_uuid`` is an already-resolved version UUID (see
        :func:`resolve_binding`), or ``None`` for a server that serves nothing.
        This is the one place that gathers a vNFS server's export inputs, so a
        startup build and a refresh hash identical inputs (§11.3).
        """
        if not skill_uuid:
            return {}, [], [], {}

        try:
            # Use ObjectHandler for UUID-based access
            skills_handler = get_object_handler("skill")
            tools_handler = get_object_handler("tool")
            snippets_handler = get_object_handler("snippet")

            # Read skill dict by UUID
            skill_dict = skills_handler.read_dict(skill_uuid)

            # Get tool and snippet UUIDs from skill
            tool_uuids = skill_dict.get("tool_uuids", [])
            snippet_uuids = skill_dict.get("snippet_uuids", [])

            # Get tools and snippets by UUID
            tools = tools_handler.read_dicts(tool_uuids) if tool_uuids else []
            snippets = (
                snippets_handler.read_dicts(snippet_uuids) if snippet_uuids else []
            )

            # Read tool modules from tool's UUID subdirectory
            tool_modules = {}
            for tool in tools:
                tool_uuid = tool.get("uuid")
                module_name = tool.get("module_name")
                tool_name = tool.get("name")

                if not tool_uuid or not module_name or not tool_name:
                    logger.warning(
                        f"Tool missing required fields: uuid={tool_uuid}, module_name={module_name}, name={tool_name}"
                    )
                    continue

                try:
                    content = tools_handler.read_file(
                        tool_uuid, module_name, raw_content=True
                    )
                    if isinstance(content, str):
                        tool_modules[tool_name] = content
                    else:
                        logger.warning(
                            f"Could not read module for tool '{tool_name}': content is not a string"
                        )
                except Exception as exc:
                    logger.warning(
                        f"Could not read module for tool '{tool_name}': {exc}"
                    )

            logger.info(
                f"Resolved skill '{skill_dict.get('name')}' with {len(tools)} tools and {len(snippets)} snippets"
            )
            return skill_dict, tools, snippets, tool_modules

        except Exception as exc:
            logger.error(f"Error resolving skill_uuid '{skill_uuid}': {exc}")
            return {}, [], [], {}
