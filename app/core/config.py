import os
from pathlib import Path

from pydantic import BaseModel


class Settings(BaseModel):
    app_name: str = "Medical Ops Governance API"
    jwt_secret: str
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 60
    reset_token_expire_minutes: int = 30
    enforce_https: bool = True
    allow_insecure_localhost: bool = True
    field_encryption_key: str | None = None
    workflow_attachment_storage_dir: str = str(Path("storage") / "workflow_attachments")
    workflow_attachment_max_size_mb: int = 20


def _load_settings() -> Settings:
    jwt_secret = os.getenv("JWT_SECRET")
    if not jwt_secret:
        raise RuntimeError("JWT_SECRET environment variable is required")
    return Settings(
        jwt_secret=jwt_secret,
        enforce_https=_get_bool("ENFORCE_HTTPS", True),
        allow_insecure_localhost=_get_bool("ALLOW_INSECURE_LOCALHOST", True),
        field_encryption_key=os.getenv("FIELD_ENCRYPTION_KEY"),
        workflow_attachment_storage_dir=os.getenv(
            "WORKFLOW_ATTACHMENT_STORAGE_DIR",
            str(Path("storage") / "workflow_attachments"),
        ),
        workflow_attachment_max_size_mb=int(os.getenv("WORKFLOW_ATTACHMENT_MAX_SIZE_MB", "20")),
    )


def _get_bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


settings = _load_settings()
