import os
import time
import uuid

import requests


BASE_URL = os.getenv("API_BASE_URL", "http://localhost:8000")


def _wait_for_health(timeout_seconds: int = 60):
    end = time.time() + timeout_seconds
    while time.time() < end:
        try:
            res = requests.get(f"{BASE_URL}/health", timeout=3)
            if res.status_code == 200:
                return
        except Exception:
            pass
        time.sleep(1)
    raise RuntimeError("API did not become healthy in time")


def _register_and_login(prefix: str):
    username = f"{prefix}_{uuid.uuid4().hex[:8]}"
    email = f"{username}@local.test"
    password = "abc12345"
    reg = requests.post(
        f"{BASE_URL}/auth/register",
        json={"username": username, "email": email, "password": password},
        timeout=10,
    )
    assert reg.status_code == 201, reg.text

    login = requests.post(
        f"{BASE_URL}/auth/login",
        json={"username": username, "password": password},
        timeout=10,
    )
    assert login.status_code == 200, login.text
    token = login.json()["access_token"]
    return username, password, token


def test_auth_register_login_happy_path_and_401_unauthenticated():
    _wait_for_health()
    _register_and_login("happy")

    unauth = requests.post(
        f"{BASE_URL}/organizations",
        json={"name": f"Org-{uuid.uuid4().hex[:6]}", "code": f"C{uuid.uuid4().hex[:6]}"},
        timeout=10,
    )
    assert unauth.status_code == 401


def test_revoked_token_rejected():
    _wait_for_health()
    _, _, token = _register_and_login("revoke")
    headers = {"Authorization": f"Bearer {token}"}
    logout = requests.post(f"{BASE_URL}/auth/logout", headers=headers, timeout=10)
    assert logout.status_code == 200

    denied = requests.post(
        f"{BASE_URL}/organizations",
        headers=headers,
        json={"name": f"Org-{uuid.uuid4().hex[:6]}", "code": f"X{uuid.uuid4().hex[:6]}"},
        timeout=10,
    )
    assert denied.status_code == 401


def test_403_unauthorized_role_scheduler():
    _wait_for_health()
    _, _, token = _register_and_login("norole")
    headers = {"Authorization": f"Bearer {token}"}
    res = requests.post(f"{BASE_URL}/workflow/scheduler/run", headers=headers, timeout=10)
    assert res.status_code == 403


def test_workflow_idempotent_submit_duplicate_behavior():
    _wait_for_health()
    _, _, token = _register_and_login("idem")
    headers = {"Authorization": f"Bearer {token}"}

    org_code = f"I{uuid.uuid4().hex[:6]}"
    create_org = requests.post(
        f"{BASE_URL}/organizations",
        headers=headers,
        json={"name": f"Org-{uuid.uuid4().hex[:6]}", "code": org_code},
        timeout=10,
    )
    assert create_org.status_code == 201, create_org.text
    org_id = create_org.json()["id"]

    definition = {
        "process_type": "resource_application",
        "name": "R1",
        "version": 1,
        "sla_hours": 48,
        "definition_json": {
            "nodes": [
                {"node_key": "start", "node_type": "start", "next_on_approve": "end", "order_no": 1},
                {
                    "node_key": "end",
                    "node_type": "end",
                    "display_name": "End",
                    "approver_rule": {"mode": "user_ids", "user_ids": []},
                    "order_no": 2,
                },
            ]
        },
    }
    def_res = requests.post(
        f"{BASE_URL}/workflow/definitions",
        headers=headers,
        params={"organization_id": org_id},
        json=definition,
        timeout=10,
    )
    assert def_res.status_code == 201, def_res.text

    business_no = f"B-{uuid.uuid4().hex[:8]}"
    submit_payload = {
        "organization_id": org_id,
        "process_type": "resource_application",
        "business_number": business_no,
        "submitted_payload": {"k": "v"},
    }
    s1 = requests.post(f"{BASE_URL}/workflow/submit", headers=headers, json=submit_payload, timeout=10)
    s2 = requests.post(f"{BASE_URL}/workflow/submit", headers=headers, json=submit_payload, timeout=10)
    assert s1.status_code == 200, s1.text
    assert s2.status_code == 200, s2.text
    assert s1.json()["process_instance_id"] == s2.json()["process_instance_id"]
    assert s2.json()["idempotent_hit"] is True


def test_governance_import_validation_error_path_and_export_execution_path():
    _wait_for_health()
    _, _, token = _register_and_login("gov")
    headers = {"Authorization": f"Bearer {token}"}

    org_code = f"G{uuid.uuid4().hex[:6]}"
    create_org = requests.post(
        f"{BASE_URL}/organizations",
        headers=headers,
        json={"name": f"Org-{uuid.uuid4().hex[:6]}", "code": org_code},
        timeout=10,
    )
    assert create_org.status_code == 201, create_org.text
    org_id = create_org.json()["id"]

    dict_res = requests.post(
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
    assert dict_res.status_code == 200, dict_res.text

    bad_import = requests.post(
        f"{BASE_URL}/governance/imports/batches",
        headers=headers,
        json={
            "organization_id": org_id,
            "batch_number": f"BN-{uuid.uuid4().hex[:6]}",
            "dataset": "patients",
            "source_file_path": "/tmp/p.csv",
            "rows": [{"name": "Alice"}],
        },
        timeout=10,
    )
    assert bad_import.status_code == 201, bad_import.text
    assert bad_import.json()["error_rows"] >= 1

    tpl = requests.post(
        f"{BASE_URL}/governance/exports/templates",
        headers=headers,
        json={
            "organization_id": org_id,
            "name": f"t-{uuid.uuid4().hex[:6]}",
            "resource": "patients",
            "whitelist_fields": ["id", "name", "phone", "id_card"],
            "role_desensitization_rules": {
                "administrator": {"mask_fields": []},
                "reviewer": {"mask_fields": ["phone", "id_card"]},
                "general_user": {"mask_fields": ["phone", "id_card"]},
                "auditor": {"mask_fields": ["phone", "id_card"]},
            },
        },
        timeout=10,
    )
    assert tpl.status_code == 201, tpl.text
    template_id = tpl.json()["template_id"]

    create_job = requests.post(
        f"{BASE_URL}/governance/exports/jobs",
        headers=headers,
        json={
            "organization_id": org_id,
            "template_id": template_id,
            "query_payload": {},
            "selected_fields": ["id", "name", "phone"],
        },
        timeout=10,
    )
    assert create_job.status_code == 201, create_job.text
    job_id = create_job.json()["job_id"]

    run_job = requests.post(
        f"{BASE_URL}/governance/exports/jobs/{job_id}/run",
        headers=headers,
        params={"organization_id": org_id},
        timeout=10,
    )
    assert run_job.status_code == 200, run_job.text
    assert run_job.json()["status"] == "succeeded"
