import os
import uuid

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

os.environ.setdefault("JWT_SECRET", "test-only-secret")

import app.models  # noqa: F401
from app.db.base import Base
from app.models.enums import AccountStatusEnum
from app.models.user import User
from app.services.identity_service import IdentityService


def _create_session():
    engine = create_engine("sqlite+pysqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    session_local = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    return session_local()


def test_account_lockout_after_five_failed_attempts_and_locked_login_rejected():
    db = _create_session()
    service = IdentityService(db)

    username = f"lock_user_{uuid.uuid4().hex[:8]}"
    email = f"{username}@local.test"
    password = "abc12345"
    user = service.register(username=username, email=email, password=password)

    for _ in range(5):
        try:
            service.login(username=username, password="wrong-password-1", organization_id=None)
        except ValueError:
            pass

    reloaded = db.scalar(select(User).where(User.id == user.id))
    assert reloaded is not None
    assert reloaded.account_status == AccountStatusEnum.LOCKED
    assert reloaded.locked_until is not None

    try:
        service.login(username=username, password=password, organization_id=None)
        assert False, "Expected locked account login to fail"
    except ValueError as exc:
        assert "Account locked until" in str(exc)
