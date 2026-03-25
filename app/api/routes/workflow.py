from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, get_org_role
from app.authz.permissions import can
from app.db.session import get_db
from app.models.enums import MembershipStatusEnum, RoleEnum
from app.models.user import UserOrganizationRole
from app.schemas.workflow import (
    ProcessDefinitionCreateRequest,
    ProcessDefinitionResponse,
    ProcessSubmitRequest,
    ProcessSubmitResponse,
    TaskActionRequest,
    TaskResponse,
)
from app.services.workflow_service import WorkflowService

router = APIRouter(prefix="/workflow", tags=["workflow"])


@router.post("/definitions", response_model=ProcessDefinitionResponse, status_code=status.HTTP_201_CREATED)
def create_definition(payload: ProcessDefinitionCreateRequest, organization_id: UUID = Query(...), current_user=Depends(get_current_user), db: Session = Depends(get_db)):
    role = get_org_role(organization_id, current_user, db)
    if not can(role, "process", "create"):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Permission denied")

    service = WorkflowService(db)
    try:
        definition = service.create_definition(
            organization_id=organization_id,
            process_type=payload.process_type,
            name=payload.name,
            version=payload.version,
            sla_hours=payload.sla_hours,
            definition_json=payload.definition_json,
            created_by=current_user.id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    return ProcessDefinitionResponse(
        id=definition.id,
        organization_id=definition.organization_id,
        process_type=definition.process_type,
        name=definition.name,
        version=definition.version,
        is_active=definition.is_active,
        sla_hours=definition.sla_hours,
    )


@router.post("/submit", response_model=ProcessSubmitResponse)
def submit_process(payload: ProcessSubmitRequest, current_user=Depends(get_current_user), db: Session = Depends(get_db)):
    role = get_org_role(payload.organization_id, current_user, db)
    if not can(role, "process", "create"):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Permission denied")

    service = WorkflowService(db)
    try:
        instance, hit = service.submit_process(
            organization_id=payload.organization_id,
            process_type=payload.process_type,
            business_number=payload.business_number,
            submitted_payload=payload.submitted_payload,
            applicant_user_id=current_user.id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    return ProcessSubmitResponse(
        process_instance_id=instance.id,
        status=instance.status,
        current_node_key=instance.current_node_key,
        idempotent_hit=hit,
    )


@router.post("/tasks/action", response_model=TaskResponse)
def task_action(payload: TaskActionRequest, organization_id: UUID = Query(...), current_user=Depends(get_current_user), db: Session = Depends(get_db)):
    role = get_org_role(organization_id, current_user, db)
    if not (can(role, "process", "approve") or can(role, "process", "review")):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Permission denied")

    service = WorkflowService(db)
    try:
        task = service.act_task(
            organization_id=organization_id,
            task_id=payload.task_id,
            actor_user_id=current_user.id,
            action=payload.action,
            comment=payload.comment,
            attachments=payload.attachments,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    return TaskResponse(
        id=task.id,
        process_instance_id=task.process_instance_id,
        node_key=task.node_key,
        assignee_user_id=task.assignee_user_id,
        status=task.status,
        due_at=task.due_at,
    )


@router.post("/scheduler/run")
def run_scheduler(limit: int = Query(default=100, ge=1, le=500), current_user=Depends(get_current_user), db: Session = Depends(get_db)):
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
    processed = WorkflowService(db).trigger_due_jobs(limit=limit)
    return {"processed_jobs": processed}
