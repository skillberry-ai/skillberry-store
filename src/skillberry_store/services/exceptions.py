"""Service-layer exception types shared across services."""


class ObjectAlreadyExistsError(ValueError):
    """Raised when an object with the given identifier already exists.

    Subclasses ``ValueError`` so legacy callers that catch ``ValueError`` for
    duplicate-object detection continue to work.
    """


class PortConflictError(ValueError):
    """Raised when a runtime server cannot bind because the requested port
    (or the auto-allocated port) is already in use or otherwise unavailable.

    Subclasses ``ValueError`` so legacy callers that catch ``ValueError`` for
    creation failures continue to work.
    """


class SkillReferenceConflictError(ValueError):
    """Raised when a vNFS or vMCP request names two different skills.

    A request may carry the canonical ``skill_uuid_or_name`` and its deprecated
    alias ``skill_uuid``. After an "unchanged" ``skill_uuid`` has been dropped on
    update, two different remaining values are a conflict, answered with 400
    (docs/update-channel.md §11.1, D13).

    Subclasses ``ValueError`` like the other service errors; API handlers must
    catch it before their generic ``ValueError`` branch.
    """


class ObjectInUseError(ValueError):
    """Raised when an object cannot be deleted because other objects depend on it.

    Subclasses ``ValueError`` so legacy callers that catch ``ValueError`` continue to work.
    """

    def __init__(self, object_type: str, object_uuid: str, dependents: list):
        self.object_type = object_type
        self.object_uuid = object_uuid
        self.dependents = dependents
        super().__init__(str(self))

    def __str__(self) -> str:
        dep_str = ", ".join(f"{t} {u}" for t, u in self.dependents)
        return (
            f"{self.object_type} {self.object_uuid} cannot be deleted because the "
            f"following objects depend on it: {dep_str}"
        )
