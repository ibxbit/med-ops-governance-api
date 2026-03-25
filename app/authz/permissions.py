from dataclasses import dataclass

from app.models.enums import RoleEnum


@dataclass(frozen=True)
class Permission:
    resource: str
    action: str


ROLE_PERMISSIONS: dict[RoleEnum, set[Permission]] = {
    RoleEnum.ADMINISTRATOR: {
        Permission("organization", "create"),
        Permission("organization", "update"),
        Permission("membership", "manage"),
        Permission("process", "create"),
        Permission("process", "read"),
        Permission("process", "approve"),
        Permission("audit", "read"),
        Permission("report", "read"),
    },
    RoleEnum.REVIEWER: {
        Permission("process", "read"),
        Permission("process", "review"),
        Permission("process", "approve"),
        Permission("evidence", "read"),
        Permission("report", "read"),
    },
    RoleEnum.GENERAL_USER: {
        Permission("process", "create"),
        Permission("process", "read_own"),
        Permission("evidence", "upload"),
    },
    RoleEnum.AUDITOR: {
        Permission("audit", "read"),
        Permission("process", "read"),
        Permission("report", "read"),
    },
}


def can(role: RoleEnum, resource: str, action: str) -> bool:
    return Permission(resource, action) in ROLE_PERMISSIONS.get(role, set())
