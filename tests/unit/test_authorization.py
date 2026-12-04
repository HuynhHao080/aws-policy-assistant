import json
import re
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml

from policy_assistant import app
from policy_assistant.authorization import route_rule
from tests.unit.test_documents import event, services, session  # noqa: F401
from tests.unit.test_public_app import request
from tests.unit.test_tickets import support  # noqa: F401


POLICY = "/admin/policies/AUTHZ"
FIELDS = {"title": "Test policy", "category": "Support", "content": "Synthetic policy.", "keywords": []}


def group(*names):
    return {"cognito:groups": list(names)}


def test_each_gateway_route_has_an_explicit_permission_except_health():
    class TemplateLoader(yaml.SafeLoader):
        pass

    TemplateLoader.add_constructor("!Sub", lambda loader, node: loader.construct_scalar(node))
    TemplateLoader.add_constructor("!Ref", lambda loader, node: loader.construct_scalar(node))
    TemplateLoader.add_constructor("!GetAtt", lambda loader, node: loader.construct_scalar(node))
    template_path = Path(__file__).resolve().parents[2] / "template.yaml"
    template = yaml.load(template_path.read_text(encoding="utf-8"), Loader=TemplateLoader)
    paths = template["Resources"]["PolicyAssistantApi"]["Properties"]["DefinitionBody"]["paths"]
    assert paths
    for path, operations in paths.items():
        concrete_path = re.sub(r"\{[^}]+\}", "synthetic-id", re.sub(r"\{(?:execution|case)_id\}", "a" * 32, path))
        for method, operation in operations.items():
            public = (method, path) == ("get", "/health")
            expected_authorizer = "NONE" if public else "PolicyAssistantAuthorizer"
            assert operation["security"] == [{expected_authorizer: []}]
            assert bool(route_rule(method.upper(), concrete_path)) == (not public), (method, path)
    assert route_rule("GET", "/admin/unregistered") is None
    assert route_rule("DELETE", "/admin/audit") is None


@pytest.mark.parametrize("path", ["/policies", "/me", "/documents", "/admin/audit"])
def test_missing_identity_is_rejected_before_backend_access(path):
    with patch.object(app, "_service") as backend:
        response = app.lambda_handler(event(path, user=None), None)
    assert response["statusCode"] == 401
    backend.assert_not_called()


@pytest.mark.parametrize("claims", [
    None, [], {"token_use": "id"}, {"sub": "   ", "token_use": "id"},
    {"sub": ["member"], "token_use": "id"}, {"sub": "member"},
    {"sub": "member", "token_use": "access"},
])
def test_invalid_or_wrong_token_type_is_unauthorized(claims):
    payload = event("/me")
    payload["requestContext"]["authorizer"]["jwt"]["claims"] = claims
    assert app.lambda_handler(payload, None)["statusCode"] == 401


@pytest.mark.parametrize("groups", [
    {"name": "security-auditors"}, [None, "security-auditors"],
    '[security-auditors, "extra"]', "unknown,security-auditors",
])
def test_malformed_or_unrecognized_group_claim_cannot_grant_audit_access(groups):
    payload = event("/admin/audit")
    payload["requestContext"]["authorizer"]["jwt"]["claims"]["cognito:groups"] = groups
    with patch.object(app, "_service") as backend:
        response = app.lambda_handler(payload, None)
    assert response["statusCode"] == 403
    backend.assert_not_called()


@pytest.mark.parametrize(("role", "method", "path", "data"), [
    ("viewers", "GET", "/admin/overview", None),
    ("support-operators", "PATCH", POLICY, {"action": "publish"}),
    ("support-operators", "PUT", POLICY, FIELDS),
    ("support-operators", "PATCH", "/admin/shop", {"action": "publish"}),
    ("policy-publishers", "GET", "/admin/audit", None),
    ("policy-publishers", "GET", "/admin/tickets", None),
    ("policy-publishers", "PUT", POLICY, FIELDS),
    ("policy-publishers", "DELETE", POLICY, None),
    ("security-auditors", "PATCH", POLICY, {"action": "publish"}),
    ("organization-admins", "GET", "/admin/audit", None),
    ("platform-admins", "GET", "/admin/audit", None),
    ("administrators", "GET", "/admin/audit", None),
    ("administrators", "GET", "/admin/tickets", None),
])
def test_cross_role_requests_are_denied_before_backend_access(role, method, path, data):
    with patch.object(app, "_service") as backend:
        status, response = request(path, method, claims=group(role), data=data)
    assert status == 403
    assert response == {"error": "Forbidden", "message": "You do not have permission for this operation"}
    backend.assert_not_called()


def test_editor_approver_publisher_and_auditor_have_separate_capabilities(services):
    editor = group("policy-editors")
    approver = group("policy-approvers")
    publisher = group("policy-publishers")
    auditor = group("security-auditors")
    status, record = request(POLICY, "PATCH", claims=editor, data={
        "action": "save_draft", "draft": FIELDS, "expected_revision": None,
    })
    assert status == 200
    revision = record["revision"]
    spoof = {"action": "legacy_publish", "expected_revision": revision, **FIELDS}
    assert request(POLICY, "PATCH", claims=group("policy-editors", "policy-publishers"), data=spoof)[0] == 400
    assert request(POLICY, "PATCH", claims=publisher, data={"action": ["publish"]})[0] == 400
    assert request(POLICY, "PATCH", claims=publisher, data={"action": "save_draft"})[0] == 403
    assert request(POLICY, "GET", claims=publisher, params={"review": "deadlines"})[0] == 403
    assert request(POLICY, "GET", claims=approver, params={"review": "deadlines"})[0] == 200
    for role in (editor, approver):
        assert request(POLICY, "PATCH", claims=role, data={"action": "publish", "expected_revision": revision})[0] == 403
    assert request(POLICY, "PATCH", claims=publisher, data={"action": "publish", "expected_revision": revision})[0] == 409
    from tests.unit.policy_workflow import publish_draft
    status, published = publish_draft(POLICY, revision)
    assert status == 200 and published["publication_state"] == "published"
    assert request("/policies/AUTHZ")[0] == 200
    assert request(POLICY, claims=auditor)[0] == 403
    status, audit = request("/admin/audit", claims=auditor)
    assert status == 200 and [row["action"] for row in audit["events"]] == [
        "policy.publish", "policy.approve", "policy.submit_review", "policy.draft",
    ]


def test_support_and_legacy_operations_have_only_their_explicit_grants(support):
    assert request("/admin/tickets", claims=group("support-operators"))[0] == 200
    assert request("/admin/overview", claims=group("administrators"))[0] == 200
    assert request("/admin/overview", claims=group("organization-admins"))[0] == 200
    assert request("/admin/overview", claims=group("platform-admins"))[0] == 200
    assert request("/admin/quality", claims=group("platform-admins"))[0] == 403
    status, profile = request("/me", claims=group("support-operators", "unknown"))
    assert status == 200 and "support.edit" in profile["permissions"] and "audit.read" not in profile["permissions"]


def test_hosted_legacy_staff_keeps_existing_access_without_new_workflow_roles(support, monkeypatch):
    monkeypatch.setenv("PUBLIC_LEGACY_ADMIN_ACCESS", "true")
    claims = group("administrators")
    assert request("/admin/tickets", claims=claims)[0] == 200
    assert request("/admin/audit", claims=claims)[0] == 200
    status, profile = request("/me", claims=claims)
    assert status == 200
    assert {"policy.edit", "policy.review", "policy.publish", "shop.publish"} <= set(profile["permissions"])
    assert {"policy.approve", "policy.conflict.read", "analysis.run", "compliance.read"}.isdisjoint(profile["permissions"])
    assert request("/admin/policies/returns/conflicts", claims=claims)[0] == 403
    assert request("/admin/analysis", claims=claims)[0] == 403
    assert request("/admin/tickets", claims=group("viewers"))[0] == 403


def test_privileged_roles_do_not_bypass_document_ownership(services):
    doc = session(services)
    base = "/documents/" + doc["doc_id"]
    groups = group("organization-admins", "platform-admins", "support-operators", "security-auditors")
    for method, route, data in [
        ("GET", base + "/status", None), ("GET", base + "/download", None), ("GET", base + "/text", None),
        ("PATCH", base, {"title": "Unowned"}), ("DELETE", base, None),
        ("POST", "/documents/submit", {"doc_id": doc["doc_id"], "s3_key": doc["s3_key"]}),
        ("POST", "/documents/submit-versioned", {
            "doc_id": doc["doc_id"], "s3_key": doc["s3_key"],
            "expected_version_id": "opaque-version", "expected_sha256": "0" * 64,
        }),
    ]:
        assert request(route, method, owner="another-user", claims=groups, data=data) == (
            404, {"error": "Not found", "message": "Document not found"},
        )
    assert request(base + "/status")[1]["status"] == "awaiting_upload"


def test_version_bound_submit_requires_id_token():
    path = "/documents/submit-versioned"
    assert route_rule("POST", path) == route_rule("POST", "/documents/submit")
    assert app.lambda_handler(event(path, "POST", user=None), None)["statusCode"] == 401
    invalid = event(path, "POST")
    invalid["requestContext"]["authorizer"]["jwt"]["claims"]["token_use"] = "access"
    assert app.lambda_handler(invalid, None)["statusCode"] == 401


@pytest.mark.parametrize("anonymous", [True, False])
def test_denial_logs_and_errors_exclude_identity_credentials_and_request_payload(caplog, anonymous):
    payload = event("/admin/policies/private-resource", "PATCH", user=None if anonymous else "private-subject",
                    body='{"action":"publish","content":"private-body"}')
    payload["headers"] = {"authorization": "Bearer private-secret"}
    payload["queryStringParameters"] = {"next_token": "private-query"}
    if not anonymous:
        claims = payload["requestContext"]["authorizer"]["jwt"]["claims"]
        claims["email"] = "private@example.invalid"
        claims["cognito:groups"] = ["private-group"]
    response = app.lambda_handler(payload, None)
    assert response["statusCode"] == (401 if anonymous else 403)
    entries = [json.loads(record.getMessage()) for record in caplog.records
               if '"event": "access_denied"' in record.getMessage()]
    assert len(entries) == 1
    assert entries[0].keys() == {"event", "request_id", "method", "route", "status", "duration_ms"}
    assert entries[0]["route"] == "admin.policies"
    for value in ("private-resource", "private-subject", "private-body", "private-secret",
                  "private-query", "private@example.invalid", "private-group"):
        assert value not in caplog.text
        assert value not in response["body"]
