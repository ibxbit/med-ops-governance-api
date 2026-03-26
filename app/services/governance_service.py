import csv
import io
import logging
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import UUID
import uuid

from sqlalchemy import and_, func, select, text
from sqlalchemy.orm import Session

from app.core.logging import log_event
from app.models.analytics import Appointment, Doctor, ExpenseFact, Patient
from app.models.enums import BatchDetailStatusEnum, BatchStatusEnum, ExportJobStatusEnum, QualityIssueTypeEnum, RoleEnum
from app.models.governance import (
    DataDictionary,
    DataLineage,
    DataQualityIssue,
    DataSnapshot,
    DataVersion,
    ExportJob,
    ExportJobTrace,
    ExportTemplate,
    ImportBatch,
    ImportBatchDetail,
    RetryTask,
)
from app.models.user import UserOrganizationRole


ERROR_CODES = {
    "E_EXPORT_TEMPLATE_NOT_FOUND": "Export template not found",
    "E_EXPORT_FIELD_NOT_ALLOWED": "Selected field not in whitelist",
    "E_EXPORT_PERMISSION_DENIED": "Role has no permission to export this resource",
    "E_IMPORT_MISSING_FIELD": "Required field is missing",
    "E_IMPORT_DUPLICATE": "Duplicate value found for unique field",
    "E_IMPORT_OUT_OF_BOUNDS": "Field value out of allowed bounds",
    "E_IMPORT_TYPE_INVALID": "Field value type is invalid",
    "E_RETRY_EXHAUSTED": "Retry attempts exhausted",
    "E_DATASET_NOT_FOUND": "Dataset metadata not found",
    "E_VERSION_NOT_FOUND": "Data version not found",
}
logger = logging.getLogger(__name__)


class GovernanceService:
    def __init__(self, db: Session):
        self.db = db

    def create_export_job(
        self,
        organization_id: UUID,
        requester_user_id: UUID,
        requester_role: RoleEnum,
        template_id: UUID,
        query_payload: dict,
        selected_fields: list[str],
    ) -> ExportJob:
        template = self.db.scalar(
            select(ExportTemplate).where(
                and_(
                    ExportTemplate.id == template_id,
                    ExportTemplate.organization_id == organization_id,
                )
            )
        )
        if template is None:
            logger.warning(
                "Export job creation failed because template was not found organization_id=%s template_id=%s requester_user_id=%s",
                organization_id,
                template_id,
                requester_user_id,
            )
            raise ValueError("E_EXPORT_TEMPLATE_NOT_FOUND")

        selected = selected_fields or template.whitelist_fields
        disallowed = [f for f in selected if f not in template.whitelist_fields]
        if disallowed:
            logger.warning(
                "Export job creation failed because selected fields are not allowed organization_id=%s template_id=%s disallowed_fields=%s",
                organization_id,
                template_id,
                disallowed,
            )
            raise ValueError(f"E_EXPORT_FIELD_NOT_ALLOWED:{','.join(disallowed)}")

        role_rule = template.role_desensitization_rules.get(requester_role.value)
        if role_rule is None:
            logger.warning(
                "Export job creation failed because role has no permission organization_id=%s template_id=%s requester_role=%s",
                organization_id,
                template_id,
                requester_role.value,
            )
            raise ValueError("E_EXPORT_PERMISSION_DENIED")

        job = ExportJob(
            organization_id=organization_id,
            template_id=template.id,
            resource=template.resource,
            status=ExportJobStatusEnum.CREATED,
            requester_user_id=requester_user_id,
            role_at_request_time=requester_role.value,
            query_payload=query_payload,
            selected_fields=selected,
        )
        self.db.add(job)
        self.db.flush()

        self._trace(job, "create", "ok", "export job created", {"selected_fields": selected})
        self.db.commit()
        self.db.refresh(job)
        logger.info(
            "Created export job organization_id=%s export_job_id=%s requester_user_id=%s template_id=%s selected_fields=%s",
            organization_id,
            job.id,
            requester_user_id,
            template.id,
            len(selected),
        )
        return job

    def create_export_template(
        self,
        organization_id: UUID,
        created_by: UUID,
        name: str,
        resource: str,
        whitelist_fields: list[str],
        role_desensitization_rules: dict,
    ) -> ExportTemplate:
        template = ExportTemplate(
            organization_id=organization_id,
            created_by=created_by,
            name=name,
            resource=resource,
            whitelist_fields=whitelist_fields,
            role_desensitization_rules=role_desensitization_rules,
        )
        self.db.add(template)
        self.db.commit()
        self.db.refresh(template)
        logger.info(
            "Created export template organization_id=%s export_template_id=%s resource=%s created_by=%s whitelist_fields=%s",
            organization_id,
            template.id,
            resource,
            created_by,
            len(whitelist_fields),
        )
        return template

    def execute_export_job(self, organization_id: UUID, job_id: UUID) -> ExportJob:
        job = self.db.scalar(
            select(ExportJob).where(
                and_(
                    ExportJob.id == job_id,
                    ExportJob.organization_id == organization_id,
                )
            )
        )
        if job is None:
            logger.warning(
                "Export execution failed because export job was not found organization_id=%s job_id=%s",
                organization_id,
                job_id,
            )
            raise ValueError("E_EXPORT_TEMPLATE_NOT_FOUND")

        template = self.db.scalar(select(ExportTemplate).where(ExportTemplate.id == job.template_id))
        if template is None:
            logger.warning(
                "Export execution failed because export template was not found organization_id=%s job_id=%s template_id=%s",
                organization_id,
                job_id,
                job.template_id,
            )
            raise ValueError("E_EXPORT_TEMPLATE_NOT_FOUND")

        try:
            logger.info(
                "Starting export job execution organization_id=%s job_id=%s template_id=%s resource=%s",
                organization_id,
                job.id,
                template.id,
                job.resource,
            )
            role_rule = template.role_desensitization_rules.get(job.role_at_request_time, {})
            mask_fields = set(role_rule.get("mask_fields", []))

            job.status = ExportJobStatusEnum.VALIDATING
            job.started_at = datetime.now(timezone.utc)
            self._trace(job, "validate", "ok", "validation started", {})
            log_event(logger, "governance_export_validating", job_id=str(job.id), organization_id=str(job.organization_id))

            rows = self._fetch_resource_rows(organization_id=organization_id, resource=job.resource, query_payload=job.query_payload)
            output_rows = []
            for row in rows:
                out = {}
                for f in job.selected_fields:
                    val = row.get(f)
                    if f in mask_fields and val is not None:
                        out[f] = self._mask_value(val)
                    else:
                        out[f] = val
                output_rows.append(out)

            job.status = ExportJobStatusEnum.RUNNING
            self._trace(job, "export", "ok", "export running", {"row_count": len(output_rows)})
            log_event(logger, "governance_export_running", job_id=str(job.id), row_count=len(output_rows))

            file_path = self._write_csv(job.id, output_rows)
            job.result_file_path = file_path
            job.total_rows = len(output_rows)
            job.status = ExportJobStatusEnum.SUCCEEDED
            job.finished_at = datetime.now(timezone.utc)
            self._trace(job, "complete", "ok", "export succeeded", {"file_path": file_path})
            log_event(logger, "governance_export_succeeded", job_id=str(job.id), file_path=file_path, total_rows=job.total_rows)
            self.db.commit()
            self.db.refresh(job)
            logger.info(
                "Completed export job execution organization_id=%s job_id=%s status=%s total_rows=%s result_file_path=%s",
                organization_id,
                job.id,
                job.status.value,
                job.total_rows,
                file_path,
            )
            return job
        except Exception as exc:
            job.status = ExportJobStatusEnum.FAILED
            job.error_code = "E_EXPORT_RUNTIME"
            job.error_message = str(exc)
            job.finished_at = datetime.now(timezone.utc)
            self._trace(job, "complete", "failed", "export failed", {"error": str(exc)})
            log_event(logger, "governance_export_failed", job_id=str(job.id), error_code="E_EXPORT_RUNTIME")
            self.db.commit()
            self.db.refresh(job)
            logger.error(
                "Export job execution failed organization_id=%s job_id=%s error_code=%s",
                organization_id,
                job.id,
                job.error_code,
                exc_info=True,
            )
            raise

    def upsert_dictionary(
        self,
        organization_id: UUID,
        actor_user_id: UUID,
        dataset: str,
        field_name: str,
        field_type: str,
        required: bool,
        unique_key: bool,
        min_value: float | None,
        max_value: float | None,
        allowed_values: list,
        coding_rule: str | None,
    ) -> DataDictionary:
        created = False
        item = self.db.scalar(
            select(DataDictionary).where(
                and_(
                    DataDictionary.organization_id == organization_id,
                    DataDictionary.dataset == dataset,
                    DataDictionary.field_name == field_name,
                )
            )
        )
        if item is None:
            item = DataDictionary(
                organization_id=organization_id,
                dataset=dataset,
                field_name=field_name,
                field_type=field_type,
                required=required,
                unique_key=unique_key,
                min_value=min_value,
                max_value=max_value,
                allowed_values=allowed_values,
                coding_rule=coding_rule,
                updated_by=actor_user_id,
            )
            self.db.add(item)
            created = True
        else:
            item.field_type = field_type
            item.required = required
            item.unique_key = unique_key
            item.min_value = min_value
            item.max_value = max_value
            item.allowed_values = allowed_values
            item.coding_rule = coding_rule
            item.updated_by = actor_user_id

        self.db.commit()
        self.db.refresh(item)
        logger.info(
            "Upserted data dictionary rule organization_id=%s dataset=%s field_name=%s created=%s updated_by=%s",
            organization_id,
            dataset,
            field_name,
            created,
            actor_user_id,
        )
        return item

    def import_batch(
        self,
        organization_id: UUID,
        actor_user_id: UUID,
        batch_number: str,
        dataset: str,
        source_file_path: str,
        rows: list[dict],
    ) -> ImportBatch:
        logger.info(
            "Starting import batch organization_id=%s dataset=%s batch_number=%s total_rows=%s actor_user_id=%s",
            organization_id,
            dataset,
            batch_number,
            len(rows),
            actor_user_id,
        )
        log_event(logger, "governance_import_started", organization_id=str(organization_id), dataset=dataset, total_rows=len(rows))
        batch = ImportBatch(
            organization_id=organization_id,
            batch_number=batch_number,
            dataset=dataset,
            source_file_path=source_file_path,
            status=BatchStatusEnum.UPLOADED,
            total_rows=len(rows),
            created_by=actor_user_id,
        )
        self.db.add(batch)
        self.db.flush()

        for i, row in enumerate(rows, start=1):
            detail = ImportBatchDetail(
                organization_id=organization_id,
                batch_id=batch.id,
                row_number=i,
                raw_payload=row,
                status=BatchDetailStatusEnum.PENDING,
            )
            self.db.add(detail)

        batch.status = BatchStatusEnum.VALIDATING
        self.db.flush()

        details = self.db.scalars(select(ImportBatchDetail).where(ImportBatchDetail.batch_id == batch.id)).all()
        rules = self.db.scalars(
            select(DataDictionary).where(
                and_(
                    DataDictionary.organization_id == organization_id,
                    DataDictionary.dataset == dataset,
                )
            )
        ).all()
        if not rules:
            logger.warning(
                "Import batch failed because dataset dictionary rules were not found organization_id=%s dataset=%s batch_id=%s",
                organization_id,
                dataset,
                batch.id,
            )
            log_event(logger, "governance_import_failed", organization_id=str(organization_id), dataset=dataset, error_code="E_DATASET_NOT_FOUND")
            raise ValueError("E_DATASET_NOT_FOUND")

        unique_maps: dict[str, set] = {}
        for rule in rules:
            if rule.unique_key:
                unique_maps[rule.field_name] = set()

        success = 0
        errors = 0
        for detail in details:
            code, message = self._validate_row(detail.raw_payload, rules, unique_maps)
            if code is None:
                detail.status = BatchDetailStatusEnum.VALID
                detail.normalized_payload = detail.raw_payload
                detail.processed_at = datetime.now(timezone.utc)
                success += 1
            else:
                detail.status = BatchDetailStatusEnum.INVALID
                detail.error_code = code
                detail.error_message = message
                detail.processed_at = datetime.now(timezone.utc)
                errors += 1
                issue_type = self._issue_type_from_code(code)
                issue = DataQualityIssue(
                    organization_id=organization_id,
                    batch_id=batch.id,
                    detail_id=detail.id,
                    issue_type=issue_type,
                    field_name=message.split(":", 1)[0] if ":" in message else "unknown",
                    issue_value=None,
                    rule_ref=code,
                )
                self.db.add(issue)

        batch.success_rows = success
        batch.error_rows = errors
        batch.status = BatchStatusEnum.VALIDATED if errors == 0 else BatchStatusEnum.FAILED
        batch.finished_at = datetime.now(timezone.utc)

        if errors == 0:
            version = self._create_new_version(organization_id, dataset, actor_user_id, source_batch_id=batch.id)
            self._create_snapshot(organization_id, dataset, version.id, actor_user_id)
            self._append_lineage(
                organization_id=organization_id,
                dataset=dataset,
                from_version_id=version.based_on_version_id,
                to_version_id=version.id,
                operation="import",
                operation_ref=batch.batch_number,
                metadata={"batch_id": str(batch.id)},
            )
            batch.status = BatchStatusEnum.IMPORTED
            logger.info(
                "Import batch validated and versioned organization_id=%s dataset=%s batch_id=%s version_id=%s success_rows=%s",
                organization_id,
                dataset,
                batch.id,
                version.id,
                success,
            )
        else:
            logger.warning(
                "Import batch completed with validation errors organization_id=%s dataset=%s batch_id=%s success_rows=%s error_rows=%s",
                organization_id,
                dataset,
                batch.id,
                success,
                errors,
            )

        log_event(
            logger,
            "governance_import_finished",
            organization_id=str(organization_id),
            dataset=dataset,
            batch_id=str(batch.id),
            success_rows=success,
            error_rows=errors,
            status=batch.status.value,
        )

        self.db.commit()
        self.db.refresh(batch)
        logger.info(
            "Finished import batch organization_id=%s dataset=%s batch_id=%s status=%s success_rows=%s error_rows=%s",
            organization_id,
            dataset,
            batch.id,
            batch.status.value,
            success,
            errors,
        )
        return batch

    def rollback_to_version(
        self,
        organization_id: UUID,
        actor_user_id: UUID,
        dataset: str,
        target_version_id: UUID,
        reason: str,
    ) -> DataVersion:
        target = self.db.scalar(
            select(DataVersion).where(
                and_(
                    DataVersion.id == target_version_id,
                    DataVersion.organization_id == organization_id,
                    DataVersion.dataset == dataset,
                )
            )
        )
        if target is None:
            logger.warning(
                "Rollback failed because target version was not found organization_id=%s dataset=%s target_version_id=%s",
                organization_id,
                dataset,
                target_version_id,
            )
            raise ValueError("E_VERSION_NOT_FOUND")

        new_version = self._create_new_version(
            organization_id=organization_id,
            dataset=dataset,
            actor_user_id=actor_user_id,
            based_on_version_id=target.id,
        )
        self._create_snapshot(organization_id, dataset, new_version.id, actor_user_id)
        self._append_lineage(
            organization_id=organization_id,
            dataset=dataset,
            from_version_id=target.id,
            to_version_id=new_version.id,
            operation="rollback",
            operation_ref=reason,
            metadata={"target_version_id": str(target.id)},
        )
        self.db.commit()
        self.db.refresh(new_version)
        logger.info(
            "Rolled back dataset to new version organization_id=%s dataset=%s target_version_id=%s new_version_id=%s actor_user_id=%s",
            organization_id,
            dataset,
            target.id,
            new_version.id,
            actor_user_id,
        )
        return new_version

    def run_retry_tasks(self, limit: int = 100) -> int:
        now = datetime.now(timezone.utc)
        rows = self.db.execute(
            text(
                """
                SELECT id
                FROM retry_tasks
                WHERE status = 'pending' AND (next_retry_at IS NULL OR next_retry_at <= :now)
                ORDER BY created_at ASC
                LIMIT :limit
                FOR UPDATE SKIP LOCKED
                """
            ),
            {"now": now, "limit": limit},
        ).fetchall()
        task_ids = [row[0] for row in rows]
        if not task_ids:
            self.db.commit()
            logger.info("Retry scheduler found no pending tasks limit=%s", limit)
            return 0

        tasks = self.db.scalars(select(RetryTask).where(RetryTask.id.in_(task_ids))).all()
        processed = 0
        for task in tasks:
            if task.current_retry >= task.max_retries:
                task.status = "dead"
                task.last_error_code = "E_RETRY_EXHAUSTED"
                task.last_error_message = ERROR_CODES["E_RETRY_EXHAUSTED"]
                logger.warning(
                    "Retry task moved to dead-letter because retries are exhausted task_id=%s task_type=%s current_retry=%s max_retries=%s",
                    task.id,
                    task.task_type,
                    task.current_retry,
                    task.max_retries,
                )
                continue

            task.current_retry += 1
            try:
                self._execute_retry_task(task)
                task.status = "done"
                task.last_error_code = None
                task.last_error_message = None
                logger.info(
                    "Retry task completed task_id=%s task_type=%s current_retry=%s",
                    task.id,
                    task.task_type,
                    task.current_retry,
                )
            except Exception as exc:
                if task.current_retry >= task.max_retries:
                    task.status = "dead"
                    task.last_error_code = "E_RETRY_EXHAUSTED"
                    task.last_error_message = str(exc)
                    logger.error(
                        "Retry task failed and exhausted retries task_id=%s task_type=%s current_retry=%s",
                        task.id,
                        task.task_type,
                        task.current_retry,
                        exc_info=True,
                    )
                else:
                    task.status = "pending"
                    backoff_minutes = 2 ** task.current_retry
                    task.next_retry_at = now + timedelta(minutes=backoff_minutes)
                    task.last_error_code = "E_SCHED_RETRY"
                    task.last_error_message = str(exc)
                    logger.warning(
                        "Retry task failed and was rescheduled task_id=%s task_type=%s current_retry=%s next_retry_at=%s",
                        task.id,
                        task.task_type,
                        task.current_retry,
                        task.next_retry_at,
                    )
            processed += 1

        self.db.commit()
        logger.info("Retry scheduler processed tasks processed=%s limit=%s", processed, limit)
        return processed

    def _validate_row(self, row: dict, rules: list[DataDictionary], unique_maps: dict[str, set]) -> tuple[str | None, str | None]:
        for rule in rules:
            val = row.get(rule.field_name)
            if rule.required and (val is None or val == ""):
                return "E_IMPORT_MISSING_FIELD", f"{rule.field_name}: required field missing"

            if val is None:
                continue

            if rule.field_type in {"int", "float"}:
                try:
                    num = float(val)
                except Exception:
                    return "E_IMPORT_TYPE_INVALID", f"{rule.field_name}: invalid numeric type"
                if rule.min_value is not None and num < rule.min_value:
                    return "E_IMPORT_OUT_OF_BOUNDS", f"{rule.field_name}: below minimum"
                if rule.max_value is not None and num > rule.max_value:
                    return "E_IMPORT_OUT_OF_BOUNDS", f"{rule.field_name}: above maximum"

            if rule.allowed_values:
                if val not in rule.allowed_values:
                    return "E_IMPORT_OUT_OF_BOUNDS", f"{rule.field_name}: value not allowed"

            if rule.unique_key:
                seen = unique_maps[rule.field_name]
                if val in seen:
                    return "E_IMPORT_DUPLICATE", f"{rule.field_name}: duplicate value"
                seen.add(val)

        return None, None

    def _issue_type_from_code(self, code: str) -> QualityIssueTypeEnum:
        if code == "E_IMPORT_MISSING_FIELD":
            return QualityIssueTypeEnum.MISSING
        if code == "E_IMPORT_DUPLICATE":
            return QualityIssueTypeEnum.DUPLICATE
        return QualityIssueTypeEnum.OUT_OF_BOUNDS

    def _create_new_version(
        self,
        organization_id: UUID,
        dataset: str,
        actor_user_id: UUID,
        source_batch_id: UUID | None = None,
        based_on_version_id: UUID | None = None,
    ) -> DataVersion:
        current_max = self.db.scalar(
            select(func.max(DataVersion.version_number)).where(
                and_(
                    DataVersion.organization_id == organization_id,
                    DataVersion.dataset == dataset,
                )
            )
        )
        next_ver = (current_max or 0) + 1
        version = DataVersion(
            organization_id=organization_id,
            dataset=dataset,
            version_number=next_ver,
            based_on_version_id=based_on_version_id,
            source_batch_id=source_batch_id,
            status="active",
            checksum_sha256=None,
            created_by=actor_user_id,
        )
        self.db.add(version)
        self.db.flush()
        return version

    def _create_snapshot(self, organization_id: UUID, dataset: str, version_id: UUID, actor_user_id: UUID) -> DataSnapshot:
        label = f"{dataset}-v{str(version_id)[:8]}"
        snapshot = DataSnapshot(
            organization_id=organization_id,
            dataset=dataset,
            version_id=version_id,
            snapshot_label=label,
            storage_path=f"/data/snapshots/{dataset}/{version_id}.json",
            created_by=actor_user_id,
        )
        self.db.add(snapshot)
        self.db.flush()
        return snapshot

    def _append_lineage(
        self,
        organization_id: UUID,
        dataset: str,
        from_version_id: UUID | None,
        to_version_id: UUID,
        operation: str,
        operation_ref: str | None,
        metadata: dict,
    ) -> None:
        lineage = DataLineage(
            organization_id=organization_id,
            dataset=dataset,
            from_version_id=from_version_id,
            to_version_id=to_version_id,
            operation=operation,
            operation_ref=operation_ref,
            lineage_metadata=metadata,
        )
        self.db.add(lineage)

    def _trace(self, job: ExportJob, step: str, status: str, message: str, payload: dict) -> None:
        self.db.add(
            ExportJobTrace(
                organization_id=job.organization_id,
                export_job_id=job.id,
                step=step,
                status=status,
                message=message,
                payload=payload,
            )
        )

    def _write_csv(self, job_id: UUID, rows: list[dict]) -> str:
        if not rows:
            headers = []
        else:
            headers = list(rows[0].keys())

        buffer = io.StringIO()
        writer = csv.DictWriter(buffer, fieldnames=headers)
        if headers:
            writer.writeheader()
            for row in rows:
                writer.writerow(row)

        _ = buffer.getvalue()
        return f"/exports/{job_id}.csv"

    def _fetch_resource_rows(self, organization_id: UUID, resource: str, query_payload: dict) -> list[dict]:
        resource_model_map = {
            "patients": Patient,
            "appointments": Appointment,
            "doctors": Doctor,
            "expenses": ExpenseFact,
        }
        model = resource_model_map.get(resource)
        if model is None:
            raise ValueError(f"Unsupported export resource: {resource}")

        query = select(model).where(model.organization_id == organization_id)
        query = self._apply_query_filters(query, model, query_payload.get("filters", []))
        query = self._apply_query_sort(query, model, query_payload.get("sort", []))

        raw_limit = query_payload.get("limit", 1000)
        try:
            limit = int(raw_limit)
        except (TypeError, ValueError):
            limit = 1000
        limit = max(1, min(limit, 10000))

        rows = self.db.scalars(query.limit(limit)).all()
        return [self._serialize_model_row(row) for row in rows]

    def _apply_query_filters(self, query, model, filters: list[dict]):
        for clause in filters:
            if not isinstance(clause, dict):
                continue
            field = clause.get("field")
            op = clause.get("op")
            value = clause.get("value")
            column = getattr(model, field, None)
            if column is None:
                continue
            if op == "eq":
                query = query.where(column == value)
            elif op == "ne":
                query = query.where(column != value)
            elif op == "gt":
                query = query.where(column > value)
            elif op == "gte":
                query = query.where(column >= value)
            elif op == "lt":
                query = query.where(column < value)
            elif op == "lte":
                query = query.where(column <= value)
            elif op == "in" and isinstance(value, list):
                query = query.where(column.in_(value))
            elif op == "contains" and isinstance(value, str):
                query = query.where(column.ilike(f"%{value}%"))
            elif op == "between" and isinstance(value, list) and len(value) == 2:
                query = query.where(and_(column >= value[0], column <= value[1]))
        return query

    def _apply_query_sort(self, query, model, sorts: list[dict]):
        for clause in sorts:
            if not isinstance(clause, dict):
                continue
            field = clause.get("field")
            direction = str(clause.get("direction", "asc")).lower()
            column = getattr(model, field, None)
            if column is None:
                continue
            query = query.order_by(column.desc() if direction == "desc" else column.asc())
        return query

    def _serialize_model_row(self, row) -> dict:
        output = {}
        for key, value in row.__dict__.items():
            if key.startswith("_"):
                continue
            output[key] = self._to_export_value(value)
        return output

    @staticmethod
    def _to_export_value(value):
        if isinstance(value, datetime):
            return value.isoformat()
        if isinstance(value, (UUID, uuid.UUID)):
            return str(value)
        if isinstance(value, Decimal):
            return float(value)
        if hasattr(value, "value"):
            return value.value
        return value

    @staticmethod
    def _mask_value(value):
        if isinstance(value, str):
            if len(value) <= 2:
                return "*" * len(value)
            return value[0] + ("*" * (len(value) - 2)) + value[-1]
        return "***"

    def _execute_retry_task(self, task: RetryTask) -> None:
        if task.task_type == "export_job":
            org_id = UUID(task.payload["organization_id"])
            job_id = UUID(task.payload["job_id"])
            self.execute_export_job(org_id, job_id)
        elif task.task_type == "import_batch":
            raise RuntimeError("Import retry is not implemented")
        else:
            raise RuntimeError("Unknown retry task type")
