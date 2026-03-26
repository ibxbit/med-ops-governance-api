import hashlib
import json
import uuid
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.audit import AuditLog


def append_audit_log(
    db: Session,
    *,
    event_type: str,
    action: str,
    resource: str,
    outcome: str,
    payload: dict,
    organization_id: uuid.UUID | None = None,
    actor_user_id: uuid.UUID | None = None,
) -> AuditLog:
    previous = db.scalar(
        select(AuditLog)
        .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
        .limit(1)
    )
    previous_hash = previous.entry_hash if previous else None

    normalized_payload = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "event_type": event_type,
        "action": action,
        "resource": resource,
        "outcome": outcome,
        "payload": payload,
        "organization_id": str(organization_id) if organization_id else None,
        "actor_user_id": str(actor_user_id) if actor_user_id else None,
        "previous_hash": previous_hash,
    }
    digest_input = json.dumps(normalized_payload, sort_keys=True, separators=(",", ":"), default=str)
    entry_hash = hashlib.sha256(digest_input.encode("utf-8")).hexdigest()

    log = AuditLog(
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        event_type=event_type,
        action=action,
        resource=resource,
        outcome=outcome,
        payload=payload,
        previous_hash=previous_hash,
        entry_hash=entry_hash,
    )
    db.add(log)
    return log
