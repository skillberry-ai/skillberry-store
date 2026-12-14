"""The skill-reference request fields on the vNFS and vMCP schemas (§11.1)."""

import pytest
from pydantic import ValidationError

from skillberry_store.modules.skill_binding import STATE_FIELDS
from skillberry_store.schemas.skill_binding import UpdatePolicy
from skillberry_store.schemas.vmcp_schema import VmcpSchema
from skillberry_store.schemas.vnfs_schema import VnfsSchema

SCHEMAS = [VnfsSchema, VmcpSchema]
U1 = "11111111-1111-4111-8111-111111111111"


@pytest.mark.parametrize("schema", SCHEMAS)
def test_accepts_skill_uuid_or_name(schema):
    assert schema(name="s", skill_uuid_or_name="pdf").skill_uuid_or_name == "pdf"
    assert schema(name="s", skill_uuid_or_name=U1).skill_uuid_or_name == U1


@pytest.mark.parametrize("schema", SCHEMAS)
def test_keeps_skill_uuid_as_an_alias(schema):
    assert schema(name="s", skill_uuid=U1).skill_uuid == U1


@pytest.mark.parametrize("schema", SCHEMAS)
def test_accepts_both_policies(schema):
    assert schema(name="s", update_policy="auto").update_policy == UpdatePolicy.AUTO
    assert schema(name="s", update_policy="notify").update_policy == UpdatePolicy.NOTIFY


@pytest.mark.parametrize("schema", SCHEMAS)
def test_policy_is_unset_by_default(schema):
    # Unset, not "auto": an update that omits the policy keeps the stored one,
    # so an old client's read-modify-write cannot reset "notify" to "auto".
    # The service applies "auto" on create.
    assert schema(name="s").update_policy is None


@pytest.mark.parametrize("schema", SCHEMAS)
@pytest.mark.parametrize("policy", ["pinned", "manual", "AUTO", ""])
def test_rejects_an_unknown_policy(schema, policy):
    with pytest.raises(ValidationError):
        schema(name="s", update_policy=policy)


@pytest.mark.parametrize("schema", SCHEMAS)
def test_survives_from_dict(schema):
    obj = schema.from_dict(
        {
            "name": "s",
            "skill_uuid_or_name": "pdf",
            "skill_uuid": U1,
            "update_policy": "notify",
        }
    )
    assert obj.skill_uuid_or_name == "pdf"
    assert obj.skill_uuid == U1
    assert obj.update_policy == UpdatePolicy.NOTIFY


@pytest.mark.parametrize("schema", SCHEMAS)
def test_policy_serializes_as_a_plain_string(schema):
    import json

    dumped = schema(name="s", update_policy="notify").to_dict()
    assert json.loads(json.dumps(dumped))["update_policy"] == "notify"


@pytest.mark.parametrize("schema", SCHEMAS)
def test_stored_state_is_not_a_schema_field(schema):
    # A client must not be able to set the stored state through the query
    # parameters, and from_dict (which keeps only model_fields) drops it.
    # Services must therefore never pass a stored record through from_dict.
    for field in STATE_FIELDS:
        assert field not in schema.model_fields
    record = {"name": "s", "skill_uuid_or_name": "pdf"}
    record.update({f: "x" for f in STATE_FIELDS})
    dumped = schema.from_dict(record).to_dict()
    for field in STATE_FIELDS:
        assert field not in dumped
