import base64
import binascii
from datetime import datetime, timedelta, timezone
import hashlib
import logging
from pathlib import Path
from uuid import UUID

from sqlalchemy import and_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.authz.permissions import can
from app.core.config import settings
from app.core.logging import log_event
from app.models.enums import (
    MembershipStatusEnum,
    NodeTypeEnum,
    ProcessInstanceStatusEnum,
    ProcessTypeEnum,
    RoleEnum,
    SignPolicyEnum,
    TaskStatusEnum,
)
from app.models.user import UserOrganizationRole
from app.models.workflow import (
    ProcessDefinition,
    ProcessInstance,
    ProcessNode,
    ProcessTask,
    SchedulerJob,
    WorkflowAttachment,
    WorkflowEvent,
    WorkflowIdempotencyKey,
)

logger = logging.getLogger(__name__)

ALLOWED_ATTACHMENT_TYPES: dict[str, set[str]] = {
    "application/pdf": {".pdf"},
    "image/jpeg": {".jpg", ".jpeg"},
    "image/png": {".png"},
    "text/plain": {".txt"},
    "text/csv": {".csv"},
    "application/msword": {".doc"},
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": {".docx"},
}


class WorkflowService:
    def __init__(self, db: Session):
        self.db = db

    def create_definition(
        self,
        organization_id: UUID,
        process_type: ProcessTypeEnum,
        name: str,
        version: int,
        sla_hours: int,
        definition_json: dict,
        created_by: UUID,
    ) -> ProcessDefinition:
        definition = ProcessDefinition(
            organization_id=organization_id,
            process_type=process_type,
            name=name,
            version=version,
            sla_hours=sla_hours,
            definition_json=definition_json,
            created_by=created_by,
            is_active=True,
        )
        self.db.add(definition)
        self.db.flush()

        for node in definition_json.get("nodes", []):
            db_node = ProcessNode(
                process_definition_id=definition.id,
                node_key=node["node_key"],
                node_type=NodeTypeEnum(node["node_type"]),
                display_name=node.get("display_name", node["node_key"]),
                approver_rule=node.get("approver_rule"),
                sign_policy=SignPolicyEnum(node["sign_policy"]) if node.get("sign_policy") else None,
                timeout_hours=node.get("timeout_hours"),
                reminder_interval_minutes=node.get("reminder_interval_minutes"),
                branch_expression=node.get("branch_expression"),
                next_on_approve=node.get("next_on_approve"),
                next_on_reject=node.get("next_on_reject"),
                order_no=node.get("order_no", 0),
            )
            self.db.add(db_node)

        self.db.commit()
        self.db.refresh(definition)
        logger.info(
            "Created workflow definition organization_id=%s process_definition_id=%s process_type=%s version=%s node_count=%s",
            organization_id,
            definition.id,
            process_type.value,
            version,
            len(definition_json.get("nodes", [])),
        )
        return definition

    def submit_process(
        self,
        organization_id: UUID,
        process_type: ProcessTypeEnum,
        business_number: str,
        submitted_payload: dict,
        applicant_user_id: UUID,
    ) -> tuple[ProcessInstance, bool]:
        now = datetime.now(timezone.utc)

        existing_key = self.db.scalar(
            select(WorkflowIdempotencyKey).where(
                and_(
                    WorkflowIdempotencyKey.organization_id == organization_id,
                    WorkflowIdempotencyKey.process_type == process_type,
                    WorkflowIdempotencyKey.business_number == business_number,
                    WorkflowIdempotencyKey.expires_at > now,
                )
            )
        )
        if existing_key is not None:
            existing_instance = self.db.scalar(
                select(ProcessInstance).where(ProcessInstance.id == existing_key.process_instance_id)
            )
            if existing_instance is None:
                logger.error(
                    "Idempotency key points to missing workflow instance organization_id=%s process_type=%s business_number=%s",
                    organization_id,
                    process_type.value,
                    business_number,
                )
                raise ValueError("Idempotency key points to missing process instance")
            logger.info(
                "Workflow submit idempotent hit organization_id=%s process_instance_id=%s business_number=%s process_type=%s",
                organization_id,
                existing_instance.id,
                business_number,
                process_type.value,
            )
            log_event(logger, "workflow_submit_idempotent_hit", organization_id=str(organization_id), business_number=business_number)
            return existing_instance, True

        definition = self.db.scalar(
            select(ProcessDefinition)
            .where(
                and_(
                    ProcessDefinition.organization_id == organization_id,
                    ProcessDefinition.process_type == process_type,
                    ProcessDefinition.is_active.is_(True),
                )
            )
            .order_by(ProcessDefinition.version.desc())
        )
        if definition is None:
            logger.warning(
                "Workflow submit rejected because no active definition exists organization_id=%s process_type=%s business_number=%s",
                organization_id,
                process_type.value,
                business_number,
            )
            raise ValueError("No active process definition for this process type")

        start_node = self._find_start_node(definition.id)
        instance = ProcessInstance(
            organization_id=organization_id,
            process_definition_id=definition.id,
            process_type=process_type,
            business_number=business_number,
            applicant_user_id=applicant_user_id,
            status=ProcessInstanceStatusEnum.RUNNING,
            current_node_key=start_node.next_on_approve,
            submitted_payload=submitted_payload,
        )
        self.db.add(instance)
        self.db.flush()

        idempotency_key = WorkflowIdempotencyKey(
            organization_id=organization_id,
            process_type=process_type,
            business_number=business_number,
            process_instance_id=instance.id,
            response_snapshot={
                "process_instance_id": str(instance.id),
                "status": instance.status.value,
                "current_node_key": instance.current_node_key,
            },
            expires_at=now + timedelta(hours=24),
        )
        self.db.add(idempotency_key)

        self._append_event(
            organization_id=organization_id,
            process_instance_id=instance.id,
            event_type="submitted",
            actor_user_id=applicant_user_id,
            payload={"business_number": business_number, "process_type": process_type.value},
        )

        self._enter_node(instance, actor_user_id=applicant_user_id)
        try:
            self.db.commit()
        except IntegrityError as exc:
            self.db.rollback()
            logger.warning(
                "Workflow submit encountered integrity conflict organization_id=%s process_type=%s business_number=%s",
                organization_id,
                process_type.value,
                business_number,
            )
            concurrent_existing = self.db.scalar(
                select(WorkflowIdempotencyKey).where(
                    and_(
                        WorkflowIdempotencyKey.organization_id == organization_id,
                        WorkflowIdempotencyKey.process_type == process_type,
                        WorkflowIdempotencyKey.business_number == business_number,
                        WorkflowIdempotencyKey.expires_at > now,
                    )
                )
            )
            if concurrent_existing is None:
                logger.error(
                    "Workflow submit conflict could not resolve idempotency key organization_id=%s process_type=%s business_number=%s",
                    organization_id,
                    process_type.value,
                    business_number,
                )
                raise ValueError("Process submit conflict") from exc
            existing_instance = self.db.scalar(
                select(ProcessInstance).where(ProcessInstance.id == concurrent_existing.process_instance_id)
            )
            if existing_instance is None:
                logger.error(
                    "Workflow submit conflict points to missing process instance organization_id=%s process_instance_id=%s",
                    organization_id,
                    concurrent_existing.process_instance_id,
                )
                raise ValueError("Concurrent process instance missing") from exc
            logger.info(
                "Workflow submit resolved to existing instance after conflict organization_id=%s process_instance_id=%s",
                organization_id,
                existing_instance.id,
            )
            return existing_instance, True
        self.db.refresh(instance)
        logger.info(
            "Workflow submitted organization_id=%s process_instance_id=%s process_type=%s business_number=%s",
            organization_id,
            instance.id,
            process_type.value,
            business_number,
        )
        log_event(
            logger,
            "workflow_submit_created",
            organization_id=str(organization_id),
            process_instance_id=str(instance.id),
            process_type=process_type.value,
            business_number=business_number,
        )
        return instance, False

    def act_task(
        self,
        organization_id: UUID,
        task_id: UUID,
        actor_user_id: UUID,
        action: str,
        comment: str | None,
        attachments: list[UUID],
    ) -> ProcessTask:
        task = self.db.scalar(
            select(ProcessTask).where(
                and_(
                    ProcessTask.id == task_id,
                    ProcessTask.organization_id == organization_id,
                )
            )
        )
        if task is None:
            logger.warning("Workflow task action rejected because task was not found organization_id=%s task_id=%s", organization_id, task_id)
            raise ValueError("Task not found")
        if task.assignee_user_id != actor_user_id:
            logger.warning(
                "Workflow task action rejected because actor is not assignee organization_id=%s task_id=%s actor_user_id=%s assignee_user_id=%s",
                organization_id,
                task_id,
                actor_user_id,
                task.assignee_user_id,
            )
            raise ValueError("Task is not assigned to current actor")
        if task.status not in {TaskStatusEnum.PENDING, TaskStatusEnum.IN_PROGRESS}:
            logger.warning(
                "Workflow task action rejected because task is already completed organization_id=%s task_id=%s status=%s",
                organization_id,
                task_id,
                task.status.value,
            )
            raise ValueError("Task already completed")

        now = datetime.now(timezone.utc)
        action_norm = action.lower().strip()
        if action_norm not in {"approve", "reject"}:
            logger.warning(
                "Workflow task action rejected due to unsupported action organization_id=%s task_id=%s action=%s",
                organization_id,
                task_id,
                action,
            )
            raise ValueError("Unsupported task action")

        task.comment = comment
        if action_norm == "approve":
            task.status = TaskStatusEnum.APPROVED
            task.approved_at = now
        else:
            task.status = TaskStatusEnum.REJECTED
            task.rejected_at = now

        for attachment_id in attachments:
            attachment = self.db.scalar(
                select(WorkflowAttachment).where(
                    and_(
                        WorkflowAttachment.id == attachment_id,
                        WorkflowAttachment.organization_id == organization_id,
                        WorkflowAttachment.process_instance_id == task.process_instance_id,
                    )
                )
            )
            if attachment is None:
                raise ValueError(f"Attachment not found: {attachment_id}")
            if attachment.task_id is not None and attachment.task_id != task.id:
                raise ValueError(f"Attachment already linked to another task: {attachment_id}")
            attachment.task_id = task.id

        self._append_event(
            organization_id=organization_id,
            process_instance_id=task.process_instance_id,
            event_type=f"task_{action_norm}",
            actor_user_id=actor_user_id,
            payload={"task_id": str(task.id), "comment": comment},
        )

        instance = self.db.scalar(
            select(ProcessInstance).where(ProcessInstance.id == task.process_instance_id)
        )
        if instance is None:
            logger.error(
                "Workflow task action failed because process instance is missing organization_id=%s task_id=%s process_instance_id=%s",
                organization_id,
                task_id,
                task.process_instance_id,
            )
            raise ValueError("Process instance not found")
        definition = self.db.scalar(
            select(ProcessDefinition).where(ProcessDefinition.id == instance.process_definition_id)
        )
        if definition is None:
            logger.error(
                "Workflow task action failed because process definition is missing organization_id=%s process_instance_id=%s process_definition_id=%s",
                organization_id,
                instance.id,
                instance.process_definition_id,
            )
            raise ValueError("Process definition not found")

        current_node = self.db.scalar(
            select(ProcessNode).where(
                and_(
                    ProcessNode.process_definition_id == definition.id,
                    ProcessNode.node_key == task.node_key,
                )
            )
        )
        if current_node is None:
            logger.error(
                "Workflow task action failed because current node is missing organization_id=%s process_instance_id=%s node_key=%s",
                organization_id,
                instance.id,
                task.node_key,
            )
            raise ValueError("Current node not found")

        if action_norm == "reject":
            next_key = current_node.next_on_reject
            if next_key:
                instance.current_node_key = next_key
                self._enter_node(instance, actor_user_id=actor_user_id)
            else:
                instance.status = ProcessInstanceStatusEnum.REJECTED
                instance.completed_at = now
                instance.result_payload = {"result": "rejected", "final_task_id": str(task.id)}
                self._append_event(
                    organization_id=organization_id,
                    process_instance_id=instance.id,
                    event_type="final_writeback",
                    actor_user_id=actor_user_id,
                    payload=instance.result_payload,
                )
        else:
            if self._node_approved(instance.id, task.node_key):
                next_key = current_node.next_on_approve
                if next_key:
                    instance.current_node_key = next_key
                    self._enter_node(instance, actor_user_id=actor_user_id)
                else:
                    instance.status = ProcessInstanceStatusEnum.APPROVED
                    instance.completed_at = now
                    instance.result_payload = {"result": "approved", "final_task_id": str(task.id)}
                    self._append_event(
                        organization_id=organization_id,
                        process_instance_id=instance.id,
                        event_type="final_writeback",
                        actor_user_id=actor_user_id,
                        payload=instance.result_payload,
                    )

        self.db.commit()
        self.db.refresh(task)
        logger.info(
            "Workflow task transitioned organization_id=%s task_id=%s process_instance_id=%s actor_user_id=%s action=%s status=%s attachments=%s",
            organization_id,
            task.id,
            task.process_instance_id,
            actor_user_id,
            action_norm,
            task.status.value,
            len(attachments),
        )
        log_event(
            logger,
            "workflow_task_transition",
            organization_id=str(organization_id),
            task_id=str(task.id),
            action=action_norm,
            status=task.status.value,
            process_instance_id=str(task.process_instance_id),
        )
        return task

    def list_tasks(
        self,
        organization_id: UUID,
        actor_user_id: UUID,
        actor_role: RoleEnum,
        process_instance_id: UUID | None = None,
    ) -> list[ProcessTask]:
        query = select(ProcessTask).where(ProcessTask.organization_id == organization_id)
        if process_instance_id is not None:
            query = query.where(ProcessTask.process_instance_id == process_instance_id)

        privileged = (
            can(actor_role, "process", "read")
            or can(actor_role, "process", "approve")
            or can(actor_role, "process", "review")
            or can(actor_role, "audit", "read")
        )
        if not privileged:
            query = query.where(ProcessTask.assignee_user_id == actor_user_id)

        query = query.order_by(ProcessTask.created_at.desc())
        return list(self.db.scalars(query).all())

    def upload_attachment(
        self,
        organization_id: UUID,
        process_instance_id: UUID,
        actor_user_id: UUID,
        actor_role: RoleEnum,
        file_name: str,
        content_type: str,
        content_base64: str,
        retention_until: datetime | None,
    ) -> WorkflowAttachment:
        instance = self.db.scalar(
            select(ProcessInstance).where(
                and_(
                    ProcessInstance.id == process_instance_id,
                    ProcessInstance.organization_id == organization_id,
                )
            )
        )
        if instance is None:
            raise ValueError("Process instance not found")
        if not self._has_instance_access(instance, actor_user_id, actor_role, require_upload_permission=True):
            raise ValueError("Attachment upload not allowed for current user")

        try:
            content_bytes = base64.b64decode(content_base64, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError("Attachment content is not valid base64") from exc

        safe_name = Path(file_name).name
        normalized_type = content_type.lower().strip()
        self._validate_attachment_payload(safe_name, normalized_type, content_bytes)
        storage_root = Path(settings.workflow_attachment_storage_dir).resolve()
        target_dir = storage_root / str(organization_id) / str(process_instance_id)
        target_dir.mkdir(parents=True, exist_ok=True)

        suffix = Path(safe_name).suffix.lower()
        storage_name = f"{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}_{hashlib.sha256(content_bytes).hexdigest()[:16]}{suffix}"
        storage_path = (target_dir / storage_name).resolve()
        with storage_path.open("wb") as handle:
            handle.write(content_bytes)

        checksum = hashlib.sha256(content_bytes).hexdigest()
        attachment = WorkflowAttachment(
            organization_id=organization_id,
            process_instance_id=process_instance_id,
            task_id=None,
            file_name=safe_name,
            content_type=normalized_type,
            file_size_bytes=len(content_bytes),
            storage_path=str(storage_path),
            checksum_sha256=checksum,
            retention_until=retention_until,
            uploaded_by=actor_user_id,
        )
        self.db.add(attachment)
        self.db.commit()
        self.db.refresh(attachment)
        logger.info(
            "Uploaded workflow attachment organization_id=%s process_instance_id=%s attachment_id=%s file_name=%s size_bytes=%s",
            organization_id,
            process_instance_id,
            attachment.id,
            safe_name,
            len(content_bytes),
        )
        return attachment

    def get_attachment_for_read(
        self,
        organization_id: UUID,
        attachment_id: UUID,
        actor_user_id: UUID,
        actor_role: RoleEnum,
    ) -> tuple[WorkflowAttachment, bytes]:
        attachment = self.db.scalar(
            select(WorkflowAttachment).where(
                and_(
                    WorkflowAttachment.id == attachment_id,
                    WorkflowAttachment.organization_id == organization_id,
                )
            )
        )
        if attachment is None:
            raise ValueError("Attachment not found")

        instance = self.db.scalar(
            select(ProcessInstance).where(
                and_(
                    ProcessInstance.id == attachment.process_instance_id,
                    ProcessInstance.organization_id == organization_id,
                )
            )
        )
        if instance is None:
            raise ValueError("Attachment process instance not found")
        if not self._has_instance_access(instance, actor_user_id, actor_role, require_upload_permission=False):
            raise ValueError("Attachment read not allowed for current user")

        content = self._read_attachment_bytes(attachment.storage_path)
        actual_checksum = hashlib.sha256(content).hexdigest()
        if actual_checksum != attachment.checksum_sha256:
            raise ValueError("Attachment integrity check failed")
        return attachment, content

    def trigger_due_jobs(self, limit: int = 100) -> int:
        now = datetime.now(timezone.utc)

        rows = self.db.execute(
            text(
                """
                SELECT id
                FROM scheduler_jobs
                WHERE status = 'pending' AND next_run_at <= :now
                ORDER BY next_run_at ASC
                LIMIT :limit
                FOR UPDATE SKIP LOCKED
                """
            ),
            {"now": now, "limit": limit},
        ).fetchall()

        job_ids = [row[0] for row in rows]
        if not job_ids:
            self.db.commit()
            logger.info("Workflow scheduler found no due jobs limit=%s", limit)
            return 0

        jobs = self.db.scalars(select(SchedulerJob).where(SchedulerJob.id.in_(job_ids))).all()
        processed = 0
        for job in jobs:
            job.attempts += 1
            if job.job_type == "task_timeout":
                self._handle_task_timeout(job)
            elif job.job_type == "task_reminder":
                self._handle_task_reminder(job)
            job.status = "done"
            processed += 1

        self.db.commit()
        logger.info("Workflow scheduler processed due jobs processed=%s limit=%s", processed, limit)
        return processed

    def _enter_node(self, instance: ProcessInstance, actor_user_id: UUID) -> None:
        node = self.db.scalar(
            select(ProcessNode).where(
                and_(
                    ProcessNode.process_definition_id == instance.process_definition_id,
                    ProcessNode.node_key == instance.current_node_key,
                )
            )
        )
        if node is None:
            logger.error(
                "Workflow node transition failed because node config is missing organization_id=%s process_instance_id=%s node_key=%s",
                instance.organization_id,
                instance.id,
                instance.current_node_key,
            )
            raise ValueError("Node configuration not found")

        if node.node_type == NodeTypeEnum.END:
            instance.status = ProcessInstanceStatusEnum.APPROVED
            instance.completed_at = datetime.now(timezone.utc)
            instance.result_payload = {"result": "approved", "node": node.node_key}
            self._append_event(
                organization_id=instance.organization_id,
                process_instance_id=instance.id,
                event_type="final_writeback",
                actor_user_id=actor_user_id,
                payload=instance.result_payload,
            )
            logger.info(
                "Workflow instance auto-completed at END node organization_id=%s process_instance_id=%s node_key=%s",
                instance.organization_id,
                instance.id,
                node.node_key,
            )
            return

        assignees = self._resolve_assignees(instance.organization_id, node.approver_rule)
        if not assignees:
            logger.warning(
                "Workflow node transition failed because no assignees were resolved organization_id=%s process_instance_id=%s node_key=%s",
                instance.organization_id,
                instance.id,
                node.node_key,
            )
            raise ValueError("No assignees resolved for node")

        due_at = datetime.now(timezone.utc) + timedelta(hours=node.timeout_hours or 48)
        for assignee in assignees:
            task = ProcessTask(
                organization_id=instance.organization_id,
                process_instance_id=instance.id,
                node_key=node.node_key,
                assignee_user_id=assignee,
                status=TaskStatusEnum.PENDING,
                due_at=due_at,
            )
            self.db.add(task)
            self.db.flush()
            self._schedule_jobs(instance.organization_id, task.id, due_at, node.reminder_interval_minutes)

        self._append_event(
            organization_id=instance.organization_id,
            process_instance_id=instance.id,
            event_type="node_entered",
            actor_user_id=actor_user_id,
            payload={"node_key": node.node_key, "assignees": [str(a) for a in assignees]},
        )
        logger.info(
            "Workflow instance entered node organization_id=%s process_instance_id=%s node_key=%s assignee_count=%s",
            instance.organization_id,
            instance.id,
            node.node_key,
            len(assignees),
        )

    def _resolve_assignees(self, organization_id: UUID, approver_rule: dict | None) -> list[UUID]:
        if not approver_rule:
            return []
        mode = approver_rule.get("mode")
        if mode == "user_ids":
            return [UUID(uid) for uid in approver_rule.get("user_ids", [])]
        if mode == "role":
            role = RoleEnum(approver_rule.get("role"))
            rows = self.db.scalars(
                select(UserOrganizationRole.user_id).where(
                    and_(
                        UserOrganizationRole.organization_id == organization_id,
                        UserOrganizationRole.role == role,
                        UserOrganizationRole.membership_status == MembershipStatusEnum.ACTIVE,
                    )
                )
            ).all()
            return list(rows)
        return []

    def _node_approved(self, process_instance_id: UUID, node_key: str) -> bool:
        tasks = self.db.scalars(
            select(ProcessTask).where(
                and_(
                    ProcessTask.process_instance_id == process_instance_id,
                    ProcessTask.node_key == node_key,
                )
            )
        ).all()
        if not tasks:
            return False

        any_rejected = any(t.status == TaskStatusEnum.REJECTED for t in tasks)
        if any_rejected:
            return False

        definition_id = self.db.scalar(
            select(ProcessInstance.process_definition_id).where(ProcessInstance.id == process_instance_id)
        )
        if definition_id is None:
            return False
        node = self.db.scalar(
            select(ProcessNode).where(
                and_(
                    ProcessNode.process_definition_id == definition_id,
                    ProcessNode.node_key == node_key,
                )
            )
        )
        if node is None:
            return False

        if node.sign_policy == SignPolicyEnum.ANY_ONE:
            return any(t.status == TaskStatusEnum.APPROVED for t in tasks)
        return all(t.status == TaskStatusEnum.APPROVED for t in tasks)

    def _schedule_jobs(
        self,
        organization_id: UUID,
        task_id: UUID,
        due_at: datetime,
        reminder_interval_minutes: int | None,
    ) -> None:
        timeout_job = SchedulerJob(
            organization_id=organization_id,
            job_type="task_timeout",
            job_key=str(task_id),
            payload={"task_id": str(task_id)},
            next_run_at=due_at,
            status="pending",
        )
        self.db.add(timeout_job)

        if reminder_interval_minutes and reminder_interval_minutes > 0:
            reminder_at = datetime.now(timezone.utc) + timedelta(minutes=reminder_interval_minutes)
            reminder_job = SchedulerJob(
                organization_id=organization_id,
                job_type="task_reminder",
                job_key=str(task_id),
                payload={"task_id": str(task_id), "interval": reminder_interval_minutes},
                next_run_at=reminder_at,
                status="pending",
            )
            self.db.add(reminder_job)

    def _handle_task_timeout(self, job: SchedulerJob) -> None:
        task_id = UUID(job.payload["task_id"])
        task = self.db.scalar(select(ProcessTask).where(ProcessTask.id == task_id))
        if task is None:
            logger.warning("Workflow timeout job skipped because task not found job_id=%s task_id=%s", job.id, task_id)
            return
        if task.status in {TaskStatusEnum.APPROVED, TaskStatusEnum.REJECTED, TaskStatusEnum.CANCELLED}:
            logger.info(
                "Workflow timeout job skipped because task already terminal job_id=%s task_id=%s status=%s",
                job.id,
                task.id,
                task.status.value,
            )
            return
        task.status = TaskStatusEnum.EXPIRED
        self._append_event(
            organization_id=task.organization_id,
            process_instance_id=task.process_instance_id,
            event_type="task_timeout",
            actor_user_id=None,
            payload={"task_id": str(task.id)},
        )
        logger.warning(
            "Workflow task expired due to timeout job_id=%s task_id=%s process_instance_id=%s",
            job.id,
            task.id,
            task.process_instance_id,
        )

    def _handle_task_reminder(self, job: SchedulerJob) -> None:
        task_id = UUID(job.payload["task_id"])
        task = self.db.scalar(select(ProcessTask).where(ProcessTask.id == task_id))
        if task is None:
            logger.warning("Workflow reminder job skipped because task not found job_id=%s task_id=%s", job.id, task_id)
            return
        if task.status not in {TaskStatusEnum.PENDING, TaskStatusEnum.IN_PROGRESS}:
            logger.info(
                "Workflow reminder job skipped because task is not active job_id=%s task_id=%s status=%s",
                job.id,
                task.id,
                task.status.value,
            )
            return

        self._append_event(
            organization_id=task.organization_id,
            process_instance_id=task.process_instance_id,
            event_type="task_reminder",
            actor_user_id=None,
            payload={"task_id": str(task.id), "assignee_user_id": str(task.assignee_user_id)},
        )

        interval = int(job.payload.get("interval", 0))
        if interval > 0 and task.due_at and (datetime.now(timezone.utc) + timedelta(minutes=interval)) < task.due_at:
            job.status = "pending"
            job.next_run_at = datetime.now(timezone.utc) + timedelta(minutes=interval)
            logger.info(
                "Workflow reminder re-scheduled job_id=%s task_id=%s next_run_at=%s interval_minutes=%s",
                job.id,
                task.id,
                job.next_run_at,
                interval,
            )
        else:
            job.status = "done"
            logger.info(
                "Workflow reminder completed job_id=%s task_id=%s due_at=%s",
                job.id,
                task.id,
                task.due_at,
            )

    def _validate_attachment_payload(self, file_name: str, content_type: str, content: bytes) -> None:
        if not file_name:
            raise ValueError("Attachment file name is required")
        if not content:
            raise ValueError("Attachment content is empty")

        max_size_bytes = settings.workflow_attachment_max_size_mb * 1024 * 1024
        if len(content) > max_size_bytes:
            raise ValueError(f"Attachment exceeds {settings.workflow_attachment_max_size_mb}MB limit")

        extension = Path(file_name).suffix.lower()
        allowed_extensions = ALLOWED_ATTACHMENT_TYPES.get(content_type)
        if allowed_extensions is None:
            raise ValueError(f"Unsupported attachment content type: {content_type}")
        if extension not in allowed_extensions:
            raise ValueError(f"Attachment extension does not match content type: {extension}")

        if content_type == "application/pdf" and not content.startswith(b"%PDF"):
            raise ValueError("Attachment content does not match PDF signature")
        if content_type == "image/png" and not content.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError("Attachment content does not match PNG signature")
        if content_type == "image/jpeg" and not content.startswith(b"\xff\xd8\xff"):
            raise ValueError("Attachment content does not match JPEG signature")

    def _read_attachment_bytes(self, storage_path: str) -> bytes:
        base_dir = Path(settings.workflow_attachment_storage_dir).resolve()
        absolute_path = Path(storage_path).resolve()
        try:
            absolute_path.relative_to(base_dir)
        except ValueError as exc:
            raise ValueError("Attachment storage path is outside configured storage root") from exc

        if not absolute_path.exists():
            raise ValueError("Attachment file is missing")

        return absolute_path.read_bytes()

    def _has_instance_access(
        self,
        instance: ProcessInstance,
        actor_user_id: UUID,
        actor_role: RoleEnum,
        require_upload_permission: bool,
    ) -> bool:
        if (
            can(actor_role, "process", "read")
            or can(actor_role, "process", "approve")
            or can(actor_role, "process", "review")
            or can(actor_role, "audit", "read")
        ):
            return True

        if require_upload_permission and not can(actor_role, "evidence", "upload"):
            return False

        if can(actor_role, "process", "read_own") and instance.applicant_user_id == actor_user_id:
            return True

        assigned_task = self.db.scalar(
            select(ProcessTask.id).where(
                and_(
                    ProcessTask.process_instance_id == instance.id,
                    ProcessTask.assignee_user_id == actor_user_id,
                )
            )
        )
        return assigned_task is not None

    def _append_event(
        self,
        organization_id: UUID,
        process_instance_id: UUID,
        event_type: str,
        actor_user_id: UUID | None,
        payload: dict,
    ) -> None:
        event = WorkflowEvent(
            organization_id=organization_id,
            process_instance_id=process_instance_id,
            event_type=event_type,
            actor_user_id=actor_user_id,
            payload=payload,
        )
        self.db.add(event)

    def _find_start_node(self, process_definition_id: UUID) -> ProcessNode:
        node = self.db.scalar(
            select(ProcessNode).where(
                and_(
                    ProcessNode.process_definition_id == process_definition_id,
                    ProcessNode.node_type == NodeTypeEnum.START,
                )
            )
        )
        if node is None:
            logger.error("Workflow definition missing START node process_definition_id=%s", process_definition_id)
            raise ValueError("Definition missing START node")
        return node
