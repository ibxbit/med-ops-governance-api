from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, get_org_role
from app.authz.permissions import can
from app.db.session import get_db
from app.schemas.analytics import (
    DashboardQuery,
    DashboardResponse,
    MetricPoint,
    ReportDefinitionCreateRequest,
    ReportDefinitionResponse,
    ReportRunRequest,
    ReportRunResponse,
    SearchRequest,
    SearchResponse,
)
from app.services.analytics_service import AnalyticsService

router = APIRouter(prefix="/analytics", tags=["analytics"])


@router.post("/dashboards/refresh")
def refresh_dashboard(payload: DashboardQuery, current_user=Depends(get_current_user), db: Session = Depends(get_db)):
    role = get_org_role(payload.organization_id, current_user, db)
    if not can(role, "report", "read") and not can(role, "audit", "read"):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Permission denied")

    rows = AnalyticsService(db).refresh_metrics(payload.organization_id, payload.start_at, payload.end_at)
    return {"rows_written": rows}


@router.post("/dashboards/query", response_model=DashboardResponse)
def query_dashboard(payload: DashboardQuery, current_user=Depends(get_current_user), db: Session = Depends(get_db)):
    role = get_org_role(payload.organization_id, current_user, db)
    if not can(role, "report", "read") and not can(role, "audit", "read"):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Permission denied")

    rows = AnalyticsService(db).dashboard(payload.organization_id, payload.start_at, payload.end_at)
    metrics = [
        MetricPoint(
            bucket_start=row.bucket_start,
            metric_key=row.metric_key,
            metric_value=float(row.metric_value),
            dimensions=row.dimensions,
        )
        for row in rows
    ]
    return DashboardResponse(organization_id=payload.organization_id, metrics=metrics)


@router.post("/search", response_model=SearchResponse)
def search(payload: SearchRequest, current_user=Depends(get_current_user), db: Session = Depends(get_db)):
    role = get_org_role(payload.organization_id, current_user, db)
    if not can(role, "process", "read") and not can(role, "report", "read"):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Permission denied")

    service = AnalyticsService(db)
    try:
        total, items = service.search(
            organization_id=payload.organization_id,
            domain=payload.domain,
            filters=[item.model_dump() for item in payload.filters],
            keyword=payload.keyword,
            sort=[item.model_dump() for item in payload.sort],
            page=payload.page,
            page_size=payload.page_size,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    return SearchResponse(page=payload.page, page_size=payload.page_size, total=total, items=items)


@router.post("/reports/definitions", response_model=ReportDefinitionResponse, status_code=status.HTTP_201_CREATED)
def create_report_definition(payload: ReportDefinitionCreateRequest, current_user=Depends(get_current_user), db: Session = Depends(get_db)):
    role = get_org_role(payload.organization_id, current_user, db)
    if not can(role, "report", "read") and not can(role, "audit", "read"):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Permission denied")

    report = AnalyticsService(db).create_report_definition(
        organization_id=payload.organization_id,
        owner_user_id=current_user.id,
        name=payload.name,
        description=payload.description,
        data_scope=payload.data_scope,
        definition_json=payload.definition_json,
        schedule_cron=payload.schedule_cron,
        is_public=payload.is_public,
    )
    return ReportDefinitionResponse(
        id=report.id,
        organization_id=report.organization_id,
        name=report.name,
        data_scope=report.data_scope,
        is_public=report.is_public,
    )


@router.post("/reports/run", response_model=ReportRunResponse)
def run_report(payload: ReportRunRequest, current_user=Depends(get_current_user), db: Session = Depends(get_db)):
    role = get_org_role(payload.organization_id, current_user, db)
    if not can(role, "report", "read") and not can(role, "audit", "read"):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Permission denied")

    try:
        execution = AnalyticsService(db).run_report(
            organization_id=payload.organization_id,
            report_definition_id=payload.report_definition_id,
            parameters=payload.parameters,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    return ReportRunResponse(
        execution_id=execution.id,
        status=execution.status,
        row_count=execution.row_count,
        result_snapshot=execution.result_snapshot,
    )
