import uuid
from datetime import datetime, timezone

import jwt
from fastapi import Depends, Header, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.security import decode_token
from app.db.session import get_db
from app.models.auth import AuthToken
from app.models.enums import MembershipStatusEnum, RoleEnum
from app.models.user import User, UserOrganizationRole


def get_current_user(authorization: str = Header(default=""), db: Session = Depends(get_db)) -> User:
    if not authorization.startswith("Bearer "):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail={"code": "AUTH_MISSING_TOKEN", "message": "Missing bearer token"})

    token = authorization.replace("Bearer ", "", 1)
    try:
        payload = decode_token(token)
    except jwt.PyJWTError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail={"code": "AUTH_INVALID_TOKEN", "message": "Invalid token"}) from exc

    user_id = payload.get("sub")
    jti = payload.get("jti")
    if user_id is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail={"code": "AUTH_INVALID_SUBJECT", "message": "Invalid token subject"})
    if jti is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail={"code": "AUTH_INVALID_TOKEN", "message": "Token missing jti"})

    token_row = db.scalar(select(AuthToken).where(AuthToken.jti == jti))
    if token_row is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail={"code": "AUTH_TOKEN_NOT_FOUND", "message": "Token session not found"})
    if token_row.revoked:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail={"code": "AUTH_TOKEN_REVOKED", "message": "Token has been revoked"})
    expires_at = token_row.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if expires_at <= datetime.now(timezone.utc):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail={"code": "AUTH_TOKEN_EXPIRED", "message": "Token expired"})

    user = db.scalar(select(User).where(User.id == uuid.UUID(user_id)))
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail={"code": "AUTH_USER_NOT_FOUND", "message": "User not found"})
    return user


def get_org_role(
    org_id: uuid.UUID,
    user: User,
    db: Session,
) -> RoleEnum:
    membership = db.scalar(
        select(UserOrganizationRole).where(
            (UserOrganizationRole.organization_id == org_id)
            & (UserOrganizationRole.user_id == user.id)
            & (UserOrganizationRole.membership_status == MembershipStatusEnum.ACTIVE)
        )
    )
    if membership is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="No active organization membership")
    return membership.role
