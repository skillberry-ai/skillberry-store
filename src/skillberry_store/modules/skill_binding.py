"""Resolve the skill a vNFS or vMCP server serves (docs/update-channel.md §11.2).

A server's skill reference, ``skill_uuid_or_name``, is a name or a UUID, like
every other reference in SBS (R0). Its form decides the binding (R1):

- a UUID pins that version;
- a name follows the name's current HEAD.

This module lives in ``modules/`` rather than ``services/`` because the server
managers use it while loading servers, and they are constructed before the
service registry exists. It therefore talks to object handlers only.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from skillberry_store.services.exceptions import SkillReferenceConflictError
from skillberry_store.utils.utils import normalize_uuid

logger = logging.getLogger(__name__)

FOLLOW_STATUS_OK = "ok"
FOLLOW_STATUS_NOT_FOUND = "skill_not_found"

# Written by the services and managers only; deliberately not schema fields,
# so a client cannot set them through the query-parameter schema (§11.1).
STATE_FIELDS = (
    "served_uuid",
    "served_digest",
    "served_at",
    "pending_uuid",
    "pending_digest",
    "follow_status",
)


def _clean(value: Any) -> Optional[str]:
    """``None`` for an absent or blank reference, else the stripped string."""
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _canonical(ref: Optional[str]) -> Optional[str]:
    """The stored form of a reference: the normalized UUID, or the name as given."""
    if ref is None:
        return None
    return normalize_uuid(ref) or ref


def skill_reference(record: Dict[str, Any]) -> Optional[str]:
    """The record's skill reference, or ``None`` when it has none."""
    return _clean(record.get("skill_uuid_or_name"))


def is_following(record: Dict[str, Any]) -> bool:
    """A name reference follows; a UUID reference is pinned (R1).

    Uses the same parse as ``ObjectHandler.resolve_to_uuid``: a value that
    parses as a UUID is that UUID, anything else is a name.
    """
    ref = skill_reference(record)
    return bool(ref) and normalize_uuid(ref) is None


def pinned_skill_uuid(record: Dict[str, Any]) -> Optional[str]:
    """The UUID a pinned server depends on, or ``None`` for a follower (R8).

    A pinned server registers a dependent on its skill so the version it pins
    cannot be deleted while it is served. A follower registers none, so
    versions of its line can be deleted freely and R4 handles the deletion.
    """
    ref = skill_reference(record)
    if not ref:
        return None
    return normalize_uuid(ref)


def resolve_binding(record: Dict[str, Any], skills_handler) -> Optional[str]:
    """The skill UUID this server should serve now, or ``None``.

    The two lookups are exactly what ``ObjectHandler.resolve_to_uuid`` does
    (R0, R5). They are inlined only because ``resolve_to_uuid`` logs a WARNING
    for every unresolved name, and a follower whose skill is missing would
    otherwise log one on every reconcile.
    """
    ref = skill_reference(record)
    if not ref:
        return None
    uuid = normalize_uuid(ref)
    if uuid is None:
        head = skills_handler.name_to_uuid(ref)
        uuid = normalize_uuid(head) if head else None
    if uuid and skills_handler.object_exists(uuid):
        return uuid
    return None


def merge_skill_reference(
    request: Dict[str, Any], record: Optional[Dict[str, Any]] = None
) -> Optional[str]:
    """Return the effective ``skill_uuid_or_name`` for a create or an update.

    ``request`` carries the canonical ``skill_uuid_or_name`` and, possibly, the
    deprecated alias ``skill_uuid``. ``record`` is the stored record on update,
    and ``None`` on create (§11.1):

    - On **create**, ``skill_uuid`` is always the alias.
    - On **update**, a ``skill_uuid`` equal to the version the record serves
      counts as "unchanged" and is ignored. A client that GETs a record and
      PUTs it back, knowing nothing of ``skill_uuid_or_name``, must not turn a
      follower into a pinned server. Any other ``skill_uuid`` is the alias.
    - If both fields remain and differ, raise
      :class:`SkillReferenceConflictError` (a 400 at the API).
    - On update, a request with no reference keeps the record's reference.

    Returns:
        The reference in its stored form (a normalized UUID, or the name), or
        ``None`` when the server has no skill.
    """
    ref = _clean(request.get("skill_uuid_or_name"))
    alias = _clean(request.get("skill_uuid"))

    if record is not None and alias is not None:
        served = _clean(record.get("served_uuid")) or _clean(record.get("skill_uuid"))
        if served is not None and _canonical(alias) == _canonical(served):
            alias = None

    if ref is not None and alias is not None and _canonical(ref) != _canonical(alias):
        raise SkillReferenceConflictError(
            f"Conflicting skill references: skill_uuid_or_name={ref!r} and the "
            f"deprecated alias skill_uuid={alias!r}. Send only skill_uuid_or_name."
        )

    effective = ref if ref is not None else alias
    if effective is None and record is not None:
        effective = skill_reference(record)
    return _canonical(effective)


def migrate_legacy_record(record: Dict[str, Any]) -> bool:
    """Give a record written before this feature a ``skill_uuid_or_name``.

    A legacy record has only ``skill_uuid``. It becomes the reference, with the
    usual parsing, so a vMCP record holding a name in ``skill_uuid`` becomes a
    follower, which is what a name means under R1 (D12). Mutates ``record``.

    Returns:
        ``True`` if the record was changed.
    """
    if skill_reference(record) is not None:
        return False
    legacy = _clean(record.get("skill_uuid"))
    if legacy is None:
        return False
    record["skill_uuid_or_name"] = _canonical(legacy)
    return True


def record_served_state(
    record: Dict[str, Any],
    served_uuid: Optional[str],
    served_digest: Optional[str],
    now: str,
) -> bool:
    """Write the served state into ``record`` after an apply (§11.1, R7).

    ``skill_uuid`` is kept equal to ``served_uuid``: it means "the version this
    server serves" to every existing reader. ``served_at`` moves only when the
    served content actually changed. Pending fields are cleared, because an
    apply supersedes whatever was pending.

    Returns:
        ``True`` if anything in ``record`` changed.
    """
    before = {k: record.get(k) for k in (*STATE_FIELDS, "skill_uuid")}
    has_ref = skill_reference(record) is not None
    if (served_uuid, served_digest) != (
        record.get("served_uuid"),
        record.get("served_digest"),
    ) or not record.get("served_at"):
        record["served_at"] = now
    record["served_uuid"] = served_uuid
    record["served_digest"] = served_digest
    record["skill_uuid"] = served_uuid
    record["pending_uuid"] = None
    record["pending_digest"] = None
    if not has_ref:
        record["follow_status"] = None
    elif served_uuid is None:
        record["follow_status"] = FOLLOW_STATUS_NOT_FOUND
    else:
        record["follow_status"] = FOLLOW_STATUS_OK
    after = {k: record.get(k) for k in (*STATE_FIELDS, "skill_uuid")}
    return before != after


def carry_over_state(existing: Dict[str, Any], data: Dict[str, Any]) -> None:
    """Copy the stored state of ``existing`` into ``data`` (an update payload).

    ``update`` passes the whole request to ``write_dict``, and the stored state
    is not part of the request schema, so it would otherwise be dropped.
    """
    for key in STATE_FIELDS:
        if key in existing and key not in data:
            data[key] = existing[key]


def update_policy(record: Dict[str, Any]) -> str:
    """The record's update policy as a plain string (``auto`` by default)."""
    value = record.get("update_policy")
    value = getattr(value, "value", value)
    return value or "auto"


def restart_served_uuid(record: Dict[str, Any], skills_handler) -> Optional[str]:
    """The skill version a (re)started server should build from (§11.5).

    - Under ``auto``, or when the record has no ``served_uuid``: the target.
    - Under ``notify``: the version already served, if it still exists, so a
      restart never applies a pending change silently (R7). The caller then
      records any difference from the target as pending.
    - A reference that resolves to nothing serves nothing, whatever the policy
      (R4); a served version that no longer exists moves on at once.
    """
    target = resolve_binding(record, skills_handler)
    if target is None:
        return None
    if update_policy(record) == "notify":
        served = record.get("served_uuid")
        if served and skills_handler.object_exists(served):
            return served
    return target


def record_restart_state(
    record: Dict[str, Any],
    built_uuid: Optional[str],
    built_digest: Optional[str],
    target: Optional[str],
    target_digest: Optional[str],
    now: str,
) -> bool:
    """Write the state of a (re)started server: what it serves, what is pending.

    ``built_*`` is what the server now serves, ``target*`` what its reference
    resolves to now. They differ only under ``notify``, where the difference is
    recorded as pending rather than applied.

    Logs the in-place-edit limitation (L2): if the served version was edited
    in place while the server was down, its old bytes no longer exist, so the
    server serves the current ones and ``served_digest`` moves.

    Returns:
        ``True`` if anything in ``record`` changed.
    """
    previous_uuid = record.get("served_uuid")
    previous_digest = record.get("served_digest")
    before = {k: record.get(k) for k in (*STATE_FIELDS, "skill_uuid")}
    if (
        update_policy(record) == "notify"
        and built_uuid is not None
        and built_uuid == previous_uuid
        and previous_digest
        and built_digest != previous_digest
    ):
        logger.warning(
            f"Skill version {built_uuid} served by '{record.get('name')}' was "
            "edited in place while it was not running; its previous content no "
            "longer exists, so the current content is served "
            "(docs/update-channel.md §11.11 L2)"
        )
    record_served_state(record, built_uuid, built_digest, now)
    if (target, target_digest) != (built_uuid, built_digest):
        record["pending_uuid"] = target
        record["pending_digest"] = target_digest
    after = {k: record.get(k) for k in (*STATE_FIELDS, "skill_uuid")}
    return before != after
