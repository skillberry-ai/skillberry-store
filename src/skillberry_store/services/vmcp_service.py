"""Business logic for virtual MCP server CRUD operations."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from prometheus_client import Counter

from skillberry_store.modules.object_handler import ObjectHandler
from skillberry_store.modules.skill_binding import (
    carry_over_state,
    merge_skill_reference,
    migrate_legacy_record,
    pinned_skill_uuid,
    record_restart_state,
    record_served_state,
    resolve_binding,
    restart_served_uuid,
    skill_reference,
    update_policy,
)
from skillberry_store.schemas.skill_binding import DEFAULT_UPDATE_POLICY
from skillberry_store.utils.utils import generate_or_validate_uuid

if TYPE_CHECKING:
    from skillberry_store.modules.lifecycle import LifecycleState
    from skillberry_store.modules.vmcp_server_manager import VirtualMcpServerManager

logger = logging.getLogger(__name__)

# observability - metrics
prom_prefix = "sts_service_vmcp_"
create_vmcp_counter = Counter(
    f"{prom_prefix}create_vmcp_counter", "Count number of vmcp create operations"
)
list_vmcp_counter = Counter(
    f"{prom_prefix}list_vmcp_counter", "Count number of vmcp list operations"
)
get_vmcp_counter = Counter(
    f"{prom_prefix}get_vmcp_counter", "Count number of vmcp get operations"
)
delete_vmcp_counter = Counter(
    f"{prom_prefix}delete_vmcp_counter", "Count number of vmcp delete operations"
)
update_vmcp_counter = Counter(
    f"{prom_prefix}update_vmcp_counter", "Count number of vmcp update operations"
)
start_vmcp_counter = Counter(
    f"{prom_prefix}start_vmcp_counter", "Count number of vmcp start operations"
)
search_vmcp_counter = Counter(
    f"{prom_prefix}search_vmcp_counter", "Count number of vmcp search operations"
)
reconcile_vmcp_counter = Counter(
    f"{prom_prefix}reconcile_counter",
    "vMCP skill-follow reconciles, by result (docs/update-channel.md §11.5)",
    ["result"],
)


def _policy_value(value: Any) -> Optional[str]:
    """The plain string of an ``UpdatePolicy`` (or ``None``)."""
    return getattr(value, "value", value) or None


def _skills_handler():
    from skillberry_store.services.registry import get_service

    return get_service("skill").handler


class VmcpService:
    """Service layer for virtual MCP server CRUD operations.

    Provides business logic for managing virtual MCP servers, which expose
    skills as MCP-compatible servers on specified ports. Skill-related lookups
    (e.g. resolving the underlying skill's tools and snippets in
    :meth:`_resolve_skill_uuids`) are routed through
    :func:`skillberry_store.services.registry.get_service`.

    Attributes:
        handler: ObjectHandler for VMCP server persistence operations.
        server_manager: VirtualMcpServerManager for runtime server management.
        descriptions: accessed via ``handler.descriptions`` (not stored as a separate attribute).
    """

    def __init__(
        self,
        handler: ObjectHandler,
        server_manager: VirtualMcpServerManager,
    ):
        """Initialize the VmcpService.

        Args:
            handler: ObjectHandler instance for VMCP server operations.
            server_manager: VirtualMcpServerManager for managing runtime servers.
        """
        self.handler = handler
        self.server_manager = server_manager


    def _resolve_uuid(self, uuid_or_name: str) -> str:
        """Resolve a VMCP server identifier to its UUID.
        
        Args:
            uuid_or_name: VMCP server UUID or name to resolve.
            
        Returns:
            str: The resolved UUID.
            
        Raises:
            KeyError: If VMCP server not found.
        """
        try:
            return self.handler.resolve_to_uuid_or_error(uuid_or_name)
        except Exception as e:
            if hasattr(e, "status_code") and e.status_code == 404:
                raise KeyError(f"VMCP server '{uuid_or_name}' not found")
            raise

    def _resolve_skill_uuids(self, skill_uuid_or_name: Optional[str]):
        """Resolve a skill reference to the tool and snippet UUIDs it serves now.

        The reference goes through :func:`resolve_binding`, the lookup every
        venue shares (§11.2.1), so a name resolves to its current HEAD.

        Args:
            skill_uuid_or_name: Optional skill name or UUID.

        Returns:
            Tuple[List[str], List[str]]: Tool UUIDs and snippet UUIDs, or
                ``([], [])`` when the reference is empty or resolves to nothing.
        """
        served_uuid = None
        if skill_uuid_or_name:
            served_uuid = resolve_binding(
                {"skill_uuid_or_name": skill_uuid_or_name}, _skills_handler()
            )
        return self._skill_members(served_uuid)

    def _skill_members(self, served_uuid: Optional[str]):
        """Tool and snippet UUIDs of a resolved skill version.

        Routes the lookup through the sibling :class:`SkillsService` singleton
        (obtained from :func:`skillberry_store.services.registry.get_service`).
        Errors are logged and swallowed: a skill that cannot be read serves
        nothing.
        """
        from skillberry_store.services.registry import get_service

        tool_uuids: List[str] = []
        snippet_uuids: List[str] = []
        if not served_uuid:
            return tool_uuids, snippet_uuids
        try:
            skill = get_service("skill").get(served_uuid)
            tool_uuids = skill.get("tool_uuids", [])
            snippet_uuids = skill.get("snippet_uuids", [])
        except Exception as e:
            logger.warning(f"Error loading skill {served_uuid}: {e}")
        return tool_uuids, snippet_uuids

    def _resolve_served_uuid(
        self, record: Dict[str, Any], must_exist: bool
    ) -> Optional[str]:
        """The skill version ``record`` should serve now (§11.2).

        Args:
            record: A record carrying ``skill_uuid_or_name``.
            must_exist: When the caller sets the reference (create, or an update
                that changes it), a reference that resolves to nothing is an
                error. Otherwise it is R4: the server serves nothing and reports
                ``skill_not_found``.

        Raises:
            KeyError: ``must_exist`` and the reference resolves to nothing (404).
        """
        ref = skill_reference(record)
        if not ref:
            return None
        served_uuid = resolve_binding(record, _skills_handler())
        if served_uuid is None and must_exist:
            raise KeyError(f"Skill '{ref}' not found")
        return served_uuid

    def _restart_served_uuid(self, record: Dict[str, Any]) -> Optional[str]:
        """The version a restarted server builds from (§11.5 restart rule)."""
        if not skill_reference(record):
            return None
        return restart_served_uuid(record, _skills_handler())

    def _record_restart(
        self, record: Dict[str, Any], served_uuid: Optional[str], server: Any, now: str
    ) -> bool:
        """Record what a (re)started ``server`` serves and what is pending.

        The target's digest is gathered only when the target differs from what
        was built, which happens only under ``notify``.
        """
        target = (
            resolve_binding(record, _skills_handler())
            if skill_reference(record)
            else None
        )
        if target == served_uuid:
            target_digest = server.served_digest
        else:
            target_digest = server.compute_surface_digest(*self._skill_members(target))
        return record_restart_state(
            record, served_uuid, server.served_digest, target, target_digest, now
        )

    @staticmethod
    def _register_dependent(record: Dict[str, Any]) -> None:
        """Register a dependent on the pinned skill only (R8).

        A follower registers none, so deleting a version of its line (for
        example the HEAD, as a rollback) is not blocked; R4 handles it.
        """
        pinned = pinned_skill_uuid(record)
        if pinned:
            from skillberry_store.services.registry import get_service

            get_service("skill").add_dependent("vmcp", record["uuid"], [pinned])

    def create(self, data: Dict[str, Any], env_id: str = "") -> Dict[str, Any]:
        """Create a new virtual MCP server and start it.

        Creates a VMCP server entry, starts the runtime server process, and updates
        caches and indexes.

        Args:
            data: VMCP server metadata dictionary (name, skill_uuid, port, etc.).
            env_id: Optional environment ID for server isolation.

        Returns:
            Dict[str, Any]: The created VMCP server data with UUID, timestamps, and assigned port.

        Raises:
            ObjectAlreadyExistsError: If VMCP server with the same UUID already
                exists.
            PortConflictError: If the runtime manager rejects the port as
                unavailable / already in use.
            ValueError: For other server-creation failures.
        """
        from skillberry_store.services.exceptions import (
            ObjectAlreadyExistsError,
            PortConflictError,
        )

        create_vmcp_counter.inc()
        try:
            data["uuid"] = generate_or_validate_uuid(data.get("uuid"))
            if self.handler.object_exists(data["uuid"]):
                raise ObjectAlreadyExistsError(
                    f"VMCP server with UUID '{data['uuid']}' already exists"
                )
            # The skill reference (§11.1): a name follows, a UUID pins. On
            # create, skill_uuid is always the deprecated alias.
            data["skill_uuid_or_name"] = merge_skill_reference(data)
            data["update_policy"] = (
                _policy_value(data.get("update_policy")) or DEFAULT_UPDATE_POLICY
            )
            served_uuid = self._resolve_served_uuid(data, must_exist=True)
            now = datetime.now(timezone.utc).isoformat()
            data.setdefault("created_at", now)
            data["modified_at"] = now
            if data.get("name"):
                data["parent"] = self.handler.get_cache_parent_for_head(
                    data["uuid"], data["name"]
                )
            tool_uuids, snippet_uuids = self._skill_members(served_uuid)
            try:
                server = self.server_manager.add_server(
                    name=data.get("name") or "",
                    uuid=data["uuid"],
                    description=data.get("description") or "",
                    port=data.get("port"),
                    tools=tool_uuids,
                    snippets=snippet_uuids,
                    env_id=env_id,
                    skill_uuid_or_name=data["skill_uuid_or_name"],
                    served_uuid=served_uuid,
                    update_policy=data["update_policy"],
                )
            except ValueError as e:
                msg = str(e).lower()
                if "port" in msg and (
                    "not available" in msg
                    or "in use" in msg
                    or "already in use" in msg
                ):
                    raise PortConflictError(str(e))
                raise
            data["port"] = server.port
            record_served_state(data, served_uuid, server.served_digest, now)
            self.handler.write_dict(data["uuid"], data)
            self._register_dependent(data)
            if data.get("name"):
                self.handler.update_cache(data["uuid"], new_name=data["name"])
            if self.handler.descriptions and data.get("description"):
                self.handler.descriptions.write_description(data["uuid"], data["description"])
            logger.info(
                f"VMCP server '{data.get('name')}' created on port {server.port}"
            )
            return data
        except (KeyError, ValueError):
            raise
        except Exception as e:
            logger.error(f"Error creating vmcp server '{data.get('name')}': {e}")
            raise

    def _safe_read(self, uuid: str, label: str) -> Dict[str, Any]:
        """Safely read a VMCP server dictionary with error handling.
        
        Args:
            uuid: VMCP server UUID to read.
            label: Human-readable label for error messages.
            
        Returns:
            Dict[str, Any]: VMCP server metadata dictionary.
            
        Raises:
            KeyError: If VMCP server not found.
        """
        try:
            return self.handler.read_dict(uuid)
        except Exception as e:
            if hasattr(e, "status_code") and e.status_code == 404:
                raise KeyError(f"VMCP server '{label}' not found")
            raise

    def get(self, uuid_or_name: str) -> Dict[str, Any]:
        """Get VMCP server metadata by UUID or name with runtime status.

        Args:
            uuid_or_name: VMCP server UUID or name.

        Returns:
            Dict[str, Any]: VMCP server metadata with 'running' and 'runtime' fields.

        Raises:
            KeyError: If VMCP server not found.
        """
        get_vmcp_counter.inc()
        try:
            uuid = self._resolve_uuid(uuid_or_name)
            with self.handler.read_lock(uuid):
                d = self._safe_read(uuid, uuid_or_name)
                try:
                    runtime_details = self.server_manager.get_server_details(
                        d.get("name", ""), d.get("uuid", "")
                    )
                    d["runtime"] = runtime_details
                    d["running"] = True
                except Exception:
                    d["running"] = False
                    d["runtime"] = None
                return d
        except KeyError:
            raise
        except Exception as e:
            logger.error(f"Error retrieving vmcp server '{uuid_or_name}': {e}")
            raise

    def _enrich_with_runtime(self, item: Dict[str, Any]) -> Dict[str, Any]:
        """Return a fresh copy of ``item`` with ``running`` / ``runtime`` merged in.

        Never mutates the cache dict. Runtime lookup failures are swallowed —
        the server appears as not-running.
        """
        runtime = None
        try:
            runtime = self.server_manager.get_server(
                item.get("name", ""), item.get("uuid", "")
            )
        except Exception:
            pass
        enriched = dict(item)
        enriched["running"] = runtime is not None
        enriched["runtime"] = (
            {
                "name": runtime.name,
                "description": runtime.description,
                "port": runtime.port,
                "tools": runtime.tool_uuids,
            }
            if runtime
            else None
        )
        return enriched

    def facets(self) -> Dict[str, List[str]]:
        """Return the unique tags / namespaces / states over all VMCP servers."""
        from skillberry_store.services.facets import compute_facets

        return compute_facets(self.handler.list_all_dicts())

    def list_all(
        self,
        skill_uuid: Optional[str] = None,
        fields: Optional[str] = None,
        search: Optional[str] = None,
        tags: Optional[List[str]] = None,
        state: Optional[str] = None,
        sort: Optional[str] = None,
        limit: Optional[int] = None,
        offset: Optional[int] = None,
    ) -> Any:
        """List VMCP servers with optional filter / sort / paginate / project.

        Runtime enrichment (``running`` / ``runtime``) is applied only to the
        current page, so paginating a big store never fans out server-manager
        lookups over discarded pages.

        Response shape: bare array when neither ``limit`` nor ``offset`` is
        set (breaking change vs. the pre-Phase-2 wrapped-dict shape); an
        ``{items, total, offset, limit}`` envelope otherwise.

        Args:
            skill_uuid: Legacy exact-match filter, kept for back-compat.
            fields: Projection spec (``None`` / ``"list"`` / ``"full"`` /
                comma-separated allowlist).
            search: Case-insensitive substring over ``name`` + ``description``.
            tags: AND-semantics tag filter (namespace tags included as
                ``namespace:xyz``).
            state: Exact-match lifecycle state.
            sort: ``field:direction`` (default ``modified_at:desc``).
            limit: Page size. ``None`` → no slicing.
            offset: Page offset. ``None`` → 0.
        """
        from skillberry_store.services.field_selection import (
            parse_fields_spec,
            select_items_fields,
            should_run_mechanism,
        )
        from skillberry_store.services.list_query import (
            apply_filters,
            apply_pagination,
            apply_sort,
            is_paginated,
        )

        list_vmcp_counter.inc()
        try:
            items = self.handler.list_all_dicts()
            if skill_uuid:
                items = [i for i in items if i.get("skill_uuid") == skill_uuid]
            items = apply_filters(items, search=search, tags=tags, state=state)
            items = apply_sort(items, sort)
            page, total = apply_pagination(items, limit, offset)

            allow = parse_fields_spec(fields, "vmcp")
            enhance = should_run_mechanism(allow, "_enhance")
            enriched: List[Dict[str, Any]] = []
            for item in page:
                try:
                    enriched.append(
                        self._enrich_with_runtime(item) if enhance else dict(item)
                    )
                except Exception as e:
                    logger.warning(
                        f"Error loading vmcp server '{item.get('name')}': {e}"
                    )

            projected = select_items_fields(enriched, allow)

            if not is_paginated(limit, offset):
                return projected
            return {
                "items": projected,
                "total": total,
                "offset": offset or 0,
                "limit": limit,
            }
        except Exception as e:
            logger.error(f"Error listing vmcp servers: {e}")
            raise

    def search(
        self,
        search_term: str,
        max_number_of_results: int = 5,
        similarity_threshold: float = 1.0,
        manifest_filter: str = ".",
        lifecycle_state: Optional["LifecycleState"] = None,
        fields: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Search VMCP servers by semantic similarity to a search term.

        Args:
            search_term: Free-text query to match against VMCP descriptions.
            max_number_of_results: Upper bound on candidates returned by the
                vector index before threshold filtering.
            similarity_threshold: Maximum allowed similarity score (lower is
                more similar).
            manifest_filter: Manifest property filter expression.
            lifecycle_state: Lifecycle state filter. Defaults to
                ``LifecycleState.ANY`` when ``None`` is passed.
            fields: Optional projection spec. ``None`` (default) returns the
                legacy ``{"filename", "similarity_score"}`` shape. Any other
                value returns projected VMCP dicts with ``similarity_score``
                merged in — matches the pattern used by the other services.

        Raises:
            RuntimeError: If the service was constructed without a
                ``Description`` instance (search index unavailable).
        """
        from skillberry_store.modules.lifecycle import LifecycleState
        from skillberry_store.fast_api.search_filters import apply_search_filters
        from skillberry_store.services.field_selection import (
            parse_fields_spec,
            select_item_fields,
        )

        search_vmcp_counter.inc()
        try:
            if lifecycle_state is None:
                lifecycle_state = LifecycleState.ANY
            if not self.handler.descriptions:
                raise RuntimeError("VMCP server search is not available")

            matched_entities = self.handler.descriptions.search_description(
                search_term=search_term, k=max_number_of_results
            )
            filtered = [
                m
                for m in matched_entities
                if float(m.get("similarity_score", 0)) <= similarity_threshold
            ]
            candidates: List[Dict[str, Any]] = []
            for m in filtered:
                vmcp_uuid = m.get("filename") or m.get("name")
                if not vmcp_uuid:
                    continue
                try:
                    fetched = self.handler.read_dict(vmcp_uuid)
                    candidate = dict(fetched)
                    candidate["similarity_score"] = m.get("similarity_score", 0.0)
                    candidates.append(candidate)
                except Exception as exc:
                    logger.warning(f"Could not load vmcp '{vmcp_uuid}': {exc}")
            result_items = apply_search_filters(
                candidates,
                manifest_filter=manifest_filter,
                lifecycle_state=lifecycle_state,
            )
            result_items.sort(key=lambda x: x.get("modified_at", ""), reverse=True)
            if fields is None:
                return [
                    {
                        "filename": s.get("name", ""),
                        "similarity_score": s.get("similarity_score", 0.0),
                    }
                    for s in result_items
                    if s.get("name")
                ]
            allow = parse_fields_spec(fields, "vmcp")
            return [
                {
                    **select_item_fields(s, allow),
                    "similarity_score": s.get("similarity_score", 0.0),
                }
                for s in result_items
                if s.get("name")
            ]
        except RuntimeError:
            raise
        except Exception as e:
            logger.error(f"Error searching vmcp servers: {e}")
            raise

    def update(
        self, uuid_or_name: str, data: Dict[str, Any], env_id: str = ""
    ) -> Dict[str, Any]:
        """Update an existing VMCP server's metadata and restart it.

        Stops the old runtime server, updates metadata, starts a new runtime server
        with updated configuration, and updates caches and indexes.

        Args:
            uuid_or_name: VMCP server UUID or name to update.
            data: Dictionary of fields to update.
            env_id: Optional environment ID for server isolation.

        Returns:
            Dict[str, Any]: The updated VMCP server metadata with new port.

        Raises:
            KeyError: If VMCP server not found.
        """
        update_vmcp_counter.inc()
        try:
            uuid = self._resolve_uuid(uuid_or_name)
            with self.handler.write_lock(uuid):
                # A copy: read_dict hands out the live dict-cache entry.
                existing = dict(self.handler.read_dict(uuid))
                migrate_legacy_record(existing)
                old_name = existing.get("name")
                old_parent = existing.get("parent")
                server_uuid = existing.get("uuid")
                # §11.1: a skill_uuid equal to the served version is "unchanged",
                # so a read-modify-write by an old client keeps a follower
                # following. An omitted reference or policy keeps the stored one.
                data["skill_uuid_or_name"] = merge_skill_reference(data, existing)
                data["update_policy"] = (
                    _policy_value(data.get("update_policy"))
                    or existing.get("update_policy")
                    or DEFAULT_UPDATE_POLICY
                )
                reference_changed = skill_reference(data) != skill_reference(existing)
                carry_over_state(existing, data)
                if reference_changed:
                    # A new reference is an explicit choice by the caller: it is
                    # applied at once, whatever the policy (§11.5).
                    served_uuid = self._resolve_served_uuid(data, must_exist=True)
                else:
                    # Otherwise an update is a restart: under notify it keeps
                    # serving the current version, and a pending change stays
                    # pending.
                    served_uuid = self._restart_served_uuid(data)
                now = datetime.now(timezone.utc).isoformat()
                data["modified_at"] = now
                if not data.get("uuid"):
                    data["uuid"] = server_uuid
                # An update that omits the name keeps it, like the skill
                # reference (§11.1). Today's GUI sends no name on update; storing
                # None put the runtime under a key that remove_server could not
                # find again, so every such edit leaked a server and its port.
                if not data.get("name"):
                    data["name"] = old_name
                new_name = data.get("name")
                if new_name:
                    data["parent"] = self.handler.get_cache_parent_for_head(
                        data["uuid"] or "", new_name
                    )
                try:
                    self.server_manager.remove_server(old_name or "", server_uuid or "")
                except Exception as e:
                    logger.warning(f"Could not stop old runtime server: {e}")
                tool_uuids, snippet_uuids = self._skill_members(served_uuid)
                server = self.server_manager.add_server(
                    name=new_name or "",
                    uuid=data["uuid"] or "",
                    description=data.get("description") or "",
                    port=data.get("port"),
                    tools=tool_uuids,
                    snippets=snippet_uuids,
                    env_id=env_id,
                    skill_uuid_or_name=data["skill_uuid_or_name"],
                    served_uuid=served_uuid,
                    update_policy=data["update_policy"],
                )
                data["port"] = server.port
                self._record_restart(data, served_uuid, server, now)
                from skillberry_store.services.registry import get_service
                get_service("skill").remove_dependent("vmcp", uuid)
                self.handler.write_dict(data["uuid"] or "", data)
                self._register_dependent({**data, "uuid": data["uuid"] or uuid})
                if new_name and old_name:
                    self.handler.update_cache(
                        data["uuid"] or "",
                        new_name=new_name,
                        old_name=old_name,
                        old_parent=old_parent,
                    )
                uuid_value = data.get("uuid")
                if self.handler.descriptions and data.get("description") and uuid_value:
                    self.handler.descriptions.write_description(uuid_value, data["description"])
                logger.info(f"VMCP server '{new_name}' updated on port {server.port}")
                return data
        except KeyError:
            raise
        except Exception as e:
            logger.error(f"Error updating vmcp server '{uuid_or_name}': {e}")
            raise

    def start(
        self,
        uuid_or_name: str,
        env_id: str = "",
    ) -> Tuple[Any, bool]:
        """Start (or report already-running) a VMCP server runtime.

        Resolves the VMCP server, checks whether its runtime is already up; if
        so, returns the existing runtime with ``already_running=True``. Otherwise
        resolves the associated skill's tools and snippets and adds the server
        via the runtime manager.

        Args:
            uuid_or_name: VMCP server UUID or name to start.
            env_id: Optional environment ID for runtime isolation.

        Returns:
            Tuple[Any, bool]: Pair of the runtime server object (whose ``.port``
                and ``.name`` callers may read) and a boolean that is ``True``
                when the server was already running and ``False`` when it was
                started by this call.

        Raises:
            KeyError: If the VMCP server is not found.
        """
        start_vmcp_counter.inc()
        try:
            vmcp_uuid = self._resolve_uuid(uuid_or_name)
            with self.handler.write_lock(vmcp_uuid):
                # A copy: read_dict hands out the live dict-cache entry.
                vmcp_data = dict(self.handler.read_dict(vmcp_uuid))
                server_name = vmcp_data.get("name", "")
                server_uuid = vmcp_data.get("uuid", "")
                try:
                    existing = self.server_manager.get_server(server_name, server_uuid)
                    if existing:
                        return existing, True
                except Exception:
                    pass
                migrated = migrate_legacy_record(vmcp_data)
                # The restart rule (§11.5): under notify, keep serving the
                # current version; a reference that no longer resolves serves
                # nothing and reports skill_not_found (R4).
                served_uuid = self._restart_served_uuid(vmcp_data)
                tool_uuids, snippet_uuids = self._skill_members(served_uuid)
                server = self.server_manager.add_server(
                    name=server_name,
                    uuid=server_uuid,
                    description=vmcp_data.get("description", ""),
                    port=vmcp_data.get("port"),
                    tools=tool_uuids,
                    snippets=snippet_uuids,
                    env_id=env_id,
                    skill_uuid_or_name=skill_reference(vmcp_data),
                    served_uuid=served_uuid,
                    update_policy=vmcp_data.get("update_policy"),
                )
                now = datetime.now(timezone.utc).isoformat()
                if self._record_restart(vmcp_data, served_uuid, server, now) or migrated:
                    self.handler.write_dict(vmcp_uuid, vmcp_data)
                logger.info(f"VMCP server '{server_name}' started on port {server.port}")
                return server, False
        except (KeyError, ValueError):
            raise
        except Exception as e:
            logger.error(f"Error starting vmcp server '{uuid_or_name}': {e}")
            raise

    # ------------------------------------------------------------------
    # Skill follow (docs/update-channel.md §11.4, §11.5, §11.7)
    # ------------------------------------------------------------------

    def follow_targets(self, names, served_uuids) -> List[str]:
        """UUIDs of the servers that follow one of ``names`` or serve one of
        ``served_uuids`` (the :class:`FollowVenue` hook)."""
        return [
            s.vmcp_uuid
            for s in self.server_manager.find_servers(names, served_uuids)
            if getattr(s, "vmcp_uuid", None)
        ]

    def all_server_uuids(self) -> List[str]:
        """UUIDs of every runtime server, for the periodic sweep."""
        return [
            s.vmcp_uuid
            for s in self.server_manager.all_servers()
            if getattr(s, "vmcp_uuid", None)
        ]

    def reconcile(self, uuid: str) -> str:
        """Bring one running server up to date with its skill reference (§11.5).

        The vMCP twin of ``VnfsService.reconcile``: compares the surface digest
        (the tools and prompts the server would serve) with ``served_digest``,
        and swaps the tools and prompts in place on a difference, or records it
        as pending under ``notify``. A version that changes only the skill's
        instructions leaves the surface unchanged, which is correct: nothing
        vMCP serves changed (§11.7.3).

        Returns:
            One of ``applied``, ``pending``, ``noop``, ``not_found``, ``error``.
        """
        return self._reconcile(uuid, force=False)[0]

    def apply_update(self, uuid_or_name: str) -> Dict[str, Any]:
        """Apply what the server's skill reference resolves to now (§11.8).

        Returns:
            ``{applied, served_uuid, served_digest, follow_status}``.

        Raises:
            KeyError: If the vMCP server is not found.
        """
        uuid = self._resolve_uuid(uuid_or_name)
        _, applied, record = self._reconcile(uuid, force=True)
        return {
            "applied": applied,
            "served_uuid": record.get("served_uuid"),
            "served_digest": record.get("served_digest"),
            "follow_status": record.get("follow_status"),
        }

    def _reconcile(
        self, uuid: str, force: bool
    ) -> Tuple[str, bool, Dict[str, Any]]:
        """:meth:`reconcile`; ``force`` applies whatever the policy.

        Returns:
            ``(result, applied, record)``.
        """
        result = "error"
        try:
            with self.handler.write_lock(uuid):
                try:
                    record = dict(self.handler.read_dict(uuid))
                except Exception:
                    if force:
                        raise KeyError(f"VMCP server '{uuid}' not found")
                    result = "noop"  # deleted meanwhile
                    return result, False, {}
                runtime = self.server_manager.get_server_by_uuid(uuid)
                if runtime is None:
                    result = "noop"  # nothing is served, so nothing to refresh
                    return result, False, record
                migrated = migrate_legacy_record(record)
                if not skill_reference(record):
                    result = "noop"
                    return result, False, record
                skills = _skills_handler()
                target = resolve_binding(record, skills)
                tool_uuids, snippet_uuids = self._skill_members(target)
                digest = runtime.compute_surface_digest(tool_uuids, snippet_uuids)
                now = datetime.now(timezone.utc).isoformat()
                served_uuid = record.get("served_uuid")
                unchanged = (target, digest) == (
                    served_uuid,
                    record.get("served_digest"),
                ) and digest == runtime.served_digest
                if unchanged:
                    if record_served_state(record, target, digest, now) or migrated:
                        self.handler.write_dict(uuid, record)
                    result = "noop" if target else "not_found"
                    return result, False, record
                served_gone = served_uuid is not None and not skills.object_exists(
                    served_uuid
                )
                if (
                    force
                    or target is None  # R4: nothing to serve, whatever the policy
                    or update_policy(record) != "notify"
                    or served_uuid is None  # first build
                    or served_gone  # R4: the served version was deleted
                ):
                    self.server_manager.apply_surface(
                        runtime, target, tool_uuids, snippet_uuids, digest
                    )
                    record_served_state(record, target, digest, now)
                    self.handler.write_dict(uuid, record)
                    result = "applied" if target else "not_found"
                    logger.info(
                        f"VMCP server '{record.get('name')}' now serves "
                        f"{target or 'nothing'} ({digest})"
                    )
                    return result, True, record
                if (record.get("pending_uuid"), record.get("pending_digest")) != (
                    target,
                    digest,
                ):
                    record["pending_uuid"] = target
                    record["pending_digest"] = digest
                    self.handler.write_dict(uuid, record)
                    result = "pending"
                    notify_pending = getattr(runtime, "notify_pending", None)
                    if callable(notify_pending):
                        notify_pending(target, digest)  # §11.7.4, best effort
                    logger.info(
                        f"VMCP server '{record.get('name')}' has an update pending: "
                        f"{target} ({digest}); apply it with apply-update"
                    )
                    return result, False, record
                if migrated:
                    self.handler.write_dict(uuid, record)
                result = "noop"
                return result, False, record
        except KeyError:
            result = "noop"
            raise
        except Exception as e:
            result = "error"
            logger.error(f"Error reconciling vmcp server '{uuid}': {e}")
            raise
        finally:
            reconcile_vmcp_counter.labels(result=result).inc()

    def delete(self, uuid_or_name: str) -> None:
        """Delete a VMCP server and stop its runtime process.

        Stops the runtime server, removes metadata, cache entries, and description indexes.

        Args:
            uuid_or_name: VMCP server UUID or name to delete.

        Raises:
            KeyError: If VMCP server not found.
        """
        delete_vmcp_counter.inc()
        try:
            uuid = self._resolve_uuid(uuid_or_name)
            with self.handler.write_lock(uuid):
                d = self.handler.read_dict(uuid)
                name = d.get("name")
                parent = d.get("parent")
                try:
                    self.server_manager.remove_server(name or "", uuid or "")
                except Exception as e:
                    logger.warning(f"Could not stop runtime server: {e}")
                if name and uuid:
                    self.handler.update_cache(
                        uuid, new_name=None, old_name=name, old_parent=parent
                    )
                self.handler.delete_object(uuid)
                from skillberry_store.services.registry import get_service
                get_service("skill").remove_dependent("vmcp", uuid)
                if self.handler.descriptions:
                    try:
                        self.handler.descriptions.delete_description(uuid)
                    except Exception as e:
                        logger.warning(
                            f"Could not delete vmcp description for {uuid}: {e}"
                        )
                logger.info(f"VMCP server '{uuid_or_name}' deleted")
        except KeyError:
            raise
        except Exception as e:
            logger.error(f"Error deleting vmcp server '{uuid_or_name}': {e}")
            raise
