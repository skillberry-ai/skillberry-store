"""Business logic for virtual NFS server CRUD operations."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from types import SimpleNamespace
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
    from skillberry_store.modules.vnfs_server_manager import VirtualNfsServerManager

logger = logging.getLogger(__name__)

# observability - metrics
prom_prefix = "sts_service_vnfs_"
create_vnfs_counter = Counter(f"{prom_prefix}create_counter", "vNFS create operations")
list_vnfs_counter = Counter(f"{prom_prefix}list_counter", "vNFS list operations")
get_vnfs_counter = Counter(f"{prom_prefix}get_counter", "vNFS get operations")
delete_vnfs_counter = Counter(f"{prom_prefix}delete_counter", "vNFS delete operations")
update_vnfs_counter = Counter(f"{prom_prefix}update_counter", "vNFS update operations")
start_vnfs_counter = Counter(f"{prom_prefix}start_counter", "vNFS start operations")
search_vnfs_counter = Counter(f"{prom_prefix}search_counter", "vNFS search operations")
reconcile_vnfs_counter = Counter(
    f"{prom_prefix}reconcile_counter",
    "vNFS skill-follow reconciles, by result (docs/update-channel.md §11.5)",
    ["result"],
)

RECONCILE_RESULTS = ("applied", "pending", "noop", "not_found", "error")


def _to_ns(data: Dict[str, Any], served_uuid: Optional[str]) -> SimpleNamespace:
    """Build a SimpleNamespace with attributes needed by VirtualNfsServerManager.add_server.
    
    Args:
        data: Dictionary containing vNFS server configuration.
        served_uuid: The skill version to serve, already resolved through
            :func:`resolve_binding`, or ``None`` to serve nothing.
        
    Returns:
        SimpleNamespace: Object with name, uuid, port, the skill binding,
            description, and protocol attributes.
    """
    return SimpleNamespace(
        name=data.get("name"),
        uuid=data.get("uuid"),
        port=data.get("port"),
        skill_uuid=served_uuid,
        skill_uuid_or_name=data.get("skill_uuid_or_name"),
        served_uuid=served_uuid,
        update_policy=data.get("update_policy") or DEFAULT_UPDATE_POLICY,
        description=data.get("description") or "",
        protocol=data.get("protocol", "webdav"),
    )


def _policy_value(value: Any) -> Optional[str]:
    """The plain string of an ``UpdatePolicy`` (or ``None``)."""
    return getattr(value, "value", value) or None


def _skills_handler():
    from skillberry_store.services.registry import get_service

    return get_service("skill").handler


def _served_path(runtime: Any) -> Optional[str]:
    """The runtime's current version directory (§11.6.1), or ``None``."""
    path = getattr(runtime, "served_path", None) if runtime is not None else None
    return str(path) if path else None


class VnfsService:
    """Service layer for virtual NFS server CRUD operations.
    
    Provides business logic for managing virtual NFS servers, which expose
    snippets through network file system interfaces on specified ports.
    
    Attributes:
        handler: ObjectHandler for vNFS server persistence operations.
        server_manager: VirtualNfsServerManager for runtime server management.
        descriptions: accessed via ``handler.descriptions`` (not stored as a separate attribute).
    """
    
    def __init__(
        self,
        handler: ObjectHandler,
        server_manager: VirtualNfsServerManager,
    ):
        """Initialize the VnfsService.
        
        Args:
            handler: ObjectHandler instance for vNFS server operations.
            server_manager: VirtualNfsServerManager for managing runtime servers.
        """
        self.handler = handler
        self.server_manager = server_manager


    def _resolve_uuid(self, uuid_or_name: str) -> str:
        """Resolve a vNFS server identifier to its UUID.
        
        Args:
            uuid_or_name: vNFS server UUID or name to resolve.
            
        Returns:
            str: The resolved UUID.
            
        Raises:
            KeyError: If vNFS server not found.
        """
        try:
            return self.handler.resolve_to_uuid_or_error(uuid_or_name)
        except Exception as e:
            if hasattr(e, "status_code") and e.status_code == 404:
                raise KeyError(f"vNFS server '{uuid_or_name}' not found")
            raise

    def create(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """Create a new virtual NFS server and start it.

        Creates a vNFS server entry, starts the runtime server process, and updates
        caches and indexes.

        Args:
            data: vNFS server metadata dictionary (name, skill_uuid, port, protocol, etc.).

        Returns:
            Dict[str, Any]: The created vNFS server data with UUID, timestamps, and assigned port.

        Raises:
            ObjectAlreadyExistsError: If vNFS server with the same UUID already exists.
            PortConflictError: If the runtime manager rejects the port as
                unavailable / already in use.
            ValueError: For other server-creation failures.
        """
        from skillberry_store.services.exceptions import (
            ObjectAlreadyExistsError,
            PortConflictError,
        )

        create_vnfs_counter.inc()
        try:
            data["uuid"] = generate_or_validate_uuid(data.get("uuid"))
            if self.handler.object_exists(data["uuid"]):
                raise ObjectAlreadyExistsError(
                    f"vNFS server with UUID '{data['uuid']}' already exists"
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
            try:
                server = self.server_manager.add_server(_to_ns(data, served_uuid))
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
                f"vNFS server '{data.get('name')}' created on port {server.port}"
            )
            return data
        except (KeyError, ValueError):
            raise
        except Exception as exc:
            logger.error(f"Error creating vnfs server '{data.get('name')}': {exc}")
            raise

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

        Under ``notify`` the target may differ from what was built; its digest
        is computed only then, so ``auto`` pays for one build, as before.
        """
        target = (
            resolve_binding(record, _skills_handler())
            if skill_reference(record)
            else None
        )
        if target == served_uuid:
            target_digest = server.served_digest
        else:
            _, target_digest, _ = self.server_manager.build_version(target)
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

            get_service("skill").add_dependent("vnfs", record["uuid"], [pinned])

    def _safe_read(self, uuid: str, label: str) -> Dict[str, Any]:
        """Safely read a vNFS server dictionary with error handling.
        
        Args:
            uuid: vNFS server UUID to read.
            label: Human-readable label for error messages.
            
        Returns:
            Dict[str, Any]: vNFS server metadata dictionary.
            
        Raises:
            KeyError: If vNFS server not found.
        """
        try:
            return self.handler.read_dict(uuid)
        except Exception as e:
            if hasattr(e, "status_code") and e.status_code == 404:
                raise KeyError(f"vNFS server '{label}' not found")
            raise

    def get(self, uuid_or_name: str) -> Dict[str, Any]:
        """Get vNFS server metadata by UUID or name with runtime status.

        Args:
            uuid_or_name: vNFS server UUID or name.

        Returns:
            Dict[str, Any]: vNFS server metadata with 'running' and 'export_path' fields.

        Raises:
            KeyError: If vNFS server not found.
        """
        get_vnfs_counter.inc()
        try:
            uuid = self._resolve_uuid(uuid_or_name)
            with self.handler.read_lock(uuid):
                d = self._safe_read(uuid, uuid_or_name)
                try:
                    runtime = self.server_manager.get_server(
                        d.get("name", ""), d.get("uuid", "")
                    )
                    d["running"] = runtime is not None and runtime.running
                    d["export_path"] = str(runtime.export_path) if runtime else None
                    d["served_path"] = _served_path(runtime)
                except Exception:
                    d["running"] = False
                    d["export_path"] = None
                    d["served_path"] = None
                return d
        except KeyError:
            raise
        except Exception as exc:
            logger.error(f"Error retrieving vnfs server '{uuid_or_name}': {exc}")
            raise

    def _enrich_with_runtime(self, item: Dict[str, Any]) -> Dict[str, Any]:
        """Return a fresh copy of ``item`` with runtime status merged in.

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
        enriched["running"] = runtime is not None and runtime.running
        enriched["export_path"] = str(runtime.export_path) if runtime else None
        enriched["served_path"] = _served_path(runtime)
        # Preserve the historical default for ``protocol`` when the on-disk
        # dict omits it.
        enriched.setdefault("protocol", "webdav")
        return enriched

    def facets(self) -> Dict[str, List[str]]:
        """Return the unique tags / namespaces / states over all vNFS servers."""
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
        """List vNFS servers with optional filter / sort / paginate / project.

        Runtime enrichment (``running`` / ``export_path``) is applied only to
        the current page. Response shape: bare array when neither ``limit``
        nor ``offset`` is set (breaking change vs. the pre-Phase-2 wrapped
        shape); envelope ``{items, total, offset, limit}`` otherwise.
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

        list_vnfs_counter.inc()
        try:
            items = self.handler.list_all_dicts()
            if skill_uuid:
                items = [i for i in items if i.get("skill_uuid") == skill_uuid]
            items = apply_filters(items, search=search, tags=tags, state=state)
            items = apply_sort(items, sort)
            page, total = apply_pagination(items, limit, offset)

            allow = parse_fields_spec(fields, "vnfs")
            enhance = should_run_mechanism(allow, "_enhance")
            enriched: List[Dict[str, Any]] = []
            for item in page:
                try:
                    enriched.append(
                        self._enrich_with_runtime(item) if enhance else dict(item)
                    )
                except Exception as e:
                    logger.warning(
                        f"Error loading vnfs server '{item.get('name')}': {e}"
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
        except Exception as exc:
            logger.error(f"Error listing vnfs servers: {exc}")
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
        """Search vNFS servers by semantic similarity to a search term.

        Args:
            search_term: Free-text query to match against vNFS descriptions.
            max_number_of_results: Upper bound on candidates returned by the
                vector index before threshold filtering.
            similarity_threshold: Maximum allowed similarity score (lower is
                more similar).
            manifest_filter: Manifest property filter expression.
            lifecycle_state: Lifecycle state filter. Defaults to
                ``LifecycleState.ANY`` when ``None`` is passed.
            fields: Optional projection spec. ``None`` (default) returns the
                legacy ``{"filename", "similarity_score"}`` shape. Any other
                value returns projected vNFS dicts with ``similarity_score``
                merged in.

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

        search_vnfs_counter.inc()
        try:
            if lifecycle_state is None:
                lifecycle_state = LifecycleState.ANY
            if not self.handler.descriptions:
                raise RuntimeError("vNFS server search is not available")

            matched = self.handler.descriptions.search_description(
                search_term=search_term, k=max_number_of_results
            )
            filtered = [
                m
                for m in matched
                if float(m["similarity_score"]) <= similarity_threshold
            ]
            candidates: List[Dict[str, Any]] = []
            for m in filtered:
                vnfs_uuid = m.get("filename") or m.get("name")
                if not vnfs_uuid:
                    continue
                try:
                    fetched = self.handler.read_dict(vnfs_uuid)
                    candidate = dict(fetched)
                    candidate["similarity_score"] = m.get("similarity_score", 0.0)
                    candidates.append(candidate)
                except Exception as exc:
                    logger.warning(f"Could not load vnfs '{vnfs_uuid}': {exc}")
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
            allow = parse_fields_spec(fields, "vnfs")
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
        except Exception as exc:
            logger.error(f"Error searching vnfs servers: {exc}")
            raise

    def update(self, uuid_or_name: str, data: Dict[str, Any]) -> Dict[str, Any]:
        """Update an existing vNFS server's metadata and restart it.

        Stops the old runtime server, updates metadata, starts a new runtime server
        with updated configuration, and updates caches and indexes.

        Args:
            uuid_or_name: vNFS server UUID or name to update.
            data: Dictionary of fields to update.

        Returns:
            Dict[str, Any]: The updated vNFS server metadata with new port.

        Raises:
            KeyError: If vNFS server not found.
        """
        update_vnfs_counter.inc()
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
                server = self.server_manager.add_server(_to_ns(data, served_uuid))
                data["port"] = server.port
                self._record_restart(data, served_uuid, server, now)
                from skillberry_store.services.registry import get_service
                get_service("skill").remove_dependent("vnfs", uuid)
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
                logger.info(f"vNFS server '{new_name}' updated on port {server.port}")
                return data
        except KeyError:
            raise
        except Exception as exc:
            logger.error(f"Error updating vnfs server '{uuid_or_name}': {exc}")
            raise

    def start(self, uuid_or_name: str) -> Tuple[Any, bool]:
        """Start (or report already-running) a vNFS server runtime.

        Resolves the vNFS server, checks whether its runtime is already up and
        running; if so, returns the existing runtime with
        ``already_running=True``. Otherwise adds the server via the runtime
        manager.

        Args:
            uuid_or_name: vNFS server UUID or name to start.

        Returns:
            Tuple[Any, bool]: Pair of the runtime server object (whose ``.port``
                callers may read) and a boolean that is ``True`` when the server
                was already running and ``False`` when it was started by this
                call.

        Raises:
            KeyError: If the vNFS server is not found.
        """
        start_vnfs_counter.inc()
        try:
            vnfs_uuid = self._resolve_uuid(uuid_or_name)
            with self.handler.write_lock(vnfs_uuid):
                # A copy: read_dict hands out the live dict-cache entry.
                vnfs_data = dict(self.handler.read_dict(vnfs_uuid))
                server_name = vnfs_data.get("name", "")
                server_uuid = vnfs_data.get("uuid", "")
                try:
                    existing = self.server_manager.get_server(server_name, server_uuid)
                    if existing and existing.running:
                        return existing, True
                except Exception:
                    pass
                migrated = migrate_legacy_record(vnfs_data)
                # The restart rule (§11.5): under notify, keep serving the
                # current version; a reference that no longer resolves serves
                # nothing and reports skill_not_found (R4).
                served_uuid = self._restart_served_uuid(vnfs_data)
                server = self.server_manager.add_server(_to_ns(vnfs_data, served_uuid))
                now = datetime.now(timezone.utc).isoformat()
                if self._record_restart(vnfs_data, served_uuid, server, now) or migrated:
                    self.handler.write_dict(vnfs_uuid, vnfs_data)
                logger.info(f"vNFS server '{server_name}' started on port {server.port}")
                return server, False
        except (KeyError, ValueError):
            raise
        except Exception as exc:
            logger.error(f"Error starting vnfs server '{uuid_or_name}': {exc}")
            raise

    # ------------------------------------------------------------------
    # Skill follow (docs/update-channel.md §11.4, §11.5)
    # ------------------------------------------------------------------

    def follow_targets(self, names, served_uuids) -> List[str]:
        """UUIDs of the servers that follow one of ``names`` or serve one of
        ``served_uuids`` (the :class:`FollowVenue` hook)."""
        return [s.uuid for s in self.server_manager.find_servers(names, served_uuids)]

    def all_server_uuids(self) -> List[str]:
        """UUIDs of every runtime server, for the periodic sweep."""
        return [s.uuid for s in self.server_manager.all_servers()]

    def reconcile(self, uuid: str) -> str:
        """Bring one running server up to date with its skill reference (§11.5).

        Runs under the record's write lock, so it never interleaves with an
        update, start or delete of the same server. Compares a digest of what
        the server should serve with the stored ``served_digest`` and does
        nothing when they match, which makes a redundant reconcile cheap.

        Under ``auto`` a change is applied at once. Under ``notify`` it is
        recorded as pending (``pending_uuid`` / ``pending_digest``) and applied
        only by :meth:`apply_update`, except on a first build and when the
        version served no longer exists, which move on at once (R4). A reference
        that resolves to nothing serves an empty tree and reports
        ``skill_not_found``, whatever the policy.

        Returns:
            One of ``applied``, ``pending``, ``noop``, ``not_found``, ``error``.
        """
        return self._reconcile(uuid, force=False)[0]

    def apply_update(self, uuid_or_name: str) -> Dict[str, Any]:
        """Apply what the server's skill reference resolves to now (§11.8).

        The same steps as :meth:`reconcile` with the policy forced to ``auto``.
        It applies the current target, which may be newer than the recorded
        pending change, and its response says what was applied.

        Returns:
            ``{applied, served_uuid, served_digest, follow_status}``. ``applied``
            is ``False`` when the server already serves its target, or is not
            running (start it first).

        Raises:
            KeyError: If the vNFS server is not found.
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

        Raises:
            KeyError: ``force`` and the record does not exist.
        """
        result = "error"
        try:
            with self.handler.write_lock(uuid):
                try:
                    record = dict(self.handler.read_dict(uuid))
                except Exception:
                    if force:
                        raise KeyError(f"vNFS server '{uuid}' not found")
                    result = "noop"  # deleted meanwhile
                    return result, False, {}
                runtime = self.server_manager.get_server_by_uuid(uuid)
                if runtime is None or not runtime.running:
                    result = "noop"  # nothing is served, so nothing to refresh
                    return result, False, record
                migrated = migrate_legacy_record(record)
                if not skill_reference(record):
                    result = "noop"
                    return result, False, record
                skills = _skills_handler()
                target = resolve_binding(record, skills)
                files, digest, skill_name = self.server_manager.build_version(target)
                now = datetime.now(timezone.utc).isoformat()
                served_uuid = record.get("served_uuid")
                unchanged = (target, digest) == (
                    served_uuid,
                    record.get("served_digest"),
                ) and digest == runtime.served_digest
                if unchanged:
                    # Clears a pending change the target has caught up with.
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
                    self.server_manager.apply_version(
                        runtime, target, files, digest, skill_name, now
                    )
                    record_served_state(record, target, digest, now)
                    self.handler.write_dict(uuid, record)
                    result = "applied" if target else "not_found"
                    logger.info(
                        f"vNFS server '{record.get('name')}' now serves "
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
                    logger.info(
                        f"vNFS server '{record.get('name')}' has an update pending: "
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
        except Exception as exc:
            result = "error"
            logger.error(f"Error reconciling vnfs server '{uuid}': {exc}")
            raise
        finally:
            reconcile_vnfs_counter.labels(result=result).inc()

    def delete(self, uuid_or_name: str) -> None:
        """Delete a vNFS server and stop its runtime process.

        Stops the runtime server, removes metadata, cache entries, and description indexes.

        Args:
            uuid_or_name: vNFS server UUID or name to delete.

        Raises:
            KeyError: If vNFS server not found.
        """
        delete_vnfs_counter.inc()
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
                get_service("skill").remove_dependent("vnfs", uuid)
                if self.handler.descriptions:
                    try:
                        self.handler.descriptions.delete_description(uuid)
                    except Exception as e:
                        logger.warning(
                            f"Could not delete vnfs description for {uuid}: {e}"
                        )
                logger.info(f"vNFS server '{uuid_or_name}' deleted")
        except KeyError:
            raise
        except Exception as exc:
            logger.error(f"Error deleting vnfs server '{uuid_or_name}': {exc}")
            raise
