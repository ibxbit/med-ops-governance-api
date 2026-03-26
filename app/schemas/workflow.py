from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field

from app.models.enums import ProcessInstanceStatusEnum, ProcessTypeEnum, TaskStatusEnum


class ProcessDefinitionCreateRequest(BaseModel):
    process_type: ProcessTypeEnum
    name: str = Field(min_length=3, max_length=120)
    version: int = Field(ge=1)
    sla_hours: int = Field(default=48, ge=1, le=720)
    definition_json: dict


class ProcessDefinitionResponse(BaseModel):
    id: UUID
    organization_id: UUID
    process_type: ProcessTypeEnum
    name: str
    version: int
    is_active: bool
    sla_hours: int


class ProcessSubmitRequest(BaseModel):
    organization_id: UUID
    process_type: ProcessTypeEnum
    business_number: str = Field(min_length=1, max_length=80)
    submitted_payload: dict


class ProcessSubmitResponse(BaseModel):
    process_instance_id: UUID
    status: ProcessInstanceStatusEnum
    current_node_key: str | None
    idempotent_hit: bool


class TaskActionRequest(BaseModel):
    task_id: UUID
    action: str
    comment: str | None = None
    attachments: list[UUID] = Field(default_factory=list)


class TaskResponse(BaseModel):
    id: UUID
    process_instance_id: UUID
    node_key: str
    assignee_user_id: UUID
    status: TaskStatusEnum
    due_at: datetime | None


class AttachmentUploadRequest(BaseModel):
    organization_id: UUID
    process_instance_id: UUID
    file_name: str = Field(min_length=1, max_length=255)
    content_type: str = Field(min_length=1, max_length=120)
    content_base64: str = Field(min_length=1)
    retention_until: datetime | None = None


class AttachmentUploadResponse(BaseModel):
    attachment_id: UUID
    process_instance_id: UUID
    file_name: str
    content_type: str
    file_size_bytes: int
    checksum_sha256: str
    uploaded_at: datetime


class AttachmentReadResponse(BaseModel):
    attachment_id: UUID
    process_instance_id: UUID
    task_id: UUID | None
    file_name: str
    content_type: str
    file_size_bytes: int
    checksum_sha256: str
    content_base64: str
    uploaded_at: datetime
