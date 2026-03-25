from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.db.session import get_db
from app.schemas.auth import (
    MembershipResponse,
    OrganizationCreateRequest,
    OrganizationJoinRequest,
    OrganizationResponse,
)
from app.services.identity_service import IdentityService

router = APIRouter(prefix="/organizations", tags=["organizations"])


@router.post("", response_model=OrganizationResponse, status_code=status.HTTP_201_CREATED)
def create_org(payload: OrganizationCreateRequest, current_user=Depends(get_current_user), db: Session = Depends(get_db)):
    try:
        org = IdentityService(db).create_organization(current_user.id, payload.name, payload.code)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return OrganizationResponse(id=org.id, name=org.name, code=org.code)


@router.post("/join", response_model=MembershipResponse)
def join_org(payload: OrganizationJoinRequest, current_user=Depends(get_current_user), db: Session = Depends(get_db)):
    try:
        membership = IdentityService(db).join_organization(current_user.id, payload.organization_code)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return MembershipResponse(
        organization_id=membership.organization_id,
        role=membership.role,
        joined_at=membership.created_at,
    )
