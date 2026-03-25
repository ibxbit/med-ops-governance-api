import uuid
from datetime import datetime

from sqlalchemy import JSON, DateTime, Enum, ForeignKey, Index, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.models.enums import (
    BatchDetailStatusEnum,
    BatchStatusEnum,
    ExportJobStatusEnum,
    QualityIssueTypeEnum,
)


class ExportTemplate(Base):
    __tablename__ = "export_templates"
    __table_args__ = (
        UniqueConstraint("organization_id", "name", name="uq_export_template_name"),
        Index("idx_export_template_org", "organization_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("organizations.id"), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    resource: Mapped[str] = mapped_column(String(80), nullable=False)
    whitelist_fields: Mapped[list] = mapped_column(JSON, nullable=False)
    role_desensitization_rules: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    created_by: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class ExportJob(Base):
    __tablename__ = "export_jobs"
    __table_args__ = (
        Index("idx_export_job_org_status", "organization_id", "status", "created_at"),
        Index("idx_export_job_org_resource", "organization_id", "resource"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("organizations.id"), nullable=False)
    template_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("export_templates.id"), nullable=False)
    resource: Mapped[str] = mapped_column(String(80), nullable=False)
    status: Mapped[ExportJobStatusEnum] = mapped_column(
        Enum(ExportJobStatusEnum, name="export_job_status_enum"), nullable=False, default=ExportJobStatusEnum.CREATED
    )
    requester_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    role_at_request_time: Mapped[str] = mapped_column(String(40), nullable=False)
    query_payload: Mapped[dict] = mapped_column(JSON, nullable=False)
    selected_fields: Mapped[list] = mapped_column(JSON, nullable=False)
    result_file_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    total_rows: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_code: Mapped[str | None] = mapped_column(String(50), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ExportJobTrace(Base):
    __tablename__ = "export_job_traces"
    __table_args__ = (Index("idx_export_trace_job", "export_job_id", "occurred_at"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("organizations.id"), nullable=False)
    export_job_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("export_jobs.id"), nullable=False)
    step: Mapped[str] = mapped_column(String(80), nullable=False)
    status: Mapped[str] = mapped_column(String(30), nullable=False)
    message: Mapped[str | None] = mapped_column(Text, nullable=True)
    payload: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class DataDictionary(Base):
    __tablename__ = "data_dictionary"
    __table_args__ = (
        UniqueConstraint("organization_id", "dataset", "field_name", name="uq_data_dict_field"),
        Index("idx_data_dict_org_dataset", "organization_id", "dataset"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("organizations.id"), nullable=False)
    dataset: Mapped[str] = mapped_column(String(120), nullable=False)
    field_name: Mapped[str] = mapped_column(String(120), nullable=False)
    field_type: Mapped[str] = mapped_column(String(60), nullable=False)
    required: Mapped[bool] = mapped_column(nullable=False, default=False)
    unique_key: Mapped[bool] = mapped_column(nullable=False, default=False)
    min_value: Mapped[float | None] = mapped_column(nullable=True)
    max_value: Mapped[float | None] = mapped_column(nullable=True)
    allowed_values: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    coding_rule: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_by: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class ImportBatch(Base):
    __tablename__ = "import_batches"
    __table_args__ = (
        Index("idx_import_batch_org_status", "organization_id", "status", "created_at"),
        UniqueConstraint("organization_id", "batch_number", name="uq_import_batch_no"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("organizations.id"), nullable=False)
    batch_number: Mapped[str] = mapped_column(String(80), nullable=False)
    dataset: Mapped[str] = mapped_column(String(120), nullable=False)
    source_file_path: Mapped[str] = mapped_column(String(500), nullable=False)
    status: Mapped[BatchStatusEnum] = mapped_column(Enum(BatchStatusEnum, name="batch_status_enum"), nullable=False)
    total_rows: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    success_rows: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_rows: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_by: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ImportBatchDetail(Base):
    __tablename__ = "import_batch_details"
    __table_args__ = (
        Index("idx_import_detail_batch_row", "batch_id", "row_number"),
        Index("idx_import_detail_org_status", "organization_id", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("organizations.id"), nullable=False)
    batch_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("import_batches.id"), nullable=False)
    row_number: Mapped[int] = mapped_column(Integer, nullable=False)
    raw_payload: Mapped[dict] = mapped_column(JSON, nullable=False)
    normalized_payload: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    status: Mapped[BatchDetailStatusEnum] = mapped_column(
        Enum(BatchDetailStatusEnum, name="batch_detail_status_enum"), nullable=False, default=BatchDetailStatusEnum.PENDING
    )
    error_code: Mapped[str | None] = mapped_column(String(50), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class DataQualityIssue(Base):
    __tablename__ = "data_quality_issues"
    __table_args__ = (
        Index("idx_quality_issue_batch", "batch_id", "detail_id"),
        Index("idx_quality_issue_org_type", "organization_id", "issue_type"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("organizations.id"), nullable=False)
    batch_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("import_batches.id"), nullable=False)
    detail_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("import_batch_details.id"), nullable=False)
    issue_type: Mapped[QualityIssueTypeEnum] = mapped_column(
        Enum(QualityIssueTypeEnum, name="quality_issue_type_enum"), nullable=False
    )
    field_name: Mapped[str] = mapped_column(String(120), nullable=False)
    issue_value: Mapped[str | None] = mapped_column(String(255), nullable=True)
    rule_ref: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class DataVersion(Base):
    __tablename__ = "data_versions"
    __table_args__ = (
        UniqueConstraint("organization_id", "dataset", "version_number", name="uq_data_version_dataset"),
        Index("idx_data_version_org_dataset", "organization_id", "dataset", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("organizations.id"), nullable=False)
    dataset: Mapped[str] = mapped_column(String(120), nullable=False)
    version_number: Mapped[int] = mapped_column(Integer, nullable=False)
    based_on_version_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("data_versions.id"), nullable=True)
    source_batch_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("import_batches.id"), nullable=True)
    status: Mapped[str] = mapped_column(String(30), nullable=False)
    checksum_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_by: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class DataSnapshot(Base):
    __tablename__ = "data_snapshots"
    __table_args__ = (
        Index("idx_data_snapshot_org_dataset", "organization_id", "dataset", "created_at"),
        UniqueConstraint("organization_id", "dataset", "snapshot_label", name="uq_data_snapshot_label"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("organizations.id"), nullable=False)
    dataset: Mapped[str] = mapped_column(String(120), nullable=False)
    version_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("data_versions.id"), nullable=False)
    snapshot_label: Mapped[str] = mapped_column(String(120), nullable=False)
    storage_path: Mapped[str] = mapped_column(String(500), nullable=False)
    created_by: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class DataLineage(Base):
    __tablename__ = "data_lineage"
    __table_args__ = (
        Index("idx_lineage_org_dataset", "organization_id", "dataset", "created_at"),
        Index("idx_lineage_version", "to_version_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("organizations.id"), nullable=False)
    dataset: Mapped[str] = mapped_column(String(120), nullable=False)
    from_version_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("data_versions.id"), nullable=True)
    to_version_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("data_versions.id"), nullable=False)
    operation: Mapped[str] = mapped_column(String(80), nullable=False)
    operation_ref: Mapped[str | None] = mapped_column(String(120), nullable=True)
    lineage_metadata: Mapped[dict] = mapped_column("metadata", JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class RetryTask(Base):
    __tablename__ = "retry_tasks"
    __table_args__ = (
        Index("idx_retry_org_status", "organization_id", "status", "next_retry_at"),
        UniqueConstraint("task_type", "task_key", name="uq_retry_task_key"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("organizations.id"), nullable=False)
    task_type: Mapped[str] = mapped_column(String(80), nullable=False)
    task_key: Mapped[str] = mapped_column(String(160), nullable=False)
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="pending")
    max_retries: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    current_retry: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    payload: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    last_error_code: Mapped[str | None] = mapped_column(String(50), nullable=True)
    last_error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    next_retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
