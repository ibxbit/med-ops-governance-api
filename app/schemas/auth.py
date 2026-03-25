from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field

from app.models.enums import RoleEnum


class RegisterRequest(BaseModel):
    username: str = Field(min_length=3, max_length=80)
    email: str
    password: str


class RegisterResponse(BaseModel):
    user_id: UUID
    username: str
    email: str


class LoginRequest(BaseModel):
    username: str
    password: str
    organization_id: UUID | None = None


class LoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in_seconds: int


class LogoutResponse(BaseModel):
    success: bool


class PasswordRecoveryRequest(BaseModel):
    username_or_email: str


class PasswordRecoveryVerifyRequest(BaseModel):
    token: str
    new_password: str


class OrganizationCreateRequest(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    code: str = Field(min_length=2, max_length=40)


class OrganizationJoinRequest(BaseModel):
    organization_code: str


class OrganizationResponse(BaseModel):
    id: UUID
    name: str
    code: str


class MembershipResponse(BaseModel):
    organization_id: UUID
    role: RoleEnum
    joined_at: datetime
