import uuid
from datetime import datetime

from sqlalchemy import (
    JSON,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.models.enums import (
    NodeTypeEnum,
    ProcessInstanceStatusEnum,
    ProcessTypeEnum,
    SignPolicyEnum,
    TaskStatusEnum,
)


class ProcessDefinition(Base):
    __tablename__ = "process_definitions"
    __table_args__ = (
        UniqueConstraint("organization_id", "process_type", "version", name="uq_proc_def_org_type_ver"),
        Index("idx_proc_def_org_type_active", "organization_id", "process_type", "is_active"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("organizations.id"), nullable=False)
    process_type: Mapped[ProcessTypeEnum] = mapped_column(Enum(ProcessTypeEnum, name="process_type_enum"), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    is_active: Mapped[bool] = mapped_column(nullable=False, default=True)
    sla_hours: Mapped[int] = mapped_column(Integer, nullable=False, default=48)
    definition_json: Mapped[dict] = mapped_column(JSON, nullable=False)
    created_by: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class ProcessNode(Base):
    __tablename__ = "process_nodes"
    __table_args__ = (
        UniqueConstraint("process_definition_id", "node_key", name="uq_proc_node_key"),
        Index("idx_proc_node_def", "process_definition_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    process_definition_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("process_definitions.id"), nullable=False
    )
    node_key: Mapped[str] = mapped_column(String(80), nullable=False)
    node_type: Mapped[NodeTypeEnum] = mapped_column(Enum(NodeTypeEnum, name="node_type_enum"), nullable=False)
    display_name: Mapped[str] = mapped_column(String(120), nullable=False)
    approver_rule: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    sign_policy: Mapped[SignPolicyEnum | None] = mapped_column(Enum(SignPolicyEnum, name="sign_policy_enum"), nullable=True)
    timeout_hours: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reminder_interval_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    branch_expression: Mapped[str | None] = mapped_column(Text, nullable=True)
    next_on_approve: Mapped[str | None] = mapped_column(String(80), nullable=True)
    next_on_reject: Mapped[str | None] = mapped_column(String(80), nullable=True)
    order_no: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class ProcessInstance(Base):
    __tablename__ = "process_instances"
    __table_args__ = (
        Index("idx_proc_inst_org_status", "organization_id", "status"),
        Index("idx_proc_inst_biz_submit_at", "organization_id", "business_number", "submitted_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("organizations.id"), nullable=False)
    process_definition_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("process_definitions.id"), nullable=False
    )
    process_type: Mapped[ProcessTypeEnum] = mapped_column(Enum(ProcessTypeEnum, name="process_type_enum"), nullable=False)
    business_number: Mapped[str] = mapped_column(String(80), nullable=False)
    applicant_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    status: Mapped[ProcessInstanceStatusEnum] = mapped_column(
        Enum(ProcessInstanceStatusEnum, name="process_instance_status_enum"), nullable=False, default=ProcessInstanceStatusEnum.RUNNING
    )
    current_node_key: Mapped[str | None] = mapped_column(String(80), nullable=True)
    submitted_payload: Mapped[dict] = mapped_column(JSON, nullable=False)
    result_payload: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    submitted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ProcessTask(Base):
    __tablename__ = "process_tasks"
    __table_args__ = (
        Index("idx_proc_task_assignee_status", "assignee_user_id", "status"),
        Index("idx_proc_task_inst_node", "process_instance_id", "node_key"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("organizations.id"), nullable=False)
    process_instance_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("process_instances.id"), nullable=False
    )
    node_key: Mapped[str] = mapped_column(String(80), nullable=False)
    assignee_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    status: Mapped[TaskStatusEnum] = mapped_column(Enum(TaskStatusEnum, name="task_status_enum"), nullable=False, default=TaskStatusEnum.PENDING)
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    rejected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class WorkflowAttachment(Base):
    __tablename__ = "workflow_attachments"
    __table_args__ = (
        Index("idx_attachment_instance", "process_instance_id"),
        Index("idx_attachment_org", "organization_id", "uploaded_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("organizations.id"), nullable=False)
    process_instance_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("process_instances.id"), nullable=False
    )
    task_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("process_tasks.id"), nullable=True)
    file_name: Mapped[str] = mapped_column(String(255), nullable=False)
    content_type: Mapped[str] = mapped_column(String(120), nullable=False)
    file_size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    storage_path: Mapped[str] = mapped_column(String(500), nullable=False)
    checksum_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    retention_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    uploaded_by: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    uploaded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class WorkflowEvent(Base):
    __tablename__ = "workflow_events"
    __table_args__ = (
        Index("idx_workflow_event_inst", "process_instance_id", "occurred_at"),
        Index("idx_workflow_event_org", "organization_id", "occurred_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("organizations.id"), nullable=False)
    process_instance_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("process_instances.id"), nullable=False
    )
    event_type: Mapped[str] = mapped_column(String(80), nullable=False)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=True)
    payload: Mapped[dict] = mapped_column(JSON, nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class WorkflowIdempotencyKey(Base):
    __tablename__ = "workflow_idempotency_keys"
    __table_args__ = (
        UniqueConstraint("organization_id", "process_type", "business_number", name="uq_wf_idemp_scope"),
        Index("idx_wf_idemp_expire", "expires_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("organizations.id"), nullable=False)
    process_type: Mapped[ProcessTypeEnum] = mapped_column(Enum(ProcessTypeEnum, name="process_type_enum"), nullable=False)
    business_number: Mapped[str] = mapped_column(String(80), nullable=False)
    process_instance_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("process_instances.id"), nullable=False
    )
    response_snapshot: Mapped[dict] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class SchedulerJob(Base):
    __tablename__ = "scheduler_jobs"
    __table_args__ = (
        Index("idx_scheduler_next_run", "next_run_at", "status"),
        UniqueConstraint("job_type", "job_key", name="uq_scheduler_job_type_key"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("organizations.id"), nullable=False)
    job_type: Mapped[str] = mapped_column(String(80), nullable=False)
    job_key: Mapped[str] = mapped_column(String(160), nullable=False)
    payload: Mapped[dict] = mapped_column(JSON, nullable=False)
    next_run_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
