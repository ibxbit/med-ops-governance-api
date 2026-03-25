import hashlib
import logging
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.authz.permissions import ROLE_PERMISSIONS
from app.core.config import settings
from app.core.logging import log_event
from app.core.security import create_token, get_password_hash, validate_password_policy, verify_password
from app.models.auth import AuthToken, PasswordResetRequest
from app.models.enums import AccountStatusEnum, MembershipStatusEnum, RoleEnum, TokenTypeEnum
from app.models.organization import Organization
from app.models.user import User, UserOrganizationRole


LOCKOUT_WINDOW_MINUTES = 10
LOCKOUT_DURATION_MINUTES = 30
LOCKOUT_THRESHOLD = 5
logger = logging.getLogger(__name__)


class IdentityService:
    def __init__(self, db: Session):
        self.db = db

    def register(self, username: str, email: str, password: str) -> User:
        if not validate_password_policy(password):
            raise ValueError("Password must be at least 8 chars and contain letters and numbers")

        user = User(
            username=username,
            email=email,
            password_hash=get_password_hash(password),
            account_status=AccountStatusEnum.ACTIVE,
        )
        self.db.add(user)
        try:
            self.db.commit()
        except IntegrityError as exc:
            self.db.rollback()
            raise ValueError("Username or email already exists") from exc
        self.db.refresh(user)
        return user

    def login(self, username: str, password: str, organization_id: uuid.UUID | None = None) -> tuple[str, int]:
        user = self.db.scalar(select(User).where(User.username == username))
        if user is None:
            log_event(logger, "auth_login_failed", reason="user_not_found", username=username)
            raise ValueError("Invalid credentials")

        now = datetime.now(timezone.utc)

        if user.locked_until is not None and user.locked_until > now:
            log_event(logger, "auth_login_failed", reason="account_locked", user_id=str(user.id))
            raise ValueError(f"Account locked until {user.locked_until.isoformat()}")

        if user.account_status != AccountStatusEnum.ACTIVE:
            log_event(logger, "auth_login_failed", reason="account_inactive", user_id=str(user.id))
            raise ValueError("Account is not active")

        if not verify_password(password, user.password_hash):
            self._register_failed_login(user, now)
            self.db.commit()
            log_event(logger, "auth_login_failed", reason="invalid_password", user_id=str(user.id))
            raise ValueError("Invalid credentials")

        self._reset_failed_login(user)

        role: str | None = None
        if organization_id is not None:
            membership = self.db.scalar(
                select(UserOrganizationRole).where(
                    and_(
                        UserOrganizationRole.user_id == user.id,
                        UserOrganizationRole.organization_id == organization_id,
                        UserOrganizationRole.membership_status == MembershipStatusEnum.ACTIVE,
                    )
                )
            )
            if membership is None:
                raise ValueError("User has no active membership in target organization")
            role = membership.role.value

        token_jti = str(uuid.uuid4())
        token = create_token(
            subject=str(user.id),
            token_type=TokenTypeEnum.ACCESS.value,
            expires_minutes=settings.access_token_expire_minutes,
            extra={"organization_id": str(organization_id) if organization_id else None, "role": role, "jti": token_jti},
        )

        auth_token = AuthToken(
            user_id=user.id,
            token_type=TokenTypeEnum.ACCESS,
            jti=token_jti,
            revoked=False,
            expires_at=now + timedelta(minutes=settings.access_token_expire_minutes),
        )
        self.db.add(auth_token)
        self.db.commit()
        log_event(logger, "auth_login_success", user_id=str(user.id), organization_id=str(organization_id) if organization_id else None)
        return token, settings.access_token_expire_minutes * 60

    def logout(self, user_id: uuid.UUID) -> None:
        tokens = self.db.scalars(
            select(AuthToken).where(
                and_(
                    AuthToken.user_id == user_id,
                    AuthToken.token_type == TokenTypeEnum.ACCESS,
                    AuthToken.revoked.is_(False),
                )
            )
        ).all()
        for token in tokens:
            token.revoked = True
        self.db.commit()
        log_event(logger, "auth_logout", user_id=str(user_id), revoked_tokens=len(tokens))

    def request_password_recovery(self, username_or_email: str) -> str:
        user = self.db.scalar(
            select(User).where(or_(User.username == username_or_email, User.email == username_or_email))
        )
        if user is None:
            return "If account exists, recovery instructions are generated"

        raw_token = create_token(
            subject=str(user.id),
            token_type=TokenTypeEnum.PASSWORD_RESET.value,
            expires_minutes=settings.reset_token_expire_minutes,
        )
        token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
        reset_entry = PasswordResetRequest(
            user_id=user.id,
            token_hash=token_hash,
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=settings.reset_token_expire_minutes),
        )
        self.db.add(reset_entry)
        self.db.commit()
        return raw_token

    def verify_password_recovery(self, token: str, new_password: str) -> None:
        if not validate_password_policy(new_password):
            raise ValueError("Password must be at least 8 chars and contain letters and numbers")

        token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        now = datetime.now(timezone.utc)
        reset = self.db.scalar(
            select(PasswordResetRequest).where(
                and_(
                    PasswordResetRequest.token_hash == token_hash,
                    PasswordResetRequest.used_at.is_(None),
                    PasswordResetRequest.expires_at > now,
                )
            )
        )
        if reset is None:
            raise ValueError("Invalid or expired reset token")

        user = self.db.scalar(select(User).where(User.id == reset.user_id))
        if user is None:
            raise ValueError("User not found")

        user.password_hash = get_password_hash(new_password)
        reset.used_at = now
        self._reset_failed_login(user)
        self.db.commit()

    def create_organization(self, actor_user_id: uuid.UUID, name: str, code: str) -> Organization:
        org = Organization(name=name, code=code)
        self.db.add(org)
        self.db.flush()

        membership = UserOrganizationRole(
            user_id=actor_user_id,
            organization_id=org.id,
            role=RoleEnum.ADMINISTRATOR,
            membership_status=MembershipStatusEnum.ACTIVE,
        )
        self.db.add(membership)

        try:
            self.db.commit()
        except IntegrityError as exc:
            self.db.rollback()
            raise ValueError("Organization name or code already exists") from exc

        self.db.refresh(org)
        return org

    def join_organization(self, actor_user_id: uuid.UUID, organization_code: str) -> UserOrganizationRole:
        org = self.db.scalar(select(Organization).where(Organization.code == organization_code))
        if org is None:
            raise ValueError("Organization not found")

        membership = self.db.scalar(
            select(UserOrganizationRole).where(
                and_(
                    UserOrganizationRole.user_id == actor_user_id,
                    UserOrganizationRole.organization_id == org.id,
                )
            )
        )
        if membership is not None and membership.membership_status == MembershipStatusEnum.ACTIVE:
            return membership

        if membership is None:
            membership = UserOrganizationRole(
                user_id=actor_user_id,
                organization_id=org.id,
                role=RoleEnum.GENERAL_USER,
                membership_status=MembershipStatusEnum.ACTIVE,
            )
            self.db.add(membership)
        else:
            membership.membership_status = MembershipStatusEnum.ACTIVE

        self.db.commit()
        self.db.refresh(membership)
        return membership

    def role_permissions(self, role: RoleEnum) -> list[dict[str, str]]:
        return [{"resource": p.resource, "action": p.action} for p in sorted(ROLE_PERMISSIONS[role], key=lambda x: (x.resource, x.action))]

    @staticmethod
    def _register_failed_login(user: User, now: datetime) -> None:
        if user.first_failed_at is None or now - user.first_failed_at > timedelta(minutes=LOCKOUT_WINDOW_MINUTES):
            user.first_failed_at = now
            user.failed_login_attempts = 1
            user.locked_until = None
            return

        user.failed_login_attempts += 1
        if user.failed_login_attempts >= LOCKOUT_THRESHOLD:
            user.locked_until = now + timedelta(minutes=LOCKOUT_DURATION_MINUTES)
            user.account_status = AccountStatusEnum.LOCKED

    @staticmethod
    def _reset_failed_login(user: User) -> None:
        user.failed_login_attempts = 0
        user.first_failed_at = None
        user.locked_until = None
        if user.account_status == AccountStatusEnum.LOCKED:
            user.account_status = AccountStatusEnum.ACTIVE
