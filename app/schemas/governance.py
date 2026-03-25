from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field

from app.models.enums import BatchStatusEnum, ExportJobStatusEnum


class ExportJobCreateRequest(BaseModel):
    organization_id: UUID
    template_id: UUID
    query_payload: dict = Field(default_factory=dict)
    selected_fields: list[str] = Field(default_factory=list)


class ExportJobResponse(BaseModel):
    job_id: UUID
    status: ExportJobStatusEnum


class ExportTemplateCreateRequest(BaseModel):
    organization_id: UUID
    name: str
    resource: str
    whitelist_fields: list[str]
    role_desensitization_rules: dict


class ExportTemplateResponse(BaseModel):
    template_id: UUID
    name: str


class DataDictionaryUpsertRequest(BaseModel):
    organization_id: UUID
    dataset: str
    field_name: str
    field_type: str
    required: bool = False
    unique_key: bool = False
    min_value: float | None = None
    max_value: float | None = None
    allowed_values: list = Field(default_factory=list)
    coding_rule: str | None = None


class ImportBatchCreateRequest(BaseModel):
    organization_id: UUID
    batch_number: str
    dataset: str
    source_file_path: str
    rows: list[dict]


class ImportBatchResponse(BaseModel):
    batch_id: UUID
    status: BatchStatusEnum
    total_rows: int
    success_rows: int
    error_rows: int


class RollbackRequest(BaseModel):
    organization_id: UUID
    dataset: str
    target_version_id: UUID
    reason: str


class VersionResponse(BaseModel):
    version_id: UUID
    dataset: str
    version_number: int
    status: str
    created_at: datetime
