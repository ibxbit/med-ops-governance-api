import os
import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

os.environ.setdefault("JWT_SECRET", "test-only-secret")

import app.models  # noqa: F401
from app.db.base import Base
from app.models.enums import AccountStatusEnum, QualityIssueTypeEnum
from app.models.governance import DataDictionary, DataLineage, DataSnapshot, DataVersion
from app.models.organization import Organization
from app.models.user import User
from app.services.governance_service import GovernanceService


def _create_session():
    engine = create_engine("sqlite+pysqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    session_local = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    return session_local()


def _seed_org_user(db):
    suffix = uuid.uuid4().hex[:8]
    org = Organization(name=f"Org-{suffix}", code=f"C{suffix[:6]}")
    user = User(
        username=f"user_{suffix}",
        email=f"user_{suffix}@local.test",
        password_hash="hashed",
        account_status=AccountStatusEnum.ACTIVE,
    )
    db.add(org)
    db.add(user)
    db.commit()
    db.refresh(org)
    db.refresh(user)
    return org, user


def test_rollback_to_version_creates_new_version_snapshot_and_lineage():
    db = _create_session()
    org, user = _seed_org_user(db)
    service = GovernanceService(db)

    target = DataVersion(
        organization_id=org.id,
        dataset="patients",
        version_number=1,
        based_on_version_id=None,
        source_batch_id=None,
        status="active",
        checksum_sha256=None,
        created_by=user.id,
    )
    db.add(target)
    db.commit()
    db.refresh(target)

    rolled = service.rollback_to_version(
        organization_id=org.id,
        actor_user_id=user.id,
        dataset="patients",
        target_version_id=target.id,
        reason="audit-rollback-test",
    )

    assert rolled.id != target.id
    assert rolled.based_on_version_id == target.id
    assert rolled.version_number == 2

    snapshot = db.scalar(select(DataSnapshot).where(DataSnapshot.version_id == rolled.id))
    assert snapshot is not None
    assert snapshot.dataset == "patients"

    lineage = db.scalar(select(DataLineage).where(DataLineage.to_version_id == rolled.id))
    assert lineage is not None
    assert lineage.from_version_id == target.id
    assert lineage.operation == "rollback"


def test_run_retry_tasks_retries_until_dead_after_max_attempts():
    task = SimpleNamespace(
        id=uuid.uuid4(),
        task_type="export_job",
        payload={"organization_id": str(uuid.uuid4()), "job_id": str(uuid.uuid4())},
        status="pending",
        max_retries=3,
        current_retry=0,
        next_retry_at=None,
        last_error_code=None,
        last_error_message=None,
    )

    db = MagicMock()
    db.execute.return_value.fetchall.return_value = [(task.id,)]
    db.scalars.return_value.all.return_value = [task]
    service = GovernanceService(db)
    service._execute_retry_task = MagicMock(side_effect=RuntimeError("boom"))

    first = service.run_retry_tasks(limit=10)
    assert first == 1
    assert task.status == "pending"
    assert task.current_retry == 1

    second = service.run_retry_tasks(limit=10)
    assert second == 1
    assert task.status == "pending"
    assert task.current_retry == 2

    third = service.run_retry_tasks(limit=10)
    assert third == 1
    assert task.status == "dead"
    assert task.current_retry == 3
    assert task.last_error_code == "E_RETRY_EXHAUSTED"


def test_upsert_dictionary_create_and_update():
    db = _create_session()
    org, user = _seed_org_user(db)
    service = GovernanceService(db)

    created = service.upsert_dictionary(
        organization_id=org.id,
        actor_user_id=user.id,
        dataset="patients",
        field_name="id_card",
        field_type="string",
        required=True,
        unique_key=True,
        min_value=None,
        max_value=None,
        allowed_values=[],
        coding_rule=None,
    )
    assert created.dataset == "patients"
    assert created.required is True

    updated = service.upsert_dictionary(
        organization_id=org.id,
        actor_user_id=user.id,
        dataset="patients",
        field_name="id_card",
        field_type="string",
        required=False,
        unique_key=False,
        min_value=1,
        max_value=10,
        allowed_values=["A", "B"],
        coding_rule="mask",
    )
    assert updated.id == created.id
    assert updated.required is False
    assert updated.unique_key is False
    assert updated.min_value == 1
    assert updated.max_value == 10
    assert updated.allowed_values == ["A", "B"]
    assert updated.coding_rule == "mask"

    total = len(db.scalars(select(DataDictionary)).all())
    assert total == 1


def test_validate_row_returns_expected_quality_issue_codes_and_types():
    service = GovernanceService(MagicMock())

    required_rule = SimpleNamespace(
        field_name="id_card",
        required=True,
        field_type="string",
        unique_key=False,
        min_value=None,
        max_value=None,
        allowed_values=[],
    )
    code, _ = service._validate_row({}, [required_rule], {})
    assert code == "E_IMPORT_MISSING_FIELD"
    assert service._issue_type_from_code(code) == QualityIssueTypeEnum.MISSING

    unique_rule = SimpleNamespace(
        field_name="patient_number",
        required=False,
        field_type="string",
        unique_key=True,
        min_value=None,
        max_value=None,
        allowed_values=[],
    )
    code, _ = service._validate_row(
        {"patient_number": "P-100"},
        [unique_rule],
        {"patient_number": {"P-100"}},
    )
    assert code == "E_IMPORT_DUPLICATE"
    assert service._issue_type_from_code(code) == QualityIssueTypeEnum.DUPLICATE

    bounds_rule = SimpleNamespace(
        field_name="age",
        required=False,
        field_type="int",
        unique_key=False,
        min_value=0,
        max_value=120,
        allowed_values=[],
    )
    code, _ = service._validate_row({"age": 200}, [bounds_rule], {})
    assert code == "E_IMPORT_OUT_OF_BOUNDS"
    assert service._issue_type_from_code(code) == QualityIssueTypeEnum.OUT_OF_BOUNDS
