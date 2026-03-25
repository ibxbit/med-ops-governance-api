from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field


class DashboardQuery(BaseModel):
    organization_id: UUID
    start_at: datetime
    end_at: datetime
    granularity: str = Field(default="day")


class MetricPoint(BaseModel):
    bucket_start: datetime
    metric_key: str
    metric_value: float
    dimensions: dict = Field(default_factory=dict)


class DashboardResponse(BaseModel):
    organization_id: UUID
    metrics: list[MetricPoint]


class FilterClause(BaseModel):
    field: str
    op: str
    value: str | int | float | bool | list | dict | None


class SortClause(BaseModel):
    field: str
    direction: str = Field(default="asc")


class SearchRequest(BaseModel):
    organization_id: UUID
    domain: str
    filters: list[FilterClause] = Field(default_factory=list)
    keyword: str | None = None
    sort: list[SortClause] = Field(default_factory=list)
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=20, ge=1, le=200)


class SearchResponse(BaseModel):
    page: int
    page_size: int
    total: int
    items: list[dict]


class ReportDefinitionCreateRequest(BaseModel):
    organization_id: UUID
    name: str = Field(min_length=1, max_length=160)
    description: str | None = None
    data_scope: str
    definition_json: dict
    schedule_cron: str | None = None
    is_public: bool = False


class ReportDefinitionResponse(BaseModel):
    id: UUID
    organization_id: UUID
    name: str
    data_scope: str
    is_public: bool


class ReportRunRequest(BaseModel):
    organization_id: UUID
    report_definition_id: UUID
    parameters: dict = Field(default_factory=dict)


class ReportRunResponse(BaseModel):
    execution_id: UUID
    status: str
    row_count: int
    result_snapshot: dict
