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
            logger.warning("Registration rejected due to password policy violation username=%s email=%s", username, email)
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
            logger.warning(
                "Registration failed because username or email already exists username=%s email=%s",
                username,
                email,
            )
            raise ValueError("Username or email already exists") from exc
        self.db.refresh(user)
        logger.info("Registered user successfully user_id=%s username=%s email=%s", user.id, username, email)
        return user

    def login(self, username: str, password: str, organization_id: uuid.UUID | None = None) -> tuple[str, int]:
        user = self.db.scalar(select(User).where(User.username == username))
        if user is None:
            logger.warning("Login failed because user was not found username=%s", username)
            log_event(logger, "auth_login_failed", reason="user_not_found", username=username)
            raise ValueError("Invalid credentials")

        now = datetime.now(timezone.utc)

        if user.locked_until is not None and user.locked_until > now:
            logger.warning(
                "Login rejected because account is locked user_id=%s locked_until=%s",
                user.id,
                user.locked_until,
            )
            log_event(logger, "auth_login_failed", reason="account_locked", user_id=str(user.id))
            raise ValueError(f"Account locked until {user.locked_until.isoformat()}")

        if user.account_status != AccountStatusEnum.ACTIVE:
            logger.warning("Login rejected because account is inactive user_id=%s status=%s", user.id, user.account_status.value)
            log_event(logger, "auth_login_failed", reason="account_inactive", user_id=str(user.id))
            raise ValueError("Account is not active")

        if not verify_password(password, user.password_hash):
            self._register_failed_login(user, now)
            self.db.commit()
            if user.account_status == AccountStatusEnum.LOCKED:
                logger.warning(
                    "User account locked after failed login attempts user_id=%s failed_attempts=%s locked_until=%s",
                    user.id,
                    user.failed_login_attempts,
                    user.locked_until,
                )
            else:
                logger.warning(
                    "Login failed due to invalid password user_id=%s failed_attempts=%s",
                    user.id,
                    user.failed_login_attempts,
                )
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
                logger.warning(
                    "Login rejected because user has no active membership user_id=%s organization_id=%s",
                    user.id,
                    organization_id,
                )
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
        logger.info(
            "User logged in successfully user_id=%s organization_id=%s role=%s expires_in_seconds=%s",
            user.id,
            organization_id,
            role,
            settings.access_token_expire_minutes * 60,
        )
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
        logger.info("User logged out user_id=%s revoked_tokens=%s", user_id, len(tokens))
        log_event(logger, "auth_logout", user_id=str(user_id), revoked_tokens=len(tokens))

    def request_password_recovery(self, username_or_email: str) -> None:
        user = self.db.scalar(
            select(User).where(or_(User.username == username_or_email, User.email == username_or_email))
        )
        if user is None:
            logger.info("Password recovery requested for unknown account identifier=%s", username_or_email)
            return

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
        logger.info("Password recovery token issued user_id=%s expires_in_minutes=%s", user.id, settings.reset_token_expire_minutes)
        logger.info("Password recovery token generated and stored for delivery user_id=%s", user.id)

    def verify_password_recovery(self, token: str, new_password: str) -> None:
        if not validate_password_policy(new_password):
            logger.warning("Password reset rejected due to password policy violation")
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
            logger.warning("Password reset failed due to invalid or expired token")
            raise ValueError("Invalid or expired reset token")

        user = self.db.scalar(select(User).where(User.id == reset.user_id))
        if user is None:
            logger.error("Password reset failed because linked user does not exist user_id=%s", reset.user_id)
            raise ValueError("User not found")

        user.password_hash = get_password_hash(new_password)
        reset.used_at = now
        self._reset_failed_login(user)
        self.db.commit()
        logger.info("Password reset completed user_id=%s", user.id)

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
            logger.warning(
                "Organization creation failed due to duplicate name/code actor_user_id=%s name=%s code=%s",
                actor_user_id,
                name,
                code,
            )
            raise ValueError("Organization name or code already exists") from exc

        self.db.refresh(org)
        logger.info("Organization created organization_id=%s actor_user_id=%s code=%s", org.id, actor_user_id, code)
        return org

    def join_organization(self, actor_user_id: uuid.UUID, organization_code: str) -> UserOrganizationRole:
        org = self.db.scalar(select(Organization).where(Organization.code == organization_code))
        if org is None:
            logger.warning(
                "Join organization failed because organization was not found actor_user_id=%s organization_code=%s",
                actor_user_id,
                organization_code,
            )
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
            logger.info(
                "Join organization skipped because membership is already active user_id=%s organization_id=%s role=%s",
                actor_user_id,
                org.id,
                membership.role.value,
            )
            return membership

        created_membership = membership is None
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
        logger.info(
            "Organization membership activated user_id=%s organization_id=%s role=%s created=%s",
            actor_user_id,
            org.id,
            membership.role.value,
            created_membership,
        )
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
