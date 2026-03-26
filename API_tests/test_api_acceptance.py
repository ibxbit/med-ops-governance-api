import os
import time
import uuid

import requests


BASE_URL = os.getenv("API_BASE_URL", "http://localhost:8000")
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
    user_id = reg.json()["user_id"]

    login = HTTP.post(
        f"{BASE_URL}/auth/login",
        json={"username": username, "password": password},
        timeout=10,
    )
    assert login.status_code == 200, login.text
    token = login.json()["access_token"]
    return {"username": username, "password": password, "token": token, "user_id": user_id}


def _create_org(token: str, prefix: str) -> tuple[str, str]:
    org_code = f"{prefix}{uuid.uuid4().hex[:6]}"
    create_org = HTTP.post(
        f"{BASE_URL}/organizations",
        headers=_auth_headers(token),
        json={"name": f"Org-{uuid.uuid4().hex[:6]}", "code": org_code},
        timeout=10,
    )
    assert create_org.status_code == 201, create_org.text
    return create_org.json()["id"], org_code


def _create_single_approver_definition(token: str, org_id: str, approver_user_id: str, name_prefix: str, next_on_reject: str | None):
    definition = {
        "process_type": "resource_application",
        "name": f"{name_prefix}-{uuid.uuid4().hex[:6]}",
        "version": 1,
        "sla_hours": 48,
        "definition_json": {
            "nodes": [
                {"node_key": "start", "node_type": "start", "next_on_approve": "approve", "order_no": 1},
                {
                    "node_key": "approve",
                    "node_type": "approval",
                    "display_name": "Approve",
                    "approver_rule": {"mode": "user_ids", "user_ids": [approver_user_id]},
                    "sign_policy": "any_one",
                    "next_on_approve": "end",
                    "next_on_reject": next_on_reject,
                    "order_no": 2,
                },
                {"node_key": "end", "node_type": "end", "display_name": "End", "order_no": 3},
            ]
        },
    }
    created = HTTP.post(
        f"{BASE_URL}/workflow/definitions",
        headers=_auth_headers(token),
        params={"organization_id": org_id},
        json=definition,
        timeout=10,
    )
    assert created.status_code == 201, created.text


def test_auth_register_login_happy_path_and_401_unauthenticated():
    _wait_for_health()
    _register_and_login("happy")

    unauth = HTTP.post(
        f"{BASE_URL}/organizations",
        json={"name": f"Org-{uuid.uuid4().hex[:6]}", "code": f"C{uuid.uuid4().hex[:6]}"},
        timeout=10,
    )
    assert unauth.status_code == 401


def test_password_recovery_response_does_not_leak_token():
    _wait_for_health()
    account = _register_and_login("recover")

    recovery = HTTP.post(
        f"{BASE_URL}/auth/password/recovery",
        json={"username_or_email": account["username"]},
        timeout=10,
    )
    assert recovery.status_code == 200, recovery.text
    body = recovery.json()
    assert body.get("message") == "If the account exists, a recovery token has been sent"
    assert "recovery_token" not in body


def test_revoked_token_rejected():
    _wait_for_health()
    account = _register_and_login("revoke")
    headers = _auth_headers(account["token"])
    logout = HTTP.post(f"{BASE_URL}/auth/logout", headers=headers, timeout=10)
    assert logout.status_code == 200

    denied = HTTP.post(
        f"{BASE_URL}/organizations",
        headers=headers,
        json={"name": f"Org-{uuid.uuid4().hex[:6]}", "code": f"X{uuid.uuid4().hex[:6]}"},
        timeout=10,
    )
    assert denied.status_code == 401


def test_403_unauthorized_role_scheduler():
    _wait_for_health()
    account = _register_and_login("norole")
    headers = _auth_headers(account["token"])
    res = HTTP.post(f"{BASE_URL}/workflow/scheduler/run", headers=headers, timeout=10)
    assert res.status_code == 403


def test_workflow_idempotent_submit_duplicate_behavior():
    _wait_for_health()
    account = _register_and_login("idem")
    headers = _auth_headers(account["token"])

    org_id, _ = _create_org(account["token"], "I")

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
    def_res = HTTP.post(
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
    s1 = HTTP.post(f"{BASE_URL}/workflow/submit", headers=headers, json=submit_payload, timeout=10)
    s2 = HTTP.post(f"{BASE_URL}/workflow/submit", headers=headers, json=submit_payload, timeout=10)
    assert s1.status_code == 200, s1.text
    assert s2.status_code == 200, s2.text
    assert s1.json()["process_instance_id"] == s2.json()["process_instance_id"]
    assert s2.json()["idempotent_hit"] is True


def test_governance_import_validation_error_path_and_export_execution_path():
    _wait_for_health()
    account = _register_and_login("gov")
    headers = _auth_headers(account["token"])

    org_id, _ = _create_org(account["token"], "G")

    dict_res = HTTP.post(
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

    bad_import = HTTP.post(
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

    tpl = HTTP.post(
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

    create_job = HTTP.post(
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

    run_job = HTTP.post(
        f"{BASE_URL}/governance/exports/jobs/{job_id}/run",
        headers=headers,
        params={"organization_id": org_id},
        timeout=10,
    )
    assert run_job.status_code == 200, run_job.text
    assert run_job.json()["status"] == "succeeded"


def test_cross_tenant_data_isolation_prevents_org_b_access():
    _wait_for_health()
    user_a = _register_and_login("tenant_a")
    user_b = _register_and_login("tenant_b")

    _, _ = _create_org(user_a["token"], "TA")
    org_b, _ = _create_org(user_b["token"], "TB")

    template = HTTP.post(
        f"{BASE_URL}/governance/exports/templates",
        headers=_auth_headers(user_b["token"]),
        json={
            "organization_id": org_b,
            "name": f"cross-{uuid.uuid4().hex[:6]}",
            "resource": "appointments",
            "whitelist_fields": ["appointment_number", "patient_name", "doctor_name"],
            "role_desensitization_rules": {
                "administrator": {"mask_fields": []},
                "reviewer": {"mask_fields": []},
                "general_user": {"mask_fields": []},
                "auditor": {"mask_fields": []},
            },
        },
        timeout=10,
    )
    assert template.status_code == 201, template.text
    template_id = template.json()["template_id"]

    create_job = HTTP.post(
        f"{BASE_URL}/governance/exports/jobs",
        headers=_auth_headers(user_b["token"]),
        json={
            "organization_id": org_b,
            "template_id": template_id,
            "query_payload": {},
            "selected_fields": ["appointment_number"],
        },
        timeout=10,
    )
    assert create_job.status_code == 201, create_job.text
    job_id = create_job.json()["job_id"]

    unauthorized = HTTP.post(
        f"{BASE_URL}/governance/exports/jobs/{job_id}/run",
        headers=_auth_headers(user_a["token"]),
        params={"organization_id": org_b},
        timeout=10,
    )
    assert unauthorized.status_code == 403


def test_object_level_ownership_blocks_user_a_action_on_user_b_task():
    _wait_for_health()
    user_a = _register_and_login("owner_a")
    user_b = _register_and_login("owner_b")

    org_id, org_code = _create_org(user_a["token"], "OWN")
    join = HTTP.post(
        f"{BASE_URL}/organizations/join",
        headers=_auth_headers(user_b["token"]),
        json={"organization_code": org_code},
        timeout=10,
    )
    assert join.status_code == 200, join.text

    definition = {
        "process_type": "resource_application",
        "name": "OwnerCheckFlow",
        "version": 1,
        "sla_hours": 48,
        "definition_json": {
            "nodes": [
                {"node_key": "start", "node_type": "start", "next_on_approve": "approve_by_b", "order_no": 1},
                {
                    "node_key": "approve_by_b",
                    "node_type": "approval",
                    "display_name": "Approval by User B",
                    "approver_rule": {"mode": "user_ids", "user_ids": [user_b["user_id"]]},
                    "sign_policy": "any_one",
                    "next_on_approve": "end",
                    "next_on_reject": None,
                    "order_no": 2,
                },
                {
                    "node_key": "end",
                    "node_type": "end",
                    "display_name": "End",
                    "order_no": 3,
                },
            ]
        },
    }
    create_definition = HTTP.post(
        f"{BASE_URL}/workflow/definitions",
        headers=_auth_headers(user_a["token"]),
        params={"organization_id": org_id},
        json=definition,
        timeout=10,
    )
    assert create_definition.status_code == 201, create_definition.text

    submitted = HTTP.post(
        f"{BASE_URL}/workflow/submit",
        headers=_auth_headers(user_a["token"]),
        json={
            "organization_id": org_id,
            "process_type": "resource_application",
            "business_number": f"OWN-{uuid.uuid4().hex[:8]}",
            "submitted_payload": {"reason": "ownership-check"},
        },
        timeout=10,
    )
    assert submitted.status_code == 200, submitted.text
    process_instance_id = submitted.json()["process_instance_id"]

    tasks = HTTP.get(
        f"{BASE_URL}/workflow/tasks",
        headers=_auth_headers(user_a["token"]),
        params={"organization_id": org_id, "process_instance_id": process_instance_id},
        timeout=10,
    )
    assert tasks.status_code == 200, tasks.text
    rows = tasks.json()
    assert len(rows) >= 1
    task_id = rows[0]["id"]

    unauthorized = HTTP.post(
        f"{BASE_URL}/workflow/tasks/action",
        headers=_auth_headers(user_a["token"]),
        params={"organization_id": org_id},
        json={"task_id": task_id, "action": "approve", "comment": "should fail", "attachments": []},
        timeout=10,
    )
    assert unauthorized.status_code == 400
    assert "not assigned" in unauthorized.text.lower()


def test_workflow_e2e_approval_chain_reaches_final_completion():
    _wait_for_health()
    user = _register_and_login("chain_ok")
    org_id, _ = _create_org(user["token"], "E2E")
    _create_single_approver_definition(
        token=user["token"],
        org_id=org_id,
        approver_user_id=user["user_id"],
        name_prefix="ChainApprove",
        next_on_reject=None,
    )

    business_no = f"FLOW-{uuid.uuid4().hex[:8]}"
    submitted = HTTP.post(
        f"{BASE_URL}/workflow/submit",
        headers=_auth_headers(user["token"]),
        json={
            "organization_id": org_id,
            "process_type": "resource_application",
            "business_number": business_no,
            "submitted_payload": {"scenario": "e2e-approve"},
        },
        timeout=10,
    )
    assert submitted.status_code == 200, submitted.text
    process_instance_id = submitted.json()["process_instance_id"]

    tasks = HTTP.get(
        f"{BASE_URL}/workflow/tasks",
        headers=_auth_headers(user["token"]),
        params={"organization_id": org_id, "process_instance_id": process_instance_id},
        timeout=10,
    )
    assert tasks.status_code == 200, tasks.text
    task_id = tasks.json()[0]["id"]

    approved = HTTP.post(
        f"{BASE_URL}/workflow/tasks/action",
        headers=_auth_headers(user["token"]),
        params={"organization_id": org_id},
        json={"task_id": task_id, "action": "approve", "comment": "approved", "attachments": []},
        timeout=10,
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "approved"

    replay = HTTP.post(
        f"{BASE_URL}/workflow/submit",
        headers=_auth_headers(user["token"]),
        json={
            "organization_id": org_id,
            "process_type": "resource_application",
            "business_number": business_no,
            "submitted_payload": {"scenario": "e2e-approve"},
        },
        timeout=10,
    )
    assert replay.status_code == 200, replay.text
    assert replay.json()["idempotent_hit"] is True
    assert replay.json()["status"] == "approved"


def test_workflow_e2e_exception_and_rejection_paths():
    _wait_for_health()
    user = _register_and_login("chain_reject")
    org_id, _ = _create_org(user["token"], "E2R")
    _create_single_approver_definition(
        token=user["token"],
        org_id=org_id,
        approver_user_id=user["user_id"],
        name_prefix="ChainReject",
        next_on_reject=None,
    )

    business_no = f"FLOW-{uuid.uuid4().hex[:8]}"
    submitted = HTTP.post(
        f"{BASE_URL}/workflow/submit",
        headers=_auth_headers(user["token"]),
        json={
            "organization_id": org_id,
            "process_type": "resource_application",
            "business_number": business_no,
            "submitted_payload": {"scenario": "e2e-reject"},
        },
        timeout=10,
    )
    assert submitted.status_code == 200, submitted.text
    process_instance_id = submitted.json()["process_instance_id"]

    tasks = HTTP.get(
        f"{BASE_URL}/workflow/tasks",
        headers=_auth_headers(user["token"]),
        params={"organization_id": org_id, "process_instance_id": process_instance_id},
        timeout=10,
    )
    assert tasks.status_code == 200, tasks.text
    task_id = tasks.json()[0]["id"]

    invalid_action = HTTP.post(
        f"{BASE_URL}/workflow/tasks/action",
        headers=_auth_headers(user["token"]),
        params={"organization_id": org_id},
        json={"task_id": task_id, "action": "escalate", "comment": "invalid", "attachments": []},
        timeout=10,
    )
    assert invalid_action.status_code == 400
    assert "unsupported task action" in invalid_action.text.lower()

    rejected = HTTP.post(
        f"{BASE_URL}/workflow/tasks/action",
        headers=_auth_headers(user["token"]),
        params={"organization_id": org_id},
        json={"task_id": task_id, "action": "reject", "comment": "rejected", "attachments": []},
        timeout=10,
    )
    assert rejected.status_code == 200, rejected.text
    assert rejected.json()["status"] == "rejected"

    replay = HTTP.post(
        f"{BASE_URL}/workflow/submit",
        headers=_auth_headers(user["token"]),
        json={
            "organization_id": org_id,
            "process_type": "resource_application",
            "business_number": business_no,
            "submitted_payload": {"scenario": "e2e-reject"},
        },
        timeout=10,
    )
    assert replay.status_code == 200, replay.text
    assert replay.json()["idempotent_hit"] is True
    assert replay.json()["status"] == "rejected"
