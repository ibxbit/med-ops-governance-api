from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.db.session import get_db
from app.schemas.auth import (
    LoginRequest,
    LoginResponse,
    LogoutResponse,
    PasswordRecoveryRequest,
    PasswordRecoveryVerifyRequest,
    RegisterRequest,
    RegisterResponse,
)
from app.services.identity_service import IdentityService

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/register", response_model=RegisterResponse, status_code=status.HTTP_201_CREATED)
def register(payload: RegisterRequest, db: Session = Depends(get_db)):
    service = IdentityService(db)
    try:
        user = service.register(payload.username, payload.email, payload.password)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    return RegisterResponse(user_id=user.id, username=user.username, email=user.email)


@router.post("/login", response_model=LoginResponse)
def login(payload: LoginRequest, db: Session = Depends(get_db)):
    service = IdentityService(db)
    try:
        token, expires = service.login(payload.username, payload.password, payload.organization_id)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return LoginResponse(access_token=token, expires_in_seconds=expires)


@router.post("/logout", response_model=LogoutResponse)
def logout(current_user=Depends(get_current_user), db: Session = Depends(get_db)):
    IdentityService(db).logout(current_user.id)
    return LogoutResponse(success=True)


@router.post("/password/recovery")
def request_password_recovery(payload: PasswordRecoveryRequest, db: Session = Depends(get_db)):
    token_or_message = IdentityService(db).request_password_recovery(payload.username_or_email)
    return {"message": "Recovery accepted", "recovery_token": token_or_message}


@router.post("/password/recovery/verify")
def verify_password_recovery(payload: PasswordRecoveryVerifyRequest, db: Session = Depends(get_db)):
    try:
        IdentityService(db).verify_password_recovery(payload.token, payload.new_password)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return {"success": True}
