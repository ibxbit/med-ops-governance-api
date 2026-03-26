from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.routes.auth import router as auth_router
from app.api.routes.analytics import router as analytics_router
from app.api.routes.governance import router as governance_router
from app.api.routes.organizations import router as organizations_router
from app.api.routes.permissions import router as permissions_router
from app.api.routes.workflow import router as workflow_router
from app.middleware.audit import AuditTrailMiddleware
from app.middleware.https import EnforceHTTPSMiddleware
from app.db.base import Base
from app.db.session import engine

app = FastAPI(title="Medical Operations and Process Governance API")
app.add_middleware(AuditTrailMiddleware)
app.add_middleware(EnforceHTTPSMiddleware)


@app.on_event("startup")
def startup() -> None:
    Base.metadata.create_all(bind=engine)


@app.exception_handler(StarletteHTTPException)
def http_exception_handler(_, exc: StarletteHTTPException):
    detail = exc.detail
    if isinstance(detail, dict):
        payload = detail
    else:
        payload = {"code": "HTTP_ERROR", "message": str(detail)}
    return JSONResponse(status_code=exc.status_code, content={"detail": payload})


@app.exception_handler(RequestValidationError)
def validation_exception_handler(_, exc: RequestValidationError):
    return JSONResponse(
        status_code=422,
        content={
            "detail": {
                "code": "VALIDATION_ERROR",
                "message": "Request validation failed",
                "errors": exc.errors(),
            }
        },
    )

app.include_router(auth_router)
app.include_router(analytics_router)
app.include_router(governance_router)
app.include_router(organizations_router)
app.include_router(permissions_router)
app.include_router(workflow_router)


@app.get("/health")
def health():
    return {"status": "ok"}
