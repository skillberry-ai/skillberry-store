from unittest.mock import MagicMock

from skillberry_store.access_control.config import AccessControlConfig
from skillberry_store.plugins.store_api import StoreAPI

# Enforcement point 2 is inert in ``disabled`` mode, which is what lets these
# tests exercise StoreAPI's delegation without standing up an ACL config, a
# session or an ambient subject. Admission control itself is covered in
# test_store_api_admit.py.
ACL_DISABLED = AccessControlConfig(mode="disabled")


def _store_with_vmcp():
    vmcp_service = MagicMock()
    vmcp_service.create.return_value = {"uuid": "v1", "port": 10001}
    vmcp_service.get.return_value = {"uuid": "v1", "port": 10001, "running": True}
    # Phase 3 (vmcp/vnfs): ``list_all`` now returns a bare list.
    vmcp_service.list_all.return_value = [{"uuid": "v1"}]
    return StoreAPI({"vmcp": vmcp_service}, ACL_DISABLED), vmcp_service


def test_create_vmcp_delegates():
    store, svc = _store_with_vmcp()
    result = store.create_vmcp({"name": "n", "skill_uuid": "s1"}, env_id="e1")
    svc.create.assert_called_once_with({"name": "n", "skill_uuid": "s1"}, env_id="e1")
    assert result["uuid"] == "v1"


def test_get_vmcp_returns_none_on_keyerror():
    store, svc = _store_with_vmcp()
    svc.get.side_effect = KeyError("missing")
    assert store.get_vmcp("nope") is None


def test_list_vmcps_returns_list():
    store, svc = _store_with_vmcp()
    assert store.list_vmcps() == [{"uuid": "v1"}]


def test_start_and_delete_vmcp_delegate():
    store, svc = _store_with_vmcp()
    store.start_vmcp("v1")
    svc.server_manager.add_server.assert_not_called()  # start goes via service helper
    store.delete_vmcp("v1")
    svc.delete.assert_called_once_with("v1")


def test_vmcp_methods_safe_without_service():
    store = StoreAPI({}, ACL_DISABLED)
    assert store.get_vmcp("x") is None
    assert store.list_vmcps() == []
    assert store.delete_vmcp("x") is False


def test_delete_tool_delegates():
    tools_service = MagicMock()
    store = StoreAPI({"tools": tools_service}, ACL_DISABLED)
    store.delete_tool("t1")
    tools_service.delete.assert_called_once_with("t1")


def test_delete_skill_delegates():
    skills_service = MagicMock()
    store = StoreAPI({"skills": skills_service}, ACL_DISABLED)
    store.delete_skill("s1")
    skills_service.delete.assert_called_once_with("s1")


def test_start_vmcp_goes_through_vmcp_service_start():
    store, svc = _store_with_vmcp()
    assert store.start_vmcp("v1", env_id="e1") is True
    svc.start.assert_called_once_with("v1", env_id="e1")
    svc.server_manager.add_server.assert_not_called()


def test_start_vmcp_returns_false_when_start_fails():
    store, svc = _store_with_vmcp()
    svc.start.side_effect = KeyError("missing")
    assert store.start_vmcp("nope") is False


def test_start_vmcp_works_for_a_follower(tmp_path):
    """A follower started through StoreAPI serves the name's current HEAD."""
    import uuid as uuidlib
    from unittest.mock import patch

    from skillberry_store.modules.object_handler import ObjectHandler
    from skillberry_store.services.vmcp_service import VmcpService

    skills = ObjectHandler(str(tmp_path / "skills"), "skill")
    for tools in (["t-old"], ["t-new"]):
        uuid = str(uuidlib.uuid4())
        skills.write_dict(
            uuid,
            {
                "uuid": uuid,
                "name": "pdf",
                "parent": skills.get_cache_parent_for_head(uuid, "pdf"),
                "tool_uuids": tools,
                "snippet_uuids": [],
            },
        )
        skills.update_cache(uuid, new_name="pdf")
    head = uuid
    skill_service = MagicMock()
    skill_service.handler = skills
    skill_service.get.side_effect = lambda u: skills.read_dict(u)

    records = {"vm-1": {"uuid": "vm-1", "name": "f", "skill_uuid_or_name": "pdf"}}
    handler = MagicMock()
    handler.resolve_to_uuid_or_error.side_effect = lambda u: u
    handler.read_dict.side_effect = lambda u: records[u]
    handler.write_dict.side_effect = lambda u, d: records.__setitem__(u, dict(d))
    manager = MagicMock()
    manager.get_server.return_value = None
    manager.add_server.return_value = MagicMock(port=10001, served_digest="sha256:x")
    service = VmcpService(handler, manager)
    store = StoreAPI({"vmcp": service}, ACL_DISABLED)

    with patch(
        "skillberry_store.services.registry.get_service", return_value=skill_service
    ):
        assert store.start_vmcp("vm-1", env_id="e1") is True

    kwargs = manager.add_server.call_args.kwargs
    assert kwargs["tools"] == ["t-new"]
    assert kwargs["env_id"] == "e1"
    assert records["vm-1"]["served_uuid"] == head
    assert records["vm-1"]["follow_status"] == "ok"
