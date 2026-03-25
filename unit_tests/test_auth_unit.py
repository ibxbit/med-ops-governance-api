from app.core.security import get_password_hash, validate_password_policy, verify_password


def test_password_policy_valid():
    assert validate_password_policy("abc12345") is True


def test_password_policy_invalid_short():
    assert validate_password_policy("a1b2") is False


def test_hash_and_verify_roundtrip():
    raw = "abc12345"
    hashed = get_password_hash(raw)
    assert hashed != raw
    assert verify_password(raw, hashed) is True
