import os
import time
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import requests
from sqlalchemy import create_engine, text


BASE_URL = os.getenv("API_BASE_URL", "http://localhost:8000")
DB_URL = (
    os.getenv("AUDIT_API_DATABASE_URL")
    or os.getenv("DATABASE_URL")
    or "postgresql+psycopg://postgres:postgres@localhost:5432/medical_ops"
)
HTTP = requests.Session()
HTTP.headers.update({"X-Forwarded-Proto": "https"})


def _wait_for_health(timeout_seconds: int = 60):
    end = time.time() + timeout_seconds
    while time.time() < end:
        try:
            res = HTTP.get(f"{BASE_URL}/health", timeout=3)
            if res.status_code == 200:
                return
        except Exception:
            pass
        time.sleep(1)
    raise RuntimeError("API did not become healthy in time")


def _auth_headers(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _register_and_login(prefix: str) -> dict:
    username = f"{prefix}_{uuid.uuid4().hex[:8]}"
    email = f"{username}@local.test"
    password = "abc12345"
    reg = HTTP.post(
        f"{BASE_URL}/auth/register",
        json={"username": username, "email": email, "password": password},
        timeout=10,
    )
    assert reg.status_code == 201, reg.text

    login = HTTP.post(
        f"{BASE_URL}/auth/login",
        json={"username": username, "password": password},
        timeout=10,
    )
    assert login.status_code == 200, login.text
    return {"username": username, "password": password, "token": login.json()["access_token"]}


def _create_org(token: str, prefix: str) -> str:
    org_code = f"{prefix}{uuid.uuid4().hex[:6]}"
    created = HTTP.post(
        f"{BASE_URL}/organizations",
        headers=_auth_headers(token),
        json={"name": f"Org-{uuid.uuid4().hex[:6]}", "code": org_code},
        timeout=10,
    )
    assert created.status_code == 201, created.text
    return created.json()["id"]


def _fetch_versions_for_dataset(organization_id: str, dataset: str) -> list[dict]:
    engine = create_engine(DB_URL, pool_pre_ping=True)
    try:
        with engine.connect() as conn:
            rows = conn.execute(
                text(
                    """
                    SELECT CAST(id AS TEXT) AS id, version_number
                    FROM data_versions
                    WHERE organization_id = :organization_id
                      AND dataset = :dataset
                    ORDER BY version_number ASC
                    """
                ),
                {"organization_id": organization_id, "dataset": dataset},
            ).fetchall()
    except Exception as exc:
        pytest.skip(f"Skipping rollback API version verification because DB connection failed: {exc}")
    finally:
        engine.dispose()
    return [{"id": row[0], "version_number": row[1]} for row in rows]


def test_account_lockout_api_after_five_failed_attempts():
    _wait_for_health()
    account = _register_and_login("api_lock")

    for _ in range(5):
        failed = HTTP.post(
            f"{BASE_URL}/auth/login",
            json={"username": account["username"], "password": "wrong-password"},
            timeout=10,
        )
        assert failed.status_code == 400

    sixth = HTTP.post(
        f"{BASE_URL}/auth/login",
        json={"username": account["username"], "password": account["password"]},
        timeout=10,
    )
    assert sixth.status_code == 400, sixth.text
    detail = sixth.json().get("detail", {})
    message = detail.get("message", "") if isinstance(detail, dict) else str(detail)
    assert "Account locked until" in message


def test_analytics_dashboard_api_returns_expected_metric_keys():
    _wait_for_health()
    account = _register_and_login("api_dash")
    org_id = _create_org(account["token"], "AD")
    headers = _auth_headers(account["token"])

    end_at = datetime.now(timezone.utc)
    start_at = end_at - timedelta(days=1)
    payload = {
        "organization_id": org_id,
        "start_at": start_at.isoformat(),
        "end_at": end_at.isoformat(),
        "granularity": "day",
    }

    refreshed = HTTP.post(f"{BASE_URL}/analytics/dashboards/refresh", headers=headers, json=payload, timeout=10)
    assert refreshed.status_code == 200, refreshed.text

    queried = HTTP.post(f"{BASE_URL}/analytics/dashboards/query", headers=headers, json=payload, timeout=10)
    assert queried.status_code == 200, queried.text
    metrics = queried.json().get("metrics", [])
    keys = {item["metric_key"] for item in metrics}
    assert {"activity_count", "message_reach_rate", "attendance_anomaly_count", "work_order_sla_rate"}.issubset(keys)


def test_analytics_report_api_definition_and_run():
    _wait_for_health()
    account = _register_and_login("api_report")
    org_id = _create_org(account["token"], "AR")
    headers = _auth_headers(account["token"])

    created = HTTP.post(
        f"{BASE_URL}/analytics/reports/definitions",
        headers=headers,
        json={
            "organization_id": org_id,
            "name": f"report-{uuid.uuid4().hex[:6]}",
            "description": "audit report test",
            "data_scope": "appointments",
            "definition_json": {"widgets": []},
            "schedule_cron": None,
            "is_public": False,
        },
        timeout=10,
    )
    assert created.status_code == 201, created.text
    report_id = created.json()["id"]

    ran = HTTP.post(
        f"{BASE_URL}/analytics/reports/run",
        headers=headers,
        json={"organization_id": org_id, "report_definition_id": report_id, "parameters": {}},
        timeout=10,
    )
    assert ran.status_code == 200, ran.text
    body = ran.json()
    assert body["status"] == "success"
    assert body["execution_id"] is not None
    assert "result_snapshot" in body


def test_data_rollback_api_after_successful_imports():
    _wait_for_health()
    account = _register_and_login("api_rb")
    org_id = _create_org(account["token"], "RB")
    headers = _auth_headers(account["token"])

    upsert = HTTP.post(
        f"{BASE_URL}/governance/dictionary/upsert",
        headers=headers,
        json={
            "organization_id": org_id,
            "dataset": "patients",
            "field_name": "id_card",
            "field_type": "string",
            "required": True,
            "unique_key": True,
            "allowed_values": [],
        },
        timeout=10,
    )
    assert upsert.status_code == 200, upsert.text

    batch_1 = HTTP.post(
        f"{BASE_URL}/governance/imports/batches",
        headers=headers,
        json={
            "organization_id": org_id,
            "batch_number": f"RB-{uuid.uuid4().hex[:6]}",
            "dataset": "patients",
            "source_file_path": "/tmp/patients1.csv",
            "rows": [{"id_card": "ID-001"}],
        },
        timeout=10,
    )
    assert batch_1.status_code == 201, batch_1.text
    assert batch_1.json()["status"] in {"imported", "validated"}

    versions_after_first = _fetch_versions_for_dataset(org_id, "patients")
    assert len(versions_after_first) >= 1
    previous_version_id = versions_after_first[0]["id"]

    batch_2 = HTTP.post(
        f"{BASE_URL}/governance/imports/batches",
        headers=headers,
        json={
            "organization_id": org_id,
            "batch_number": f"RB-{uuid.uuid4().hex[:6]}",
            "dataset": "patients",
            "source_file_path": "/tmp/patients2.csv",
            "rows": [{"id_card": "ID-002"}],
        },
        timeout=10,
    )
    assert batch_2.status_code == 201, batch_2.text
    assert batch_2.json()["status"] in {"imported", "validated"}

    versions_before_rollback = _fetch_versions_for_dataset(org_id, "patients")
    assert len(versions_before_rollback) >= 2
    latest_before = versions_before_rollback[-1]["version_number"]

    rolled = HTTP.post(
        f"{BASE_URL}/governance/versions/rollback",
        headers=headers,
        json={
            "organization_id": org_id,
            "dataset": "patients",
            "target_version_id": previous_version_id,
            "reason": "audit rollback e2e",
        },
        timeout=10,
    )
    assert rolled.status_code == 200, rolled.text
    payload = rolled.json()
    assert payload["dataset"] == "patients"
    assert payload["status"] == "active"
    assert payload["version_number"] == latest_before + 1
