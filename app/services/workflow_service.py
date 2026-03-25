from datetime import datetime, timedelta, timezone
import logging
from uuid import UUID

from sqlalchemy import and_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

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
        logger = logging.getLogger(__name__)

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
                raise ValueError("Idempotency key points to missing process instance")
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
                raise ValueError("Process submit conflict") from exc
            existing_instance = self.db.scalar(
                select(ProcessInstance).where(ProcessInstance.id == concurrent_existing.process_instance_id)
            )
            if existing_instance is None:
                raise ValueError("Concurrent process instance missing") from exc
            return existing_instance, True
        self.db.refresh(instance)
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
        attachments: list[dict],
    ) -> ProcessTask:
        logger = logging.getLogger(__name__)
        task = self.db.scalar(
            select(ProcessTask).where(
                and_(
                    ProcessTask.id == task_id,
                    ProcessTask.organization_id == organization_id,
                )
            )
        )
        if task is None:
            raise ValueError("Task not found")
        if task.assignee_user_id != actor_user_id:
            raise ValueError("Task is not assigned to current actor")
        if task.status not in {TaskStatusEnum.PENDING, TaskStatusEnum.IN_PROGRESS}:
            raise ValueError("Task already completed")

        now = datetime.now(timezone.utc)
        action_norm = action.lower().strip()
        if action_norm not in {"approve", "reject"}:
            raise ValueError("Unsupported task action")

        task.comment = comment
        if action_norm == "approve":
            task.status = TaskStatusEnum.APPROVED
            task.approved_at = now
        else:
            task.status = TaskStatusEnum.REJECTED
            task.rejected_at = now

        for file_item in attachments:
            attachment = WorkflowAttachment(
                organization_id=organization_id,
                process_instance_id=task.process_instance_id,
                task_id=task.id,
                file_name=file_item["file_name"],
                storage_path=file_item["storage_path"],
                checksum_sha256=file_item["checksum_sha256"],
                retention_until=file_item.get("retention_until"),
                uploaded_by=actor_user_id,
            )
            self.db.add(attachment)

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
            raise ValueError("Process instance not found")
        definition = self.db.scalar(
            select(ProcessDefinition).where(ProcessDefinition.id == instance.process_definition_id)
        )
        if definition is None:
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
            return

        assignees = self._resolve_assignees(instance.organization_id, node.approver_rule)
        if not assignees:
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
            return
        if task.status in {TaskStatusEnum.APPROVED, TaskStatusEnum.REJECTED, TaskStatusEnum.CANCELLED}:
            return
        task.status = TaskStatusEnum.EXPIRED
        self._append_event(
            organization_id=task.organization_id,
            process_instance_id=task.process_instance_id,
            event_type="task_timeout",
            actor_user_id=None,
            payload={"task_id": str(task.id)},
        )

    def _handle_task_reminder(self, job: SchedulerJob) -> None:
        task_id = UUID(job.payload["task_id"])
        task = self.db.scalar(select(ProcessTask).where(ProcessTask.id == task_id))
        if task is None:
            return
        if task.status not in {TaskStatusEnum.PENDING, TaskStatusEnum.IN_PROGRESS}:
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
        else:
            job.status = "done"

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
            raise ValueError("Definition missing START node")
        return node
