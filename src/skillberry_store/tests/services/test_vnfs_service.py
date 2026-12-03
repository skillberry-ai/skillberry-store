import pytest
from unittest.mock import MagicMock, patch
from fastapi import HTTPException
from skillberry_store.services.vnfs_service import VnfsService


def _handler(exists=False):
    h = MagicMock()
    h.object_exists.return_value = exists
    h.get_cache_parent_for_head.return_value = None
    h.resolve_to_uuid_or_error.return_value = "dddd-4444"
    h.read_dict.return_value = {
        "uuid": "dddd-4444", "name": "v1", "port": 9000,
        "created_at": "2024-01-01T00:00:00+00:00", "parent": None,
    }
    h.list_all_dicts.return_value = [{"uuid": "dddd-4444", "name": "v1", "port": 9000, "modified_at": "2024-02-01"}]
    return h


def _manager():
    m = MagicMock()
    runtime = MagicMock()
    runtime.port = 9000
    runtime.running = True
    runtime.export_path = "/tmp/export"
    m.add_server.return_value = runtime
    m.get_server.return_value = runtime
    return m


def test_create_returns_dict_with_port():
    svc = VnfsService(_handler(), _manager())
    result = svc.create({"name": "v1", "uuid": None})
    assert "uuid" in result
    assert result["port"] == 9000


def test_create_raises_on_duplicate():
    svc = VnfsService(_handler(exists=True), _manager())
    with pytest.raises(ValueError, match="already exists"):
        svc.create({"name": "v1", "uuid": None})


def test_list_includes_running_status():
    svc = VnfsService(_handler(), _manager())
    result = svc.list_all()
    # After Phase 3 (vmcp/vnfs) the wrapper was dropped — the service now
    # returns a bare list of enriched server dicts.
    assert isinstance(result, list)
    assert len(result) == 1
    assert result[0]["running"] is True


def test_delete_stops_runtime_then_removes_persistent():
    h = _handler()
    mgr = _manager()
    svc = VnfsService(h, mgr)
    with patch("skillberry_store.services.registry.get_service", return_value=MagicMock()):
        svc.delete("v1")
    mgr.remove_server.assert_called_once()
    h.delete_object.assert_called_once()


# ── Phase 3 (vmcp/vnfs) — pagination / facets / enrichment ──────────────


def _multi_handler(items):
    h = _handler()
    h.list_all_dicts.return_value = items
    return h


def test_list_all_pagination_envelope():
    items = [
        {"uuid": f"u{i}", "name": f"v{i}", "port": 9000 + i, "modified_at": f"2024-01-{i:02d}"}
        for i in range(1, 6)
    ]
    svc = VnfsService(_multi_handler(items), _manager())
    result = svc.list_all(limit=2, offset=0)
    assert isinstance(result, dict)
    assert result["total"] == 5
    assert len(result["items"]) == 2


def test_list_all_enrichment_only_runs_on_the_page():
    items = [
        {"uuid": f"u{i}", "name": f"v{i}", "port": 9000 + i, "modified_at": f"2024-01-{i:02d}"}
        for i in range(1, 6)
    ]
    mgr = _manager()
    svc = VnfsService(_multi_handler(items), mgr)
    svc.list_all(limit=2, offset=0)
    assert mgr.get_server.call_count == 2


def test_list_all_fields_list_preset_projects_and_still_enriches():
    items = [
        {
            "uuid": "u1",
            "name": "v1",
            "port": 9000,
            "modified_at": "2024-02-01",
            "extra_disk_field": {"heavy": "x"},
        },
    ]
    svc = VnfsService(_multi_handler(items), _manager())
    result = svc.list_all(fields="narrow")
    assert result[0]["name"] == "v1"
    assert result[0]["running"] is True
    assert result[0]["export_path"] == "/tmp/export"
    assert "extra_disk_field" not in result[0]


def test_list_all_does_not_mutate_cache_entries():
    original = {"uuid": "u1", "name": "v1", "port": 9000, "modified_at": "2024-02-01"}
    svc = VnfsService(_multi_handler([original]), _manager())
    svc.list_all()
    assert "running" not in original
    assert "export_path" not in original


def test_facets_returns_tags_namespaces_states():
    items = [
        {"uuid": "u1", "tags": ["prod", "namespace:team-a"], "state": "approved"},
        {"uuid": "u2", "tags": ["dev"], "state": "new"},
    ]
    svc = VnfsService(_multi_handler(items), _manager())
    facets = svc.facets()
    assert set(facets["tags"]) >= {"prod", "dev"}
    assert facets["namespaces"] == ["team-a"]
    assert set(facets["states"]) == {"approved", "new"}


# ── Skill follow mode (docs/update-channel.md §11.1, stage 1) ──────────

import uuid as _uuidlib
from contextlib import contextmanager

from skillberry_store.modules.object_handler import ObjectHandler
from skillberry_store.services.exceptions import SkillReferenceConflictError


class _Store:
    """In-memory stand-in for the vNFS handler: just enough for the service."""

    def __init__(self):
        self.records = {}

    def handler(self):
        h = MagicMock()
        h.descriptions = None
        h.get_cache_parent_for_head.return_value = None
        h.object_exists.side_effect = lambda u: u in self.records
        h.write_dict.side_effect = lambda u, d: self.records.__setitem__(u, dict(d))
        h.read_dict.side_effect = lambda u: self.records[u]
        h.list_all_dicts.side_effect = lambda: list(self.records.values())
        h.resolve_to_uuid_or_error.side_effect = lambda u: u
        return h


def _follow_manager():
    m = MagicMock()

    def _add(ns):
        runtime = MagicMock()
        runtime.port = 9000
        runtime.running = True
        runtime.export_path = "/tmp/export"
        runtime.served_uuid = ns.served_uuid
        runtime.served_digest = f"sha256:{ns.served_uuid}"
        return runtime

    m.add_server.side_effect = _add
    m.get_server.return_value = None
    return m


def _new_skill_version(skills: ObjectHandler, name: str) -> str:
    uuid = str(_uuidlib.uuid4())
    skills.write_dict(
        uuid,
        {
            "uuid": uuid,
            "name": name,
            "parent": skills.get_cache_parent_for_head(uuid, name),
            "tool_uuids": [],
            "snippet_uuids": [],
        },
    )
    skills.update_cache(uuid, new_name=name)
    return uuid


@pytest.fixture()
def follow_env(tmp_path):
    skills = ObjectHandler(str(tmp_path / "skills"), "skill")
    skill_service = MagicMock()
    skill_service.handler = skills
    store = _Store()
    svc = VnfsService(store.handler(), _follow_manager())

    @contextmanager
    def registry():
        with patch(
            "skillberry_store.services.registry.get_service",
            return_value=skill_service,
        ):
            yield

    return svc, store, skills, skill_service, registry


def test_follower_registers_no_dependent_and_pinned_server_does(follow_env):
    svc, store, skills, skill_service, registry = follow_env
    v1 = _new_skill_version(skills, "pdf")
    with registry():
        follower = svc.create({"name": "f", "skill_uuid_or_name": "pdf"})
        pinned = svc.create({"name": "p", "skill_uuid_or_name": v1})
    calls = skill_service.add_dependent.call_args_list
    assert [c.args for c in calls] == [("vnfs", pinned["uuid"], [v1])]
    assert follower["uuid"] not in str(calls)


def test_stored_state_is_set_on_create(follow_env):
    svc, store, skills, _, registry = follow_env
    v1 = _new_skill_version(skills, "pdf")
    with registry():
        result = svc.create({"name": "f", "skill_uuid_or_name": "pdf"})
    stored = store.records[result["uuid"]]
    assert stored["skill_uuid_or_name"] == "pdf"
    assert stored["served_uuid"] == v1
    assert stored["served_digest"] == f"sha256:{v1}"
    assert stored["served_at"]
    assert stored["follow_status"] == "ok"
    assert stored["pending_uuid"] is None and stored["pending_digest"] is None
    assert stored["update_policy"] == "auto"


def test_the_deprecated_alias_on_create_behaves_like_the_canonical_field(follow_env):
    svc, store, skills, skill_service, registry = follow_env
    _new_skill_version(skills, "pdf")
    with registry():
        result = svc.create({"name": "f", "skill_uuid": "pdf"})
    assert store.records[result["uuid"]]["skill_uuid_or_name"] == "pdf"
    skill_service.add_dependent.assert_not_called()


def test_an_unknown_reference_is_a_key_error(follow_env):
    svc, store, skills, _, registry = follow_env
    with registry():
        with pytest.raises(KeyError):
            svc.create({"name": "f", "skill_uuid_or_name": "nope"})
        with pytest.raises(KeyError):
            svc.create(
                {"name": "g", "skill_uuid_or_name": "11111111-1111-4111-8111-111111111111"}
            )
    assert store.records == {}
    svc.server_manager.add_server.assert_not_called()


def test_conflicting_references_on_create_raise(follow_env):
    svc, store, skills, _, registry = follow_env
    v1 = _new_skill_version(skills, "pdf")
    with registry():
        with pytest.raises(SkillReferenceConflictError):
            svc.create({"name": "f", "skill_uuid_or_name": "pdf", "skill_uuid": v1})


def test_update_sending_back_the_served_uuid_keeps_a_follower_following(follow_env):
    svc, store, skills, skill_service, registry = follow_env
    v1 = _new_skill_version(skills, "pdf")
    with registry():
        uuid = svc.create({"name": "f", "skill_uuid_or_name": "pdf"})["uuid"]
        v2 = _new_skill_version(skills, "pdf")
        # Today's GUI: GET, then PUT back with only the fields it knows.
        svc.update(uuid, {"name": "f", "description": "new", "skill_uuid": v1})
    stored = store.records[uuid]
    assert stored["skill_uuid_or_name"] == "pdf"
    # The update restarted the server, which builds from the current HEAD.
    assert stored["served_uuid"] == v2
    assert stored["skill_uuid"] == v2
    skill_service.add_dependent.assert_not_called()


def test_update_with_another_skill_uuid_rebinds(follow_env):
    svc, store, skills, skill_service, registry = follow_env
    v1 = _new_skill_version(skills, "pdf")
    other = _new_skill_version(skills, "docx")
    with registry():
        uuid = svc.create({"name": "f", "skill_uuid_or_name": "pdf"})["uuid"]
        svc.update(uuid, {"name": "f", "skill_uuid": other})
    stored = store.records[uuid]
    assert stored["skill_uuid_or_name"] == other
    assert stored["served_uuid"] == other
    skill_service.add_dependent.assert_called_once_with("vnfs", uuid, [other])


def test_update_to_an_unknown_reference_is_a_key_error_and_keeps_the_server(follow_env):
    svc, store, skills, _, registry = follow_env
    _new_skill_version(skills, "pdf")
    with registry():
        uuid = svc.create({"name": "f", "skill_uuid_or_name": "pdf"})["uuid"]
        before = dict(store.records[uuid])
        with pytest.raises(KeyError):
            svc.update(uuid, {"name": "f", "skill_uuid_or_name": "nope"})
    assert store.records[uuid] == before
    svc.server_manager.remove_server.assert_not_called()


def test_update_keeps_the_stored_policy_when_omitted(follow_env):
    svc, store, skills, _, registry = follow_env
    _new_skill_version(skills, "pdf")
    with registry():
        uuid = svc.create(
            {"name": "f", "skill_uuid_or_name": "pdf", "update_policy": "notify"}
        )["uuid"]
        svc.update(uuid, {"name": "f", "update_policy": None})
    assert store.records[uuid]["update_policy"] == "notify"


def test_skill_uuid_equals_served_uuid_for_followers_and_pinned(follow_env):
    svc, store, skills, _, registry = follow_env
    v1 = _new_skill_version(skills, "pdf")
    v2 = _new_skill_version(skills, "pdf")
    with registry():
        f = svc.create({"name": "f", "skill_uuid_or_name": "pdf"})["uuid"]
        p = svc.create({"name": "p", "skill_uuid_or_name": v1})["uuid"]
    assert store.records[f]["skill_uuid"] == store.records[f]["served_uuid"] == v2
    assert store.records[p]["skill_uuid"] == store.records[p]["served_uuid"] == v1


def test_the_skill_uuid_filter_finds_a_follower_by_the_version_it_serves(follow_env):
    svc, store, skills, _, registry = follow_env
    _new_skill_version(skills, "pdf")
    v2 = _new_skill_version(skills, "pdf")
    with registry():
        f = svc.create({"name": "f", "skill_uuid_or_name": "pdf"})["uuid"]
    assert [i["uuid"] for i in svc.list_all(skill_uuid=v2)] == [f]


def test_start_of_a_follower_whose_name_is_gone_serves_nothing(follow_env):
    svc, store, skills, _, registry = follow_env
    v1 = _new_skill_version(skills, "pdf")
    with registry():
        uuid = svc.create({"name": "f", "skill_uuid_or_name": "pdf"})["uuid"]
        skills.update_cache(v1, new_name=None, old_name="pdf", old_parent=None)
        skills.delete_object(v1)
        server, already = svc.start(uuid)
    assert already is False
    stored = store.records[uuid]
    assert stored["served_uuid"] is None
    assert stored["follow_status"] == "skill_not_found"


def test_a_server_without_a_skill_has_no_follow_status(follow_env):
    svc, store, skills, skill_service, registry = follow_env
    result = svc.create({"name": "empty"})
    stored = store.records[result["uuid"]]
    assert stored["skill_uuid_or_name"] is None
    assert stored["follow_status"] is None
    skill_service.add_dependent.assert_not_called()


def test_update_without_a_name_keeps_the_stored_name(follow_env):
    """Today's GUI sends no name on update. Storing None put the runtime under
    a key remove_server could not find again, leaking the server and its port."""
    svc, store, skills, _, registry = follow_env
    _new_skill_version(skills, "pdf")
    with registry():
        uuid = svc.create({"name": "f", "skill_uuid_or_name": "pdf"})["uuid"]
        svc.update(uuid, {"description": "edited"})
        svc.update(uuid, {"description": "again"})
    assert store.records[uuid]["name"] == "f"
    removed = [c.args for c in svc.server_manager.remove_server.call_args_list]
    assert removed == [("f", uuid), ("f", uuid)]
    added = [c.args[0].name for c in svc.server_manager.add_server.call_args_list]
    assert added == ["f", "f", "f"]


# ── reconcile (docs/update-channel.md §11.5, stage 2) ─────────────────


@pytest.fixture()
def live_env(tmp_path, monkeypatch):
    """A real VnfsService over real handlers and a real manager; the WebDAV
    backend builds its provider but binds no socket."""
    from pathlib import Path

    from skillberry_store.modules import vnfs_server_manager as mgr_mod
    from skillberry_store.modules.vnfs_server import (
        WebDavBackend,
        swappable_filesystem_provider_class,
    )
    from skillberry_store.modules.vnfs_server_manager import VirtualNfsServerManager

    handlers = {
        t: ObjectHandler(str(tmp_path / t), t) for t in ("skill", "tool", "snippet", "vnfs")
    }
    monkeypatch.setattr(mgr_mod, "get_object_handler", lambda t: handlers[t])
    monkeypatch.setattr(mgr_mod, "get_vnfs_directory", lambda: str(tmp_path / "vnfs"))

    def fake_start(self, export_path, port):
        self._provider = swappable_filesystem_provider_class()(
            export_path, jail_folder=self._jail_root
        )

    monkeypatch.setattr(WebDavBackend, "start", fake_start)
    monkeypatch.setattr(WebDavBackend, "stop", lambda self: None)
    skill_service = MagicMock()
    skill_service.handler = handlers["skill"]
    monkeypatch.setattr(
        "skillberry_store.services.registry.get_service", lambda _t: skill_service
    )
    manager = VirtualNfsServerManager()
    svc = VnfsService(handlers["vnfs"], manager)

    def skill_md(uuid):
        runtime = manager.get_server_by_uuid(uuid)
        path = runtime.backend._provider._loc_to_file_path("/pdf/SKILL.md")
        return Path(path).read_text() if Path(path).exists() else None

    yield svc, handlers, skill_md
    manager.cleanup_all_servers()


def _version(handlers, name, description):
    skills = handlers["skill"]
    uuid = str(_uuidlib.uuid4())
    skills.write_dict(
        uuid,
        {
            "uuid": uuid,
            "name": name,
            "description": description,
            "parent": skills.get_cache_parent_for_head(uuid, name),
            "tool_uuids": [],
            "snippet_uuids": [],
        },
    )
    skills.update_cache(uuid, new_name=name)
    return uuid


def _counter(result):
    from skillberry_store.services.vnfs_service import reconcile_vnfs_counter

    return reconcile_vnfs_counter.labels(result=result)._value.get()


def test_reconcile_is_a_noop_for_an_unchanged_digest(live_env):
    svc, handlers, skill_md = live_env
    _version(handlers, "pdf", "One")
    uuid = svc.create({"name": "f", "skill_uuid_or_name": "pdf"})["uuid"]
    before = dict(handlers["vnfs"].read_dict(uuid))
    served_path = svc.server_manager.get_server_by_uuid(uuid).served_path
    noops = _counter("noop")
    assert svc.reconcile(uuid) == "noop"
    assert _counter("noop") == noops + 1
    assert handlers["vnfs"].read_dict(uuid) == before
    assert svc.server_manager.get_server_by_uuid(uuid).served_path == served_path


def test_reconcile_applies_a_new_head(live_env):
    svc, handlers, skill_md = live_env
    v1 = _version(handlers, "pdf", "One")
    uuid = svc.create({"name": "f", "skill_uuid_or_name": "pdf"})["uuid"]
    v2 = _version(handlers, "pdf", "Two")
    assert svc.reconcile(uuid) == "applied"
    stored = handlers["vnfs"].read_dict(uuid)
    assert stored["served_uuid"] == stored["skill_uuid"] == v2
    assert stored["follow_status"] == "ok"
    assert "Two" in skill_md(uuid)
    assert svc.server_manager.get_server_by_uuid(uuid).served_uuid == v2
    assert v1 != v2


def test_reconcile_applies_an_in_place_edit_of_a_pinned_uuid(live_env):
    svc, handlers, skill_md = live_env
    v1 = _version(handlers, "pdf", "One")
    uuid = svc.create({"name": "p", "skill_uuid_or_name": v1})["uuid"]
    digest = handlers["vnfs"].read_dict(uuid)["served_digest"]
    record = dict(handlers["skill"].read_dict(v1))
    handlers["skill"].write_dict(v1, {**record, "description": "One, edited"})
    _version(handlers, "pdf", "A newer version a pinned server ignores")
    assert svc.reconcile(uuid) == "applied"
    stored = handlers["vnfs"].read_dict(uuid)
    assert stored["served_uuid"] == v1
    assert stored["served_digest"] != digest
    assert "One, edited" in skill_md(uuid)


def test_reconcile_serves_an_empty_tree_when_the_name_is_deleted(live_env):
    svc, handlers, skill_md = live_env
    v1 = _version(handlers, "pdf", "One")
    uuid = svc.create({"name": "f", "skill_uuid_or_name": "pdf"})["uuid"]
    handlers["skill"].update_cache(v1, new_name=None, old_name="pdf", old_parent=None)
    handlers["skill"].delete_object(v1)
    assert svc.reconcile(uuid) == "not_found"
    stored = handlers["vnfs"].read_dict(uuid)
    assert stored["served_uuid"] is None and stored["skill_uuid"] is None
    assert stored["follow_status"] == "skill_not_found"
    runtime = svc.server_manager.get_server_by_uuid(uuid)
    from skillberry_store.modules.vnfs_server import VERSION_MARKER

    assert [p.name for p in runtime.served_path.iterdir()] == [VERSION_MARKER]
    # A second pass changes nothing, and still reports not_found.
    path = runtime.served_path
    assert svc.reconcile(uuid) == "not_found"
    assert runtime.served_path == path


def test_reconcile_rolls_back_when_the_head_is_deleted(live_env):
    svc, handlers, skill_md = live_env
    v1 = _version(handlers, "pdf", "One")
    v2 = _version(handlers, "pdf", "Two")
    uuid = svc.create({"name": "f", "skill_uuid_or_name": "pdf"})["uuid"]
    handlers["skill"].update_cache(v2, new_name=None, old_name="pdf", old_parent=v1)
    handlers["skill"].delete_object(v2)
    assert svc.reconcile(uuid) == "applied"
    assert handlers["vnfs"].read_dict(uuid)["served_uuid"] == v1
    assert "One" in skill_md(uuid)


def test_reconcile_of_a_deleted_or_stopped_server_is_a_noop(live_env):
    svc, handlers, _ = live_env
    _version(handlers, "pdf", "One")
    assert svc.reconcile(str(_uuidlib.uuid4())) == "noop"
    uuid = svc.create({"name": "f", "skill_uuid_or_name": "pdf"})["uuid"]
    svc.server_manager.remove_server("f", uuid)
    assert svc.reconcile(uuid) == "noop"


def test_follow_targets_and_all_server_uuids(live_env):
    svc, handlers, _ = live_env
    v1 = _version(handlers, "pdf", "One")
    f = svc.create({"name": "f", "skill_uuid_or_name": "pdf"})["uuid"]
    p = svc.create({"name": "p", "skill_uuid_or_name": v1})["uuid"]
    assert svc.follow_targets({"pdf"}, set()) == [f]
    assert sorted(svc.follow_targets(set(), {v1})) == sorted([f, p])
    assert sorted(svc.all_server_uuids()) == sorted([f, p])
    # A pinned reference is a UUID, so it never matches a name.
    assert svc.follow_targets({v1}, set()) == []


# ── notify policy and apply-update (docs/update-channel.md §11.5, stage 4) ──


def _notify_follower(svc, handlers):
    v1 = _version(handlers, "pdf", "One")
    uuid = svc.create(
        {"name": "f", "skill_uuid_or_name": "pdf", "update_policy": "notify"}
    )["uuid"]
    return v1, uuid


def test_a_change_under_notify_sets_pending_without_swapping(live_env):
    svc, handlers, skill_md = live_env
    v1, uuid = _notify_follower(svc, handlers)
    runtime = svc.server_manager.get_server_by_uuid(uuid)
    path = runtime.served_path
    v2 = _version(handlers, "pdf", "Two")
    assert svc.reconcile(uuid) == "pending"
    stored = handlers["vnfs"].read_dict(uuid)
    assert stored["served_uuid"] == v1
    assert stored["pending_uuid"] == v2
    assert stored["pending_digest"] and stored["pending_digest"] != stored["served_digest"]
    assert runtime.served_path == path
    assert "One" in skill_md(uuid)
    # The same pending change is not recorded twice.
    assert svc.reconcile(uuid) == "noop"


def test_apply_update_swaps_and_clears_pending(live_env):
    svc, handlers, skill_md = live_env
    v1, uuid = _notify_follower(svc, handlers)
    v2 = _version(handlers, "pdf", "Two")
    svc.reconcile(uuid)
    result = svc.apply_update(uuid)
    stored = handlers["vnfs"].read_dict(uuid)
    assert result == {
        "applied": True,
        "served_uuid": v2,
        "served_digest": stored["served_digest"],
        "follow_status": "ok",
    }
    assert stored["pending_uuid"] is None and stored["pending_digest"] is None
    assert "Two" in skill_md(uuid)


def test_apply_update_applies_the_current_target_even_if_newer_than_pending(live_env):
    svc, handlers, skill_md = live_env
    v1, uuid = _notify_follower(svc, handlers)
    _version(handlers, "pdf", "Two")
    svc.reconcile(uuid)
    v3 = _version(handlers, "pdf", "Three")  # no reconcile ran for it yet
    assert svc.apply_update("f")["served_uuid"] == v3
    assert "Three" in skill_md(uuid)


def test_apply_update_with_nothing_pending_returns_applied_false(live_env):
    svc, handlers, _ = live_env
    v1, uuid = _notify_follower(svc, handlers)
    result = svc.apply_update(uuid)
    assert result["applied"] is False
    assert result["served_uuid"] == v1
    assert result["follow_status"] == "ok"


def test_apply_update_of_an_unknown_server_is_a_key_error(live_env):
    svc, _, _ = live_env
    with pytest.raises(KeyError):
        svc.apply_update(str(_uuidlib.uuid4()))


def test_removal_of_the_served_version_overrides_notify(live_env):
    """R4: notify never keeps content exposed after the store deleted it."""
    svc, handlers, skill_md = live_env
    v1 = _version(handlers, "pdf", "One")
    v2 = _version(handlers, "pdf", "Two")
    uuid = svc.create(
        {"name": "f", "skill_uuid_or_name": "pdf", "update_policy": "notify"}
    )["uuid"]
    handlers["skill"].update_cache(v2, new_name=None, old_name="pdf", old_parent=v1)
    handlers["skill"].delete_object(v2)
    assert svc.reconcile(uuid) == "applied"
    stored = handlers["vnfs"].read_dict(uuid)
    assert stored["served_uuid"] == v1
    assert stored["pending_uuid"] is None
    assert "One" in skill_md(uuid)


def test_a_deleted_name_overrides_notify(live_env):
    svc, handlers, _ = live_env
    v1, uuid = _notify_follower(svc, handlers)
    handlers["skill"].update_cache(v1, new_name=None, old_name="pdf", old_parent=None)
    handlers["skill"].delete_object(v1)
    assert svc.reconcile(uuid) == "not_found"
    assert handlers["vnfs"].read_dict(uuid)["follow_status"] == "skill_not_found"


def test_an_in_place_edit_of_a_pinned_version_under_notify_is_pending(live_env):
    """R3: the policy covers in-place changes too."""
    svc, handlers, skill_md = live_env
    v1 = _version(handlers, "pdf", "One")
    uuid = svc.create(
        {"name": "p", "skill_uuid_or_name": v1, "update_policy": "notify"}
    )["uuid"]
    record = dict(handlers["skill"].read_dict(v1))
    handlers["skill"].write_dict(v1, {**record, "description": "One, edited"})
    assert svc.reconcile(uuid) == "pending"
    stored = handlers["vnfs"].read_dict(uuid)
    assert stored["pending_uuid"] == stored["served_uuid"] == v1
    assert "One, edited" not in skill_md(uuid)
    assert svc.apply_update(uuid)["applied"] is True
    assert "One, edited" in skill_md(uuid)


def test_restart_under_notify_serves_the_served_uuid_not_the_target(live_env, monkeypatch):
    from skillberry_store.modules.vnfs_server_manager import VirtualNfsServerManager

    svc, handlers, _ = live_env
    v1, uuid = _notify_follower(svc, handlers)
    v2 = _version(handlers, "pdf", "Two")
    svc.server_manager.cleanup_all_servers()
    # A store restart: a new manager loads the record from disk.
    manager = VirtualNfsServerManager()
    try:
        runtime = manager.get_server_by_uuid(uuid)
        assert runtime.served_uuid == v1
        stored = handlers["vnfs"].read_dict(uuid)
        assert stored["served_uuid"] == v1
        assert stored["pending_uuid"] == v2
    finally:
        manager.cleanup_all_servers()


def test_start_under_notify_serves_the_served_uuid_not_the_target(live_env):
    svc, handlers, skill_md = live_env
    v1, uuid = _notify_follower(svc, handlers)
    v2 = _version(handlers, "pdf", "Two")
    svc.server_manager.remove_server("f", uuid)
    svc.start(uuid)
    stored = handlers["vnfs"].read_dict(uuid)
    assert stored["served_uuid"] == v1 and stored["pending_uuid"] == v2
    assert "One" in skill_md(uuid)


def test_a_put_that_only_changes_the_description_keeps_the_change_pending(live_env):
    svc, handlers, skill_md = live_env
    v1, uuid = _notify_follower(svc, handlers)
    v2 = _version(handlers, "pdf", "Two")
    svc.reconcile(uuid)
    svc.update(uuid, {"description": "edited"})
    stored = handlers["vnfs"].read_dict(uuid)
    assert stored["served_uuid"] == v1
    assert stored["pending_uuid"] == v2
    assert stored["update_policy"] == "notify"
    assert "One" in skill_md(uuid)


def test_a_put_that_changes_the_reference_applies_it_at_once(live_env):
    svc, handlers, skill_md = live_env
    v1, uuid = _notify_follower(svc, handlers)
    _version(handlers, "pdf", "Two")
    svc.reconcile(uuid)
    other = _version(handlers, "docx", "Other skill")
    svc.update(uuid, {"skill_uuid_or_name": "docx"})
    stored = handlers["vnfs"].read_dict(uuid)
    assert stored["served_uuid"] == other
    assert stored["pending_uuid"] is None


def test_restart_after_an_in_place_edit_under_notify_warns(live_env, caplog):
    """L2: the old bytes no longer exist, so the current ones are served."""
    svc, handlers, skill_md = live_env
    v1 = _version(handlers, "pdf", "One")
    uuid = svc.create(
        {"name": "p", "skill_uuid_or_name": v1, "update_policy": "notify"}
    )["uuid"]
    old_digest = handlers["vnfs"].read_dict(uuid)["served_digest"]
    record = dict(handlers["skill"].read_dict(v1))
    handlers["skill"].write_dict(v1, {**record, "description": "One, edited"})
    svc.server_manager.remove_server("p", uuid)
    caplog.set_level("WARNING")
    svc.start(uuid)
    stored = handlers["vnfs"].read_dict(uuid)
    assert stored["served_digest"] != old_digest
    assert stored["pending_uuid"] is None
    assert "edited in place while it was not running" in caplog.text
    assert "One, edited" in skill_md(uuid)
