import json
import logging
import os
import threading
from datetime import datetime, timezone

from typing import Any, Dict, List, Optional, Tuple

from skillberry_store.modules.skill_binding import (
    migrate_legacy_record,
    record_served_state,
    resolve_binding,
    skill_reference,
)
from skillberry_store.modules.vmcp_server import VirtualMcpServer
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
                    served_uuid = resolve_binding(vmcp_data, self.skills_handler)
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
                            vmcp_data, served_uuid, server.served_digest, migrated
                        )
                except Exception as e:
                    logger.error(f"Failed to load vmcp_server '{name}': {str(e)}")

            logger.info(
                f"Loaded {len(self.servers)} vmcp servers from {self.vmcp_directory}"
            )
        except Exception as e:
            logger.error(f"Failed to load vmcp_servers from directory. Error: {str(e)}")

    def _persist_served_state(
        self,
        data: Dict[str, Any],
        served_uuid: Optional[str],
        served_digest: Optional[str],
        migrated: bool,
    ) -> None:
        """Write the served state of a loaded server back to its record.

        Written only when something changed, so an unchanged store is not
        rewritten on every boot.
        """
        now = datetime.now(timezone.utc).isoformat()
        changed = record_served_state(data, served_uuid, served_digest, now)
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
