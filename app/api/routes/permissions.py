import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, get_org_role
from app.authz.permissions import ROLE_PERMISSIONS
from app.db.session import get_db
router = APIRouter(prefix="/permissions", tags=["permissions"])


@router.get("/me")
def my_permissions(
    organization_id: uuid.UUID = Query(...),
    current_user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    role = get_org_role(organization_id, current_user, db)
    perms = sorted(ROLE_PERMISSIONS[role], key=lambda x: (x.resource, x.action))
    return {
        "organization_id": organization_id,
        "role": role.value,
        "permissions": [{"resource": p.resource, "action": p.action} for p in perms],
    }


@router.get("/matrix")
def permission_matrix(current_user=Depends(get_current_user), db: Session = Depends(get_db)):
    _ = (current_user, db)
    result = {
        role.value: [{"resource": p.resource, "action": p.action} for p in sorted(perms, key=lambda x: (x.resource, x.action))]
        for role, perms in ROLE_PERMISSIONS.items()
    }
    return result
