import json
import logging
import time
import uuid

from fastapi import Request
from starlette.middleware.base import BaseHTTPMiddleware

from app.core.audit import append_audit_log
from app.core.security import decode_token
from app.db.session import SessionLocal

logger = logging.getLogger(__name__)


class AuditTrailMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        body = await request.body()
        request = self._clone_with_body(request, body)

        started = time.perf_counter()
        status_code = 500
        response = None
        try:
            response = await call_next(request)
            status_code = response.status_code
            return response
        finally:
            elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
            self._persist_audit_log(request, body, status_code, elapsed_ms)

    def _persist_audit_log(self, request: Request, body: bytes, status_code: int, elapsed_ms: float) -> None:
        actor_user_id = self._extract_actor_user_id(request)
        organization_id = self._extract_organization_id(request, body)
        payload = {
            "method": request.method,
            "path": request.url.path,
            "query": request.url.query,
            "status_code": status_code,
            "elapsed_ms": elapsed_ms,
            "client_ip": request.client.host if request.client else None,
            "user_agent": request.headers.get("user-agent"),
        }
        outcome = "success" if status_code < 400 else "failure"

        db = SessionLocal()
        try:
            append_audit_log(
                db,
                event_type="http_request",
                action=request.method,
                resource=request.url.path,
                outcome=outcome,
                payload=payload,
                organization_id=organization_id,
                actor_user_id=actor_user_id,
            )
            db.commit()
        except Exception:
            db.rollback()
            logger.exception("Failed to persist audit log for request path=%s", request.url.path)
        finally:
            db.close()

    @staticmethod
    def _clone_with_body(request: Request, body: bytes) -> Request:
        sent = False

        async def receive():
            nonlocal sent
            if sent:
                return {"type": "http.request", "body": b"", "more_body": False}
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}

        return Request(request.scope, receive)

    @staticmethod
    def _extract_actor_user_id(request: Request) -> uuid.UUID | None:
        auth_header = request.headers.get("authorization", "")
        if not auth_header.startswith("Bearer "):
            return None
        token = auth_header.replace("Bearer ", "", 1)
        try:
            payload = decode_token(token)
        except Exception:
            return None
        return AuditTrailMiddleware._safe_uuid(payload.get("sub"))

    @staticmethod
    def _extract_organization_id(request: Request, body: bytes) -> uuid.UUID | None:
        query_org = request.query_params.get("organization_id")
        if query_org:
            parsed = AuditTrailMiddleware._safe_uuid(query_org)
            if parsed is not None:
                return parsed

        content_type = request.headers.get("content-type", "").lower()
        if "application/json" not in content_type or not body:
            return None
        try:
            payload = json.loads(body.decode("utf-8"))
        except Exception:
            return None
        if not isinstance(payload, dict):
            return None
        return AuditTrailMiddleware._safe_uuid(payload.get("organization_id"))

    @staticmethod
    def _safe_uuid(value) -> uuid.UUID | None:
        if value is None:
            return None
        try:
            return uuid.UUID(str(value))
        except (TypeError, ValueError):
            return None
