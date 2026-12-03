import json
import logging
import os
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
from skillberry_store.modules.vmcp_server import FastMCPInternalsError, VirtualMcpServer
from skillberry_store.modules.object_handler import get_object_handler
from skillberry_store.tools.configure import get_vmcp_directory
from skillberry_store.utils.utils import make_name_with_uuid

logger = logging.getLogger(__name__)


class VirtualMcpServerManager:
    """Manages virtual MCP servers for the Skillberry Store service.

    This class provides functionality to create, manage, and persist virtual MCP servers
    that can be dynamically created from tool search results or manually configured.

    Loads servers from VmcpSchema JSON files in the vmcp directory on startup.
    """

    def __init__(self, sts_url: str = "http://localhost:8000", app=None):
        """Initialize the virtual MCP server manager.

        Args:
            sts_url: The STS server URL to use for tool execution.
            app: The SBS FastAPI app instance for direct method calls.

        Loads existing virtual MCP servers from VmcpSchema JSON files.
        """
        self.servers: Dict[str, VirtualMcpServer] = {}
        self.sts_url = sts_url
        self.app = app
        self._lock = threading.RLock()

        # Use the same directory as vmcp_api for consistency
        self.vmcp_directory = get_vmcp_directory()
        self.vmcp_handler = get_object_handler("vmcp")

        # Initialize handlers for skills, tools, and snippets
        self.skills_handler = get_object_handler("skill")
        self.tools_handler = get_object_handler("tool")
        self.snippets_handler = get_object_handler("snippet")

        logger.info(f"Loading vmcp_servers from {self.vmcp_directory}")
        self.load_servers()

    def add_server(
        self,
        name: str,
        uuid: str,
        description: str,
        port: Optional[int],
        tools: list,
        snippets: Optional[list] = None,
        env_id: str = "",
        skill_uuid_or_name: Optional[str] = None,
        served_uuid: Optional[str] = None,
        update_policy: Optional[str] = None,
    ) -> VirtualMcpServer:
        """Add a new virtual MCP server.

        Args:
            name: The human-readable name of the virtual MCP server.
            uuid: The unique UUID of the VMCP object.
            description: A description of the virtual MCP server.
            port: The port number for the server (optional, auto-assigned if None).
            tools: List of tool UUIDs to include in the server.
            snippets: List of snippet UUIDs to include as prompts in the server (optional).
            env_id: A string representing the environment id to be used for this server (Optional).
            skill_uuid_or_name: The server's skill reference (§11.1).
            served_uuid: The skill version ``tools`` and ``snippets`` come from.
            update_policy: ``auto`` or ``notify``.

        Returns:
            VirtualMcpServer: The created virtual MCP server instance. Its
                ``served_uuid`` and ``served_digest`` say what it serves.

        Raises:
            Exception: If error occurred
        """
        # Generate unique runtime server name
        runtime_server_name = make_name_with_uuid(name, uuid)
        logger.info(f"Adding vmcp_server: {runtime_server_name}")

        with self._lock:
            server = VirtualMcpServer(
                name=runtime_server_name,
                description=description,
                port=port,
                tools=tools,
                snippets=snippets or [],
                sts_url=self.sts_url,
                app=self.app,
                env_id=env_id,
            )
            self._set_binding(
                server, uuid, skill_uuid_or_name, served_uuid, update_policy
            )
            self.servers[server.name] = server

            logger.info(
                f"Added and started new vmcp_server: {runtime_server_name} on port {server.port} with {len(tools)} tool UUIDs and {len(snippets or [])} snippet UUIDs"
            )
            return server

    @staticmethod
    def _set_binding(
        server: VirtualMcpServer,
        uuid: str,
        skill_uuid_or_name: Optional[str],
        served_uuid: Optional[str],
        update_policy: Optional[str],
    ) -> None:
        """Record the binding and served state on a runtime server.

        Kept on the runtime so that finding the servers a skill change affects
        is a scan of the runtime servers (§11.4). The digest is computed through
        ``gather_surface``, the single gathering path (§11.3).
        """
        server.vmcp_uuid = uuid
        server.skill_uuid_or_name = skill_uuid_or_name
        server.served_uuid = served_uuid
        server.update_policy = update_policy or "auto"
        server.served_digest = server.compute_surface_digest()

    def resolve_skill_members(
        self, skill_uuid: Optional[str]
    ) -> Tuple[List[str], List[str]]:
        """Tool and snippet UUIDs of a resolved skill version.

        ``skill_uuid`` is a version UUID returned by :func:`resolve_binding`, or
        ``None``. A skill that cannot be read serves nothing.
        """
        if not skill_uuid:
            return [], []
        try:
            skill_dict = self.skills_handler.read_dict(skill_uuid)
        except Exception as e:
            logger.error(f"Error resolving skill {skill_uuid}: {e}")
            return [], []
        return (
            list(skill_dict.get("tool_uuids") or []),
            list(skill_dict.get("snippet_uuids") or []),
        )

    def remove_server(self, name: str, uuid: str):
        """Remove a virtual MCP server.

        Args:
            name: The human-readable name of the virtual MCP server.
            uuid: The UUID of the VMCP object.
        """
        runtime_server_name = make_name_with_uuid(name, uuid)

        with self._lock:
            if runtime_server_name in self.servers:
                logger.info(f"Removing vmcp_server: {runtime_server_name}")
                server = self.servers[runtime_server_name]
                # Stop the server before removing it
                try:
                    server.stop()
                    logger.info(f"Stopped vmcp_server: {runtime_server_name}")
                except Exception as e:
                    logger.warning(
                        f"Failed to stop vmcp_server {runtime_server_name}: {str(e)}"
                    )

                del self.servers[runtime_server_name]
            else:
                logger.debug(f"vmcp_server {runtime_server_name} not found")

    # ------------------------------------------------------------------
    # Skill follow (docs/update-channel.md §11.4, §11.5, §11.7)
    # ------------------------------------------------------------------

    def all_servers(self) -> List[VirtualMcpServer]:
        """Every runtime server."""
        with self._lock:
            return list(self.servers.values())

    def get_server_by_uuid(self, uuid: str) -> Optional[VirtualMcpServer]:
        """The runtime server of the vMCP record ``uuid``, or ``None``."""
        with self._lock:
            for server in self.servers.values():
                if getattr(server, "vmcp_uuid", None) == uuid:
                    return server
        return None

    def find_servers(
        self, names: Set[str], served_uuids: Set[str]
    ) -> List[VirtualMcpServer]:
        """Runtime servers that follow one of ``names`` or serve one of
        ``served_uuids`` (§11.4): a scan, not an index to keep consistent."""
        found = []
        with self._lock:
            for server in self.servers.values():
                ref = getattr(server, "skill_uuid_or_name", None)
                served = getattr(server, "served_uuid", None)
                follows = ref in names and is_following({"skill_uuid_or_name": ref})
                if follows or (served is not None and served in served_uuids):
                    found.append(server)
        return found

    def apply_surface(
        self,
        server: VirtualMcpServer,
        served_uuid: Optional[str],
        tool_uuids: List[str],
        snippet_uuids: List[str],
        digest: str,
    ) -> VirtualMcpServer:
        """Swap ``server`` to a new surface in place (§11.7.1).

        Falls back to restarting the server **on the same port** if FastMCP's
        internals have moved, which the pin test makes visible. Restarting is
        not the primary mechanism: rebinding right after ``stop()`` can fail on
        a socket in TIME_WAIT.

        Returns:
            The server now serving: ``server`` itself, or its replacement after
            a fallback restart.
        """
        try:
            server.replace_surface(tool_uuids, snippet_uuids)
        except FastMCPInternalsError as exc:
            logger.error(
                f"In-place swap unavailable for vmcp_server '{server.name}' ({exc}); "
                "restarting it on the same port"
            )
            server = self._restart_on_same_port(server, tool_uuids, snippet_uuids)
        server.served_uuid = served_uuid
        server.served_digest = digest
        return server

    def _restart_on_same_port(
        self, server: VirtualMcpServer, tool_uuids: List[str], snippet_uuids: List[str]
    ) -> VirtualMcpServer:
        with self._lock:
            port = server.port
            server.stop()
            replacement = VirtualMcpServer(
                name=server.name,
                description=server.description,
                port=port,
                tools=list(tool_uuids),
                snippets=list(snippet_uuids),
                sts_url=self.sts_url,
                app=self.app,
                env_id=server.env_id,
            )
            replacement.vmcp_uuid = getattr(server, "vmcp_uuid", None)
            replacement.skill_uuid_or_name = getattr(server, "skill_uuid_or_name", None)
            replacement.update_policy = getattr(server, "update_policy", "auto")
            self.servers[replacement.name] = replacement
            return replacement

    def list_servers(self):
        """List all virtual MCP server names.

        Returns:
            List[str]: A list of virtual MCP server names.
        """
        logger.debug("Listing vmcp_servers")
        with self._lock:
            return list(self.servers.keys())

    def get_server(self, name: str, uuid: str) -> Optional[VirtualMcpServer]:
        """Get a virtual MCP server by name and UUID.

        Args:
            name: The human-readable name of the virtual MCP server.
            uuid: The UUID of the VMCP object.

        Returns:
            VirtualMcpServer: The virtual MCP server instance, or None if not found.
        """
        runtime_server_name = make_name_with_uuid(name, uuid)
        logger.debug(f"Getting vmcp_server with composite name: {runtime_server_name}")

        with self._lock:
            return self.servers.get(runtime_server_name)

    def get_server_details(self, name: str, uuid: str) -> Dict[str, Any]:
        """Get detailed information about a virtual MCP server.

        Args:
            name: The human-readable name of the virtual MCP server.
            uuid: The UUID of the VMCP object.

        Returns:
            Dict[str, Any]: A dictionary containing server details.

        Raises:
            ValueError: If the virtual MCP server is not found.
        """
        runtime_server_name = make_name_with_uuid(name, uuid)
        logger.debug(f"Getting details of vmcp_server: {runtime_server_name}")
        with self._lock:
            server = self.get_server(name, uuid)
            if server:
                return {
                    "name": server.name,
                    "description": server.description,
                    "port": server.port,
                    "tools": server.tool_uuids,
                    "snippets": server.snippet_uuids,
                }
            else:
                raise ValueError(f"vmcp_server '{name}' not found")

    def load_servers(self):
        """Load virtual MCP servers from VmcpSchema JSON files.

        Reads all JSON files from the vmcp directory and starts runtime servers for each.
        This ensures that servers persist across restarts.
        """
        try:
            # Get all VMCP server resources
            vmcp_resources = self.vmcp_handler.list_all_dicts()

            for vmcp_data in vmcp_resources:
                # A copy: list_all_dicts hands out the live dict-cache entries,
                # and loading may migrate the record and update its state.
                vmcp_data = dict(vmcp_data)
                name = vmcp_data.get("name", "unknown")
                uuid = vmcp_data.get("uuid", "")
                try:
                    # Extract the necessary fields to start the server
                    description = vmcp_data.get("description", "")
                    port = vmcp_data.get("port")

                    # §11.7.2: migrate a legacy record, then resolve through the
                    # same lookup every other reference uses. A record holding a
                    # name in skill_uuid used to come back with no tools,
                    # because read_dict accepts a UUID only; it now follows
                    # that name (D12).
                    migrated = migrate_legacy_record(vmcp_data)
                    # The restart rule (§11.5): under notify, rebuild the
                    # version already served, so a restart never applies a
                    # pending change silently (R7).
                    served_uuid = restart_served_uuid(vmcp_data, self.skills_handler)
                    tool_uuids, snippet_uuids = self.resolve_skill_members(served_uuid)
                    if skill_reference(vmcp_data):
                        logger.info(
                            f"Resolved skill '{skill_reference(vmcp_data)}' to "
                            f"{served_uuid} with {len(tool_uuids)} tool UUIDs and "
                            f"{len(snippet_uuids)} snippet UUIDs during server load"
                        )

                    # Start the runtime server with UUIDs (not names)
                    # Use composite name for uniqueness
                    if name and uuid:
                        runtime_server_name = make_name_with_uuid(name, uuid)
                        server = VirtualMcpServer(
                            name=runtime_server_name,
                            description=description,
                            port=port,
                            tools=tool_uuids,  # Pass UUIDs, not names
                            snippets=snippet_uuids,  # Pass UUIDs, not names
                            sts_url=self.sts_url,
                            app=self.app,
                            env_id="",
                        )
                        self._set_binding(
                            server,
                            uuid,
                            skill_reference(vmcp_data),
                            served_uuid,
                            vmcp_data.get("update_policy"),
                        )
                        self.servers[server.name] = server
                        logger.info(
                            f"Loaded and started vmcp_server: {server.name} on port {server.port} with {len(tool_uuids)} tool UUIDs and {len(snippet_uuids)} snippet UUIDs"
                        )
                        self._persist_served_state(
                            vmcp_data, server, served_uuid, migrated
                        )
                except Exception as e:
                    logger.error(f"Failed to load vmcp_server '{name}': {str(e)}")

            logger.info(
                f"Loaded {len(self.servers)} vmcp servers from {self.vmcp_directory}"
            )
        except Exception as e:
            logger.error(f"Failed to load vmcp_servers from directory. Error: {str(e)}")

    def target_digest(
        self,
        server: VirtualMcpServer,
        served_uuid: Optional[str],
        target: Optional[str],
    ) -> Optional[str]:
        """The surface digest ``target`` would serve; the served digest when
        the target is what is served (no second gather)."""
        if target == served_uuid:
            return server.served_digest
        return server.compute_surface_digest(*self.resolve_skill_members(target))

    def _persist_served_state(
        self,
        data: Dict[str, Any],
        server: VirtualMcpServer,
        served_uuid: Optional[str],
        migrated: bool,
    ) -> None:
        """Write the served state of a loaded server back to its record.

        Records what is now served and, under ``notify``, any difference from
        the target as pending. Written only when something changed, so an
        unchanged store is not rewritten on every boot.
        """
        now = datetime.now(timezone.utc).isoformat()
        target = resolve_binding(data, self.skills_handler)
        changed = record_restart_state(
            data,
            served_uuid,
            server.served_digest,
            target,
            self.target_digest(server, served_uuid, target),
            now,
        )
        if not (changed or migrated):
            return
        try:
            self.vmcp_handler.write_dict(data["uuid"], data)
        except Exception as e:
            logger.warning(
                f"Could not persist the served state of vmcp_server "
                f"'{data.get('name')}': {e}"
            )

    def cleanup_all_servers(self):
        """Stop and cleanup all running virtual MCP servers.

        This method should be called during application shutdown to ensure
        all VMCP servers are properly stopped.
        """
        logger.info("Cleaning up all VMCP servers...")
        with self._lock:
            server_names = list(self.servers.keys())
            for name in server_names:
                try:
                    logger.info(f"Stopping VMCP server: {name}")
                    server = self.servers[name]
                    server.stop()
                except Exception as e:
                    logger.warning(f"Error stopping VMCP server {name}: {e}")

            self.servers.clear()
            logger.info("All VMCP servers cleaned up")
