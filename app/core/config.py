import os

from pydantic import BaseModel


class Settings(BaseModel):
    app_name: str = "Medical Ops Governance API"
    jwt_secret: str
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 60
    reset_token_expire_minutes: int = 30


def _load_settings() -> Settings:
    jwt_secret = os.getenv("JWT_SECRET")
    if not jwt_secret:
        raise RuntimeError("JWT_SECRET environment variable is required")
    return Settings(jwt_secret=jwt_secret)


settings = _load_settings()
