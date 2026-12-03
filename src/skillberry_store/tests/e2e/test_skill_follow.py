"""E2E tests for skill follow mode on vNFS and vMCP servers.

docs/update-channel.md §10–§12. A server's skill reference,
``skill_uuid_or_name``, is a name or a UUID: a name follows the name's latest
version (HEAD), a UUID pins that version.
"""

import uuid as uuidlib

import httpx
import pytest

BASE_URL = "http://localhost:8000"
TIMEOUT = 30.0


@pytest.fixture(scope="module", autouse=True)
def _own_port_range():
    """Auto-assign this module's server ports away from the fixed ones.

    Other e2e modules pin ports in 9000-11101. A server stopped here can leave
    its port in TIME_WAIT for a minute, and port checks bind without
    SO_REUSEADDR, so auto-assigning from the default start ports would make the
    next module's fixed ports unavailable. The managers read these variables
    on every allocation, so setting them here takes effect in the running store.
    """
    import os

    saved = {k: os.environ.get(k) for k in ("VNFS_SERVERS_START_PORT", "VMCP_SERVERS_START_PORT")}
    os.environ["VNFS_SERVERS_START_PORT"] = "12000"
    os.environ["VMCP_SERVERS_START_PORT"] = "12500"
    yield
    for key, value in saved.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


def _unique(prefix: str) -> str:
    return f"{prefix}_{uuidlib.uuid4().hex[:8]}"


async def _create_skill(client: httpx.AsyncClient, name: str, description: str) -> str:
    response = await client.post(
        f"{BASE_URL}/skills/", params={"name": name, "description": description}
    )
    assert response.status_code == 200, response.text
    return response.json()["uuid"]


async def _create_server(client: httpx.AsyncClient, kind: str, **params) -> httpx.Response:
    return await client.post(f"{BASE_URL}/{kind}_servers/", params=params)


async def _get_server(client: httpx.AsyncClient, kind: str, uuid: str) -> dict:
    response = await client.get(f"{BASE_URL}/{kind}_servers/{uuid}")
    assert response.status_code == 200, response.text
    return response.json()


async def _delete_server(client: httpx.AsyncClient, kind: str, uuid: str) -> None:
    await client.delete(f"{BASE_URL}/{kind}_servers/{uuid}")


async def _webdav_skill_md(client: httpx.AsyncClient, port: int, skill_name: str) -> str:
    response = await client.get(f"http://localhost:{port}/{skill_name}/SKILL.md")
    assert response.status_code == 200, (
        f"SKILL.md not served over WebDAV: {response.status_code} {response.text[:200]}"
    )
    return response.text


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["vnfs", "vmcp"])
async def test_create_with_a_name_follows_the_head(run_sbs, kind):
    name = _unique("follow_skill")
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        await _create_skill(client, name, "Version one")
        head = await _create_skill(client, name, "Version two")
        response = await _create_server(
            client, kind, name=_unique(f"{kind}_follower"), skill_uuid_or_name=name
        )
        assert response.status_code == 200, response.text
        created = response.json()
        try:
            assert created["served_uuid"] == head
            assert created["follow_status"] == "ok"
            assert created["skill_uuid_or_name"] == name
            server = await _get_server(client, kind, created["uuid"])
            assert server["skill_uuid_or_name"] == name
            assert server["served_uuid"] == head
            # skill_uuid keeps meaning "the version this server serves".
            assert server["skill_uuid"] == head
            assert server["follow_status"] == "ok"
            assert server["update_policy"] == "auto"
            assert server["served_digest"].startswith("sha256:")
            if kind == "vnfs":
                # The export is the skill, not an empty tree (§11.2.1).
                skill_md = await _webdav_skill_md(client, created["port"], name)
                assert "Version two" in skill_md
        finally:
            await _delete_server(client, kind, created["uuid"])


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["vnfs", "vmcp"])
async def test_create_with_a_uuid_pins_that_version(run_sbs, kind):
    name = _unique("pin_skill")
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        v1 = await _create_skill(client, name, "Version one")
        await _create_skill(client, name, "Version two")
        response = await _create_server(
            client, kind, name=_unique(f"{kind}_pinned"), skill_uuid_or_name=v1
        )
        assert response.status_code == 200, response.text
        created = response.json()
        try:
            server = await _get_server(client, kind, created["uuid"])
            assert server["skill_uuid_or_name"] == v1
            assert server["served_uuid"] == server["skill_uuid"] == v1
            if kind == "vnfs":
                skill_md = await _webdav_skill_md(client, created["port"], name)
                assert "Version one" in skill_md
        finally:
            await _delete_server(client, kind, created["uuid"])


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["vnfs", "vmcp"])
async def test_the_deprecated_skill_uuid_with_a_name_follows(run_sbs, kind):
    name = _unique("alias_skill")
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        head = await _create_skill(client, name, "Only version")
        response = await _create_server(
            client, kind, name=_unique(f"{kind}_alias"), skill_uuid=name
        )
        assert response.status_code == 200, response.text
        created = response.json()
        try:
            server = await _get_server(client, kind, created["uuid"])
            assert server["skill_uuid_or_name"] == name
            assert server["served_uuid"] == head
            assert server["follow_status"] == "ok"
        finally:
            await _delete_server(client, kind, created["uuid"])


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["vnfs", "vmcp"])
async def test_conflicting_references_are_400_and_unknown_is_404(run_sbs, kind):
    name = _unique("conflict_skill")
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        other = await _create_skill(client, _unique("other_skill"), "Other")
        await _create_skill(client, name, "Mine")
        response = await _create_server(
            client,
            kind,
            name=_unique(f"{kind}_conflict"),
            skill_uuid_or_name=name,
            skill_uuid=other,
        )
        assert response.status_code == 400, response.text
        for reference in (_unique("no_such_skill"), str(uuidlib.uuid4())):
            response = await _create_server(
                client, kind, name=_unique(f"{kind}_unknown"), skill_uuid_or_name=reference
            )
            assert response.status_code == 404, response.text


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["vnfs", "vmcp"])
async def test_an_old_client_round_trip_keeps_a_follower_following(run_sbs, kind):
    name = _unique("roundtrip_skill")
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        await _create_skill(client, name, "Version one")
        server_name = _unique(f"{kind}_roundtrip")
        response = await _create_server(
            client, kind, name=server_name, skill_uuid_or_name=name
        )
        assert response.status_code == 200, response.text
        uuid = response.json()["uuid"]
        try:
            server = await _get_server(client, kind, uuid)
            # Exactly the fields today's GUI sends on update (services/api.ts):
            # it knows nothing of skill_uuid_or_name or update_policy.
            params = {
                "description": "edited by an old client",
                "state": server["state"],
                "port": server["port"],
                "skill_uuid": server["skill_uuid"],
            }
            if kind == "vnfs":
                params["protocol"] = server["protocol"]
            response = await client.put(f"{BASE_URL}/{kind}_servers/{uuid}", params=params)
            assert response.status_code == 200, response.text
            server = await _get_server(client, kind, uuid)
            assert server["skill_uuid_or_name"] == name, "the follower was pinned"
            assert server["description"] == "edited by an old client"
            # The GUI sends no name either; the update keeps it.
            assert server["name"] == server_name
            # Still a follower: an update restarts the server, which then serves
            # the new HEAD.
            head = await _create_skill(client, name, "Version two")
            response = await client.put(
                f"{BASE_URL}/{kind}_servers/{uuid}", params={"description": "again"}
            )
            assert response.status_code == 200, response.text
            server = await _get_server(client, kind, uuid)
            assert server["skill_uuid_or_name"] == name
            assert server["served_uuid"] == head
        finally:
            await _delete_server(client, kind, uuid)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["vnfs", "vmcp"])
async def test_deleting_a_followed_head_is_allowed_but_a_pinned_skill_is_protected(
    run_sbs, kind
):
    followed = _unique("followed_skill")
    pinned_name = _unique("pinned_skill")
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        await _create_skill(client, followed, "Version one")
        followed_head = await _create_skill(client, followed, "Version two")
        pinned_uuid = await _create_skill(client, pinned_name, "Pinned")
        follower = (
            await _create_server(
                client, kind, name=_unique(f"{kind}_f"), skill_uuid_or_name=followed
            )
        ).json()
        pinned = (
            await _create_server(
                client, kind, name=_unique(f"{kind}_p"), skill_uuid_or_name=pinned_uuid
            )
        ).json()
        try:
            # A follower registers no dependent (R8), so a rollback by deleting
            # the HEAD is not blocked.
            response = await client.delete(f"{BASE_URL}/skills/{followed_head}")
            assert response.status_code == 200, response.text
            # A pinned server still protects the version it pins.
            response = await client.delete(f"{BASE_URL}/skills/{pinned_uuid}")
            assert response.status_code == 409, response.text
        finally:
            await _delete_server(client, kind, follower["uuid"])
            await _delete_server(client, kind, pinned["uuid"])
