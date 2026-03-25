from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, get_org_role
from app.authz.permissions import can
from app.db.session import get_db
from app.models.enums import MembershipStatusEnum, RoleEnum
from app.models.user import UserOrganizationRole
from app.schemas.governance import (
    DataDictionaryUpsertRequest,
    ExportJobCreateRequest,
    ExportJobResponse,
    ExportTemplateCreateRequest,
    ExportTemplateResponse,
    ImportBatchCreateRequest,
    ImportBatchResponse,
    RollbackRequest,
    VersionResponse,
)
from app.services.governance_service import ERROR_CODES, GovernanceService

router = APIRouter(prefix="/governance", tags=["governance"])


@router.post("/exports/jobs", response_model=ExportJobResponse, status_code=status.HTTP_201_CREATED)
def create_export_job(payload: ExportJobCreateRequest, current_user=Depends(get_current_user), db: Session = Depends(get_db)):
    role = get_org_role(payload.organization_id, current_user, db)
    if not (can(role, "report", "read") or can(role, "audit", "read")):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Permission denied")

    service = GovernanceService(db)
    try:
        job = service.create_export_job(
            organization_id=payload.organization_id,
            requester_user_id=current_user.id,
            requester_role=role,
            template_id=payload.template_id,
            query_payload=payload.query_payload,
            selected_fields=payload.selected_fields,
        )
    except ValueError as exc:
        code = str(exc).split(":", 1)[0]
        msg = ERROR_CODES.get(code, str(exc))
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail={"code": code, "message": msg}) from exc

    return ExportJobResponse(job_id=job.id, status=job.status)


@router.post("/exports/templates", response_model=ExportTemplateResponse, status_code=status.HTTP_201_CREATED)
def create_export_template(payload: ExportTemplateCreateRequest, current_user=Depends(get_current_user), db: Session = Depends(get_db)):
    role = get_org_role(payload.organization_id, current_user, db)
    if role.value != "administrator":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Permission denied")

    template = GovernanceService(db).create_export_template(
        organization_id=payload.organization_id,
        created_by=current_user.id,
        name=payload.name,
        resource=payload.resource,
        whitelist_fields=payload.whitelist_fields,
        role_desensitization_rules=payload.role_desensitization_rules,
    )
    return ExportTemplateResponse(template_id=template.id, name=template.name)


@router.post("/exports/jobs/{job_id}/run", response_model=ExportJobResponse)
def run_export_job(job_id: UUID, organization_id: UUID = Query(...), current_user=Depends(get_current_user), db: Session = Depends(get_db)):
    role = get_org_role(organization_id, current_user, db)
    if not (can(role, "report", "read") or can(role, "audit", "read")):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Permission denied")

    service = GovernanceService(db)
    try:
        job = service.execute_export_job(organization_id=organization_id, job_id=job_id)
    except ValueError as exc:
        code = str(exc).split(":", 1)[0]
        msg = ERROR_CODES.get(code, str(exc))
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail={"code": code, "message": msg}) from exc
    return ExportJobResponse(job_id=job.id, status=job.status)


@router.post("/dictionary/upsert")
def upsert_dictionary(payload: DataDictionaryUpsertRequest, current_user=Depends(get_current_user), db: Session = Depends(get_db)):
    role = get_org_role(payload.organization_id, current_user, db)
    if role.value != "administrator":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only administrator can maintain dictionary")

    item = GovernanceService(db).upsert_dictionary(
        organization_id=payload.organization_id,
        actor_user_id=current_user.id,
        dataset=payload.dataset,
        field_name=payload.field_name,
        field_type=payload.field_type,
        required=payload.required,
        unique_key=payload.unique_key,
        min_value=payload.min_value,
        max_value=payload.max_value,
        allowed_values=payload.allowed_values,
        coding_rule=payload.coding_rule,
    )
    return {"id": str(item.id), "dataset": item.dataset, "field_name": item.field_name}


@router.post("/imports/batches", response_model=ImportBatchResponse, status_code=status.HTTP_201_CREATED)
def create_import_batch(payload: ImportBatchCreateRequest, current_user=Depends(get_current_user), db: Session = Depends(get_db)):
    role = get_org_role(payload.organization_id, current_user, db)
    if role.value not in {"administrator", "reviewer"}:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Permission denied")

    service = GovernanceService(db)
    try:
        batch = service.import_batch(
            organization_id=payload.organization_id,
            actor_user_id=current_user.id,
            batch_number=payload.batch_number,
            dataset=payload.dataset,
            source_file_path=payload.source_file_path,
            rows=payload.rows,
        )
    except ValueError as exc:
        code = str(exc)
        msg = ERROR_CODES.get(code, str(exc))
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail={"code": code, "message": msg}) from exc

    return ImportBatchResponse(
        batch_id=batch.id,
        status=batch.status,
        total_rows=batch.total_rows,
        success_rows=batch.success_rows,
        error_rows=batch.error_rows,
    )


@router.post("/versions/rollback", response_model=VersionResponse)
def rollback(payload: RollbackRequest, current_user=Depends(get_current_user), db: Session = Depends(get_db)):
    role = get_org_role(payload.organization_id, current_user, db)
    if role.value != "administrator":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only administrator can rollback")

    service = GovernanceService(db)
    try:
        version = service.rollback_to_version(
            organization_id=payload.organization_id,
            actor_user_id=current_user.id,
            dataset=payload.dataset,
            target_version_id=payload.target_version_id,
            reason=payload.reason,
        )
    except ValueError as exc:
        code = str(exc)
        msg = ERROR_CODES.get(code, str(exc))
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail={"code": code, "message": msg}) from exc

    return VersionResponse(
        version_id=version.id,
        dataset=version.dataset,
        version_number=version.version_number,
        status=version.status,
        created_at=version.created_at,
    )


@router.post("/scheduler/retries/run")
def run_retries(limit: int = Query(default=100, ge=1, le=500), current_user=Depends(get_current_user), db: Session = Depends(get_db)):
    admin_membership = db.scalar(
        select(UserOrganizationRole).where(
            and_(
                UserOrganizationRole.user_id == current_user.id,
                UserOrganizationRole.role == RoleEnum.ADMINISTRATOR,
                UserOrganizationRole.membership_status == MembershipStatusEnum.ACTIVE,
            )
        )
    )
    if admin_membership is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Permission denied")
    processed = GovernanceService(db).run_retry_tasks(limit=limit)
    return {"processed": processed}
