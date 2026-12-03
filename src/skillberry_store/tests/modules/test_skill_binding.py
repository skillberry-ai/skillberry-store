"""Unit tests for the skill reference resolver (docs/update-channel.md §11.2).

The resolver tests use a real ``ObjectHandler`` in a temporary directory, so
that a name goes through the real ``name_cache`` HEAD lookup (R5) rather than a
mock that would only echo what the test told it.
"""

import uuid as uuidlib

import pytest

from skillberry_store.modules.object_handler import ObjectHandler
from skillberry_store.modules.skill_binding import (
    FOLLOW_STATUS_NOT_FOUND,
    FOLLOW_STATUS_OK,
    carry_over_state,
    is_following,
    merge_skill_reference,
    migrate_legacy_record,
    pinned_skill_uuid,
    record_served_state,
    resolve_binding,
)
from skillberry_store.services.exceptions import SkillReferenceConflictError
from skillberry_store.utils.utils import normalize_uuid

U1 = "11111111-1111-4111-8111-111111111111"
U2 = "22222222-2222-4222-8222-222222222222"


@pytest.fixture()
def skills(tmp_path):
    return ObjectHandler(str(tmp_path / "skills"), "skill")


def _create_version(handler: ObjectHandler, name: str) -> str:
    """Create a new version of ``name`` the way ``SkillsService.create`` does."""
    uuid = str(uuidlib.uuid4())
    data = {
        "uuid": uuid,
        "name": name,
        "parent": handler.get_cache_parent_for_head(uuid, name),
        "tool_uuids": [],
        "snippet_uuids": [],
    }
    handler.write_dict(uuid, data)
    handler.update_cache(uuid, new_name=name)
    return uuid


# ── merge_skill_reference ────────────────────────────────────────────


class TestMergeSkillReference:
    def test_create_with_canonical_field(self):
        assert merge_skill_reference({"skill_uuid_or_name": "pdf"}) == "pdf"

    def test_create_alias_is_the_reference(self):
        assert merge_skill_reference({"skill_uuid": "pdf"}) == "pdf"
        assert merge_skill_reference({"skill_uuid": U1}) == U1

    def test_create_uuid_is_normalized(self):
        assert merge_skill_reference({"skill_uuid_or_name": U1.upper()}) == U1

    def test_no_reference_is_accepted(self):
        assert merge_skill_reference({}) is None
        assert merge_skill_reference({"skill_uuid": None, "skill_uuid_or_name": ""}) is None

    def test_same_value_in_both_fields_is_not_a_conflict(self):
        assert (
            merge_skill_reference({"skill_uuid_or_name": U1, "skill_uuid": U1.upper()})
            == U1
        )

    def test_two_different_values_on_create_raise(self):
        with pytest.raises(SkillReferenceConflictError):
            merge_skill_reference({"skill_uuid_or_name": "pdf", "skill_uuid": U1})

    def test_conflict_error_is_a_value_error(self):
        assert issubclass(SkillReferenceConflictError, ValueError)

    def test_update_alias_equal_to_served_uuid_is_ignored(self):
        record = {"skill_uuid_or_name": "pdf", "served_uuid": U1, "skill_uuid": U1}
        # An old client GETs the follower and PUTs it back with skill_uuid.
        assert merge_skill_reference({"skill_uuid": U1}, record) == "pdf"

    def test_update_alias_equal_to_served_uuid_with_new_canonical(self):
        record = {"skill_uuid_or_name": "pdf", "served_uuid": U1, "skill_uuid": U1}
        assert (
            merge_skill_reference({"skill_uuid": U1, "skill_uuid_or_name": "docx"}, record)
            == "docx"
        )

    def test_update_other_alias_rebinds(self):
        record = {"skill_uuid_or_name": "pdf", "served_uuid": U1, "skill_uuid": U1}
        assert merge_skill_reference({"skill_uuid": U2}, record) == U2

    def test_update_conflict_after_dropping_unchanged_alias(self):
        record = {"skill_uuid_or_name": "pdf", "served_uuid": U1, "skill_uuid": U1}
        with pytest.raises(SkillReferenceConflictError):
            merge_skill_reference({"skill_uuid": U2, "skill_uuid_or_name": "docx"}, record)

    def test_update_without_reference_keeps_the_record_reference(self):
        record = {"skill_uuid_or_name": "pdf", "served_uuid": U1, "skill_uuid": U1}
        assert merge_skill_reference({}, record) == "pdf"

    def test_update_of_a_legacy_record_uses_skill_uuid_as_served(self):
        # A legacy record has no served_uuid; its skill_uuid is what it serves.
        record = {"skill_uuid": "pdf"}
        assert merge_skill_reference({"skill_uuid": "pdf"}, record) is None
        migrate_legacy_record(record)
        assert merge_skill_reference({"skill_uuid": "pdf"}, record) == "pdf"


# ── resolve_binding ──────────────────────────────────────────────────


class TestResolveBinding:
    def test_a_name_resolves_to_the_head(self, skills):
        v1 = _create_version(skills, "pdf")
        assert resolve_binding({"skill_uuid_or_name": "pdf"}, skills) == v1

    def test_a_name_resolves_to_the_new_head_after_a_second_create(self, skills):
        _create_version(skills, "pdf")
        v2 = _create_version(skills, "pdf")
        assert resolve_binding({"skill_uuid_or_name": "pdf"}, skills) == v2

    def test_a_uuid_resolves_to_itself(self, skills):
        v1 = _create_version(skills, "pdf")
        _create_version(skills, "pdf")
        assert resolve_binding({"skill_uuid_or_name": v1}, skills) == v1
        assert resolve_binding({"skill_uuid_or_name": v1.upper()}, skills) == v1

    def test_a_missing_uuid_resolves_to_none(self, skills):
        _create_version(skills, "pdf")
        assert resolve_binding({"skill_uuid_or_name": U1}, skills) is None

    def test_an_unknown_name_resolves_to_none(self, skills):
        assert resolve_binding({"skill_uuid_or_name": "nope"}, skills) is None

    def test_no_reference_resolves_to_none(self, skills):
        assert resolve_binding({}, skills) is None

    def test_an_unknown_name_logs_no_warning(self, skills, caplog):
        # resolve_to_uuid warns on every unresolved name; a follower whose skill
        # is gone would then warn on every reconcile.
        caplog.set_level("WARNING")
        resolve_binding({"skill_uuid_or_name": "nope"}, skills)
        assert not [r for r in caplog.records if r.levelname == "WARNING"]

    def test_agrees_with_resolve_to_uuid(self, skills):
        _create_version(skills, "pdf")
        v2 = _create_version(skills, "pdf")
        for ref in ("pdf", v2, v2.upper()):
            assert resolve_binding({"skill_uuid_or_name": ref}, skills) == (
                skills.resolve_to_uuid(ref)
            )


# ── is_following / pinned_skill_uuid ─────────────────────────────────


class TestIsFollowing:
    @pytest.mark.parametrize(
        "ref", ["pdf", "my-skill", "12345678", "not-a-uuid-at-all", U1, U1.upper()]
    )
    def test_uses_the_same_uuid_parse_as_resolve_to_uuid(self, ref):
        # resolve_to_uuid treats a value as a UUID exactly when normalize_uuid
        # accepts it; is_following must agree, or a reference could resolve as
        # a UUID while being treated as a follower.
        assert is_following({"skill_uuid_or_name": ref}) is (normalize_uuid(ref) is None)

    def test_no_reference_is_not_following(self):
        assert is_following({}) is False
        assert is_following({"skill_uuid_or_name": ""}) is False

    def test_pinned_skill_uuid(self):
        assert pinned_skill_uuid({"skill_uuid_or_name": U1.upper()}) == U1
        assert pinned_skill_uuid({"skill_uuid_or_name": "pdf"}) is None
        assert pinned_skill_uuid({}) is None


# ── migrate_legacy_record ────────────────────────────────────────────


class TestMigrateLegacyRecord:
    def test_a_uuid_becomes_a_pinned_reference(self):
        record = {"skill_uuid": U1.upper()}
        assert migrate_legacy_record(record) is True
        assert record["skill_uuid_or_name"] == U1
        assert not is_following(record)

    def test_a_name_becomes_a_follower(self):
        # D12: a name previously stored in vMCP's skill_uuid now follows it.
        record = {"skill_uuid": "pdf"}
        assert migrate_legacy_record(record) is True
        assert record["skill_uuid_or_name"] == "pdf"
        assert is_following(record)

    def test_a_current_record_is_left_alone(self):
        record = {"skill_uuid_or_name": "pdf", "skill_uuid": U1}
        assert migrate_legacy_record(record) is False
        assert record["skill_uuid_or_name"] == "pdf"

    def test_a_record_without_a_skill_is_left_alone(self):
        record = {"name": "x"}
        assert migrate_legacy_record(record) is False
        assert "skill_uuid_or_name" not in record


# ── record_served_state / carry_over_state ───────────────────────────


class TestServedState:
    def test_sets_state_and_keeps_skill_uuid_equal_to_served_uuid(self):
        record = {"skill_uuid_or_name": "pdf"}
        assert record_served_state(record, U1, "sha256:a", "t1") is True
        assert record["served_uuid"] == U1
        assert record["skill_uuid"] == U1
        assert record["served_digest"] == "sha256:a"
        assert record["served_at"] == "t1"
        assert record["follow_status"] == FOLLOW_STATUS_OK
        assert record["pending_uuid"] is None and record["pending_digest"] is None

    def test_served_at_moves_only_when_the_content_changes(self):
        record = {"skill_uuid_or_name": "pdf"}
        record_served_state(record, U1, "sha256:a", "t1")
        assert record_served_state(record, U1, "sha256:a", "t2") is False
        assert record["served_at"] == "t1"
        assert record_served_state(record, U1, "sha256:b", "t3") is True
        assert record["served_at"] == "t3"

    def test_a_missing_skill_is_skill_not_found(self):
        record = {"skill_uuid_or_name": "pdf"}
        record_served_state(record, None, "sha256:empty", "t1")
        assert record["follow_status"] == FOLLOW_STATUS_NOT_FOUND
        assert record["skill_uuid"] is None

    def test_no_reference_has_no_follow_status(self):
        record = {}
        record_served_state(record, None, "sha256:empty", "t1")
        assert record["follow_status"] is None

    def test_carry_over_state(self):
        existing = {"served_uuid": U1, "served_digest": "d", "follow_status": "ok"}
        data = {"name": "x"}
        carry_over_state(existing, data)
        assert data["served_uuid"] == U1
        assert data["served_digest"] == "d"
        assert data["follow_status"] == "ok"


# ── boot-time dependents (R8) ────────────────────────────────────────


def test_boot_registers_dependents_for_pinned_servers_only(tmp_path, monkeypatch):
    """``_bootstrap_dependency_managers`` rebuilds dependents from disk at boot.

    It used to key on ``skill_uuid``, which followers now carry too (the version
    they serve), so a restart would have re-blocked deleting a followed HEAD.
    """
    from skillberry_store.modules import object_handler as oh

    handlers = {
        t: ObjectHandler(str(tmp_path / t), t)
        for t in ("tool", "snippet", "skill", "vmcp", "vnfs")
    }
    head = _create_version(handlers["skill"], "pdf")
    servers = {
        "vmcp": [
            ("aaaaaaaa-0000-4000-8000-000000000001", {"skill_uuid_or_name": "pdf", "skill_uuid": head}),
            ("aaaaaaaa-0000-4000-8000-000000000002", {"skill_uuid_or_name": head, "skill_uuid": head}),
            ("aaaaaaaa-0000-4000-8000-000000000003", {"skill_uuid": "pdf"}),  # legacy name
            ("aaaaaaaa-0000-4000-8000-000000000004", {"skill_uuid": head.upper()}),  # legacy uuid
        ],
        "vnfs": [
            ("bbbbbbbb-0000-4000-8000-000000000001", {"skill_uuid_or_name": "pdf", "skill_uuid": head}),
            ("bbbbbbbb-0000-4000-8000-000000000002", {"skill_uuid_or_name": head, "skill_uuid": head}),
        ],
    }
    for kind, items in servers.items():
        for uuid, fields in items:
            handlers[kind].write_dict(uuid, {"uuid": uuid, "name": uuid[:4], **fields})
    monkeypatch.setattr(oh, "_object_handlers", handlers)

    oh._bootstrap_dependency_managers()

    assert handlers["skill"].dependency_manager.get_dependents(head) == sorted(
        [
            ("vmcp", "aaaaaaaa-0000-4000-8000-000000000002"),
            ("vmcp", "aaaaaaaa-0000-4000-8000-000000000004"),
            ("vnfs", "bbbbbbbb-0000-4000-8000-000000000002"),
        ]
    )
