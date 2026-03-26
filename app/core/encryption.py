import base64
import hashlib
from functools import lru_cache

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy.types import String, TypeDecorator

from app.core.config import settings


@lru_cache(maxsize=1)
def _get_fernet() -> Fernet:
    key_seed = settings.field_encryption_key or settings.jwt_secret
    key_bytes = hashlib.sha256(key_seed.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(key_bytes))


class EncryptedString(TypeDecorator[str]):
    impl = String
    cache_ok = True

    def process_bind_param(self, value, dialect):
        _ = dialect
        if value is None:
            return None
        if not isinstance(value, str):
            value = str(value)
        return _get_fernet().encrypt(value.encode("utf-8")).decode("utf-8")

    def process_result_value(self, value, dialect):
        _ = dialect
        if value is None:
            return None
        try:
            return _get_fernet().decrypt(value.encode("utf-8")).decode("utf-8")
        except (InvalidToken, UnicodeDecodeError):
            return value
