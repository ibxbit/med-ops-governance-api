from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

from app.core.config import settings


class EnforceHTTPSMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        if not settings.enforce_https:
            return await call_next(request)

        if self._is_https(request):
            response = await call_next(request)
            response.headers["Strict-Transport-Security"] = "max-age=63072000; includeSubDomains; preload"
            return response

        return JSONResponse(
            status_code=400,
            content={
                "detail": {
                    "code": "HTTPS_REQUIRED",
                    "message": "HTTPS is required for all API requests",
                }
            },
        )

    @staticmethod
    def _is_https(request: Request) -> bool:
        hostname = (request.url.hostname or "").lower()
        if settings.allow_insecure_localhost and hostname in {"localhost", "127.0.0.1", "::1", "testserver"}:
            return True

        forwarded_proto = request.headers.get("x-forwarded-proto", "")
        if forwarded_proto:
            first = forwarded_proto.split(",", 1)[0].strip().lower()
            return first == "https"

        return request.url.scheme.lower() == "https"
