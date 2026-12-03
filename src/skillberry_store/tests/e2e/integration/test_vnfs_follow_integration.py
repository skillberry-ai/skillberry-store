"""SDK-level e2e test for skill follow mode (docs/update-channel.md §12, stage 8).

Drives the regenerated Python SDK: a vNFS server created with a skill *name*
follows that skill, and the notify policy waits for ``apply_vnfs_server_update``.
"""

import os
import time
import uuid as uuidlib

import pytest
from skillberry_store_sdk.api.vnfs_servers_api import VnfsServersApi
from skillberry_store_sdk.models.update_policy import UpdatePolicy


@pytest.fixture(scope="module", autouse=True)
def _own_port_range():
    """Auto-assign ports away from the fixed ones other e2e modules use."""
    saved = os.environ.get("VNFS_SERVERS_START_PORT")
    os.environ["VNFS_SERVERS_START_PORT"] = "12800"
    yield
    if saved is None:
        os.environ.pop("VNFS_SERVERS_START_PORT", None)
    else:
        os.environ["VNFS_SERVERS_START_PORT"] = saved


@pytest.fixture(scope="module")
def vnfs_api(api_client):
    return VnfsServersApi(api_client=api_client)


def _eventually(check, timeout=10.0, interval=0.2):
    deadline = time.monotonic() + timeout
    while True:
        try:
            return check()
        except AssertionError:
            if time.monotonic() > deadline:
                raise
            time.sleep(interval)


@pytest.mark.integration
def test_a_vnfs_created_through_the_sdk_follows_its_skill(run_sbs, skills_api, vnfs_api):
    name = f"sdk_follow_{uuidlib.uuid4().hex[:8]}"
    skills_api.create_skill(name=name, description="Version one")
    v2 = skills_api.create_skill(name=name, description="Version two")["uuid"]

    created = vnfs_api.create_vnfs_server(
        name=f"{name}_server", skill_uuid_or_name=name, protocol="webdav"
    )
    try:
        assert created["skill_uuid_or_name"] == name
        assert created["served_uuid"] == v2
        assert created["follow_status"] == "ok"
        server = vnfs_api.get_vnfs_server(created["uuid"])
        assert server["update_policy"] == "auto"
        assert server["skill_uuid"] == v2
        # Nothing is pending for an auto follower.
        result = vnfs_api.apply_vnfs_server_update(created["uuid"])
        assert result["applied"] is False
        assert result["served_uuid"] == v2
    finally:
        vnfs_api.delete_vnfs_server(created["uuid"])


@pytest.mark.integration
def test_a_notify_follower_waits_for_apply_through_the_sdk(run_sbs, skills_api, vnfs_api):
    name = f"sdk_notify_{uuidlib.uuid4().hex[:8]}"
    v1 = skills_api.create_skill(name=name, description="Version one")["uuid"]
    created = vnfs_api.create_vnfs_server(
        name=f"{name}_server", skill_uuid_or_name=name, update_policy=UpdatePolicy.NOTIFY
    )
    try:
        v2 = skills_api.create_skill(name=name, description="Version two")["uuid"]

        def pending():
            server = vnfs_api.get_vnfs_server(created["uuid"])
            assert server["pending_uuid"] == v2, server["pending_uuid"]
            return server

        server = _eventually(pending)
        assert server["served_uuid"] == v1
        result = vnfs_api.apply_vnfs_server_update(created["uuid"])
        assert result["applied"] is True
        assert result["served_uuid"] == v2
        assert vnfs_api.get_vnfs_server(created["uuid"])["pending_uuid"] is None
    finally:
        vnfs_api.delete_vnfs_server(created["uuid"])
