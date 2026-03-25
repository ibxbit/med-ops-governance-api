from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from app.models.analytics import (
    ActivityEvent,
    AggregationRun,
    Appointment,
    AttendanceRecord,
    Doctor,
    ExpenseFact,
    MessageDelivery,
    MetricSnapshot,
    Patient,
    ReportDefinition,
    ReportExecution,
    WorkOrderFact,
)


class AnalyticsService:
    def __init__(self, db: Session):
        self.db = db

    def refresh_metrics(self, organization_id: UUID, start_at: datetime, end_at: datetime) -> int:
        run = AggregationRun(
            organization_id=organization_id,
            job_type="dashboard_snapshot",
            status="running",
            started_at=datetime.now(timezone.utc),
            rows_written=0,
        )
        self.db.add(run)
        self.db.flush()

        rows_written = 0

        activity_count = self.db.scalar(
            select(func.count()).select_from(ActivityEvent).where(
                and_(
                    ActivityEvent.organization_id == organization_id,
                    ActivityEvent.occurred_at >= start_at,
                    ActivityEvent.occurred_at < end_at,
                )
            )
        ) or 0
        rows_written += self._upsert_metric(organization_id, "activity_count", start_at, end_at, float(activity_count), {})

        delivered_count = self.db.scalar(
            select(func.count()).select_from(MessageDelivery).where(
                and_(
                    MessageDelivery.organization_id == organization_id,
                    MessageDelivery.sent_at >= start_at,
                    MessageDelivery.sent_at < end_at,
                    MessageDelivery.delivery_status == "delivered",
                )
            )
        ) or 0
        sent_count = self.db.scalar(
            select(func.count()).select_from(MessageDelivery).where(
                and_(
                    MessageDelivery.organization_id == organization_id,
                    MessageDelivery.sent_at >= start_at,
                    MessageDelivery.sent_at < end_at,
                )
            )
        ) or 0
        reach_rate = float(delivered_count / sent_count) if sent_count > 0 else 0.0
        rows_written += self._upsert_metric(organization_id, "message_reach_rate", start_at, end_at, reach_rate, {})

        anomaly_count = self.db.scalar(
            select(func.count()).select_from(AttendanceRecord).where(
                and_(
                    AttendanceRecord.organization_id == organization_id,
                    AttendanceRecord.scheduled_at >= start_at,
                    AttendanceRecord.scheduled_at < end_at,
                    AttendanceRecord.is_anomaly.is_(True),
                )
            )
        ) or 0
        rows_written += self._upsert_metric(
            organization_id,
            "attendance_anomaly_count",
            start_at,
            end_at,
            float(anomaly_count),
            {},
        )

        total_workorders = self.db.scalar(
            select(func.count()).select_from(WorkOrderFact).where(
                and_(
                    WorkOrderFact.organization_id == organization_id,
                    WorkOrderFact.created_at >= start_at,
                    WorkOrderFact.created_at < end_at,
                )
            )
        ) or 0
        within_sla = self.db.scalar(
            select(func.count()).select_from(WorkOrderFact).where(
                and_(
                    WorkOrderFact.organization_id == organization_id,
                    WorkOrderFact.created_at >= start_at,
                    WorkOrderFact.created_at < end_at,
                    WorkOrderFact.resolved_at.is_not(None),
                    WorkOrderFact.resolved_at <= WorkOrderFact.sla_deadline,
                )
            )
        ) or 0
        sla_rate = float(within_sla / total_workorders) if total_workorders > 0 else 0.0
        rows_written += self._upsert_metric(organization_id, "work_order_sla_rate", start_at, end_at, sla_rate, {})

        run.status = "success"
        run.rows_written = rows_written
        run.ended_at = datetime.now(timezone.utc)
        self.db.commit()
        return rows_written

    def dashboard(self, organization_id: UUID, start_at: datetime, end_at: datetime) -> list[MetricSnapshot]:
        return self.db.scalars(
            select(MetricSnapshot).where(
                and_(
                    MetricSnapshot.organization_id == organization_id,
                    MetricSnapshot.bucket_start >= start_at,
                    MetricSnapshot.bucket_end <= end_at,
                )
            )
        ).all()

    def search(
        self,
        organization_id: UUID,
        domain: str,
        filters: list[dict],
        keyword: str | None,
        sort: list[dict],
        page: int,
        page_size: int,
    ) -> tuple[int, list[dict]]:
        domain_map = {
            "appointments": Appointment,
            "patients": Patient,
            "doctors": Doctor,
            "expenses": ExpenseFact,
        }
        model = domain_map.get(domain)
        if model is None:
            raise ValueError("Unsupported domain")

        query = select(model).where(model.organization_id == organization_id)

        for clause in filters:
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

        if keyword:
            if domain == "appointments":
                query = query.where(
                    (Appointment.patient_name.ilike(f"%{keyword}%")) | (Appointment.doctor_name.ilike(f"%{keyword}%"))
                )
            elif domain == "expenses":
                query = query.where(ExpenseFact.expense_number.ilike(f"%{keyword}%"))

        for item in sort:
            field = item.get("field")
            direction = item.get("direction", "asc")
            column = getattr(model, field, None)
            if column is None:
                continue
            query = query.order_by(column.desc() if direction == "desc" else column.asc())

        total = self.db.scalar(select(func.count()).select_from(query.subquery())) or 0
        rows = self.db.scalars(query.offset((page - 1) * page_size).limit(page_size)).all()

        items: list[dict] = []
        for row in rows:
            data = {k: v for k, v in row.__dict__.items() if not k.startswith("_")}
            items.append(data)
        return total, items

    def create_report_definition(
        self,
        organization_id: UUID,
        owner_user_id: UUID,
        name: str,
        description: str | None,
        data_scope: str,
        definition_json: dict,
        schedule_cron: str | None,
        is_public: bool,
    ) -> ReportDefinition:
        report = ReportDefinition(
            organization_id=organization_id,
            owner_user_id=owner_user_id,
            name=name,
            description=description,
            data_scope=data_scope,
            definition_json=definition_json,
            schedule_cron=schedule_cron,
            is_public=is_public,
        )
        self.db.add(report)
        self.db.commit()
        self.db.refresh(report)
        return report

    def run_report(self, organization_id: UUID, report_definition_id: UUID, parameters: dict) -> ReportExecution:
        report = self.db.scalar(
            select(ReportDefinition).where(
                and_(
                    ReportDefinition.id == report_definition_id,
                    ReportDefinition.organization_id == organization_id,
                )
            )
        )
        if report is None:
            raise ValueError("Report definition not found")

        started = datetime.now(timezone.utc)
        execution = ReportExecution(
            organization_id=organization_id,
            report_definition_id=report_definition_id,
            status="running",
            parameters=parameters,
            started_at=started,
            row_count=0,
            result_snapshot={},
        )
        self.db.add(execution)
        self.db.flush()

        scope = report.data_scope
        if scope == "appointments":
            count = self.db.scalar(
                select(func.count()).select_from(Appointment).where(Appointment.organization_id == organization_id)
            ) or 0
            execution.row_count = count
            execution.result_snapshot = {"scope": scope, "count": count}
        elif scope == "expenses":
            amount_sum = self.db.scalar(
                select(func.coalesce(func.sum(ExpenseFact.amount), 0)).where(ExpenseFact.organization_id == organization_id)
            ) or 0
            execution.row_count = 1
            execution.result_snapshot = {"scope": scope, "sum_amount": float(amount_sum)}
        else:
            execution.row_count = 0
            execution.result_snapshot = {"scope": scope, "note": "scope not yet implemented"}

        execution.status = "success"
        execution.finished_at = datetime.now(timezone.utc)
        self.db.commit()
        self.db.refresh(execution)
        return execution

    def _upsert_metric(
        self,
        organization_id: UUID,
        metric_key: str,
        bucket_start: datetime,
        bucket_end: datetime,
        metric_value: float,
        dimensions: dict,
    ) -> int:
        existing = self.db.scalar(
            select(MetricSnapshot).where(
                and_(
                    MetricSnapshot.organization_id == organization_id,
                    MetricSnapshot.metric_key == metric_key,
                    MetricSnapshot.bucket_start == bucket_start,
                    MetricSnapshot.bucket_end == bucket_end,
                )
            )
        )
        if existing is None:
            metric = MetricSnapshot(
                organization_id=organization_id,
                metric_key=metric_key,
                granularity="day",
                bucket_start=bucket_start,
                bucket_end=bucket_end,
                dimensions=dimensions,
                metric_value=metric_value,
            )
            self.db.add(metric)
        else:
            existing.metric_value = metric_value
            existing.dimensions = dimensions
            existing.calculated_at = datetime.now(timezone.utc)
        return 1
