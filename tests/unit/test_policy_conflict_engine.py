import json
from unittest.mock import Mock

import pytest

from policy_assistant import app, policy_conflict_engine, policy_versions
from policy_assistant.policy_conflict_rules import disagreement, facts
from tests.unit.policy_workflow import publish_draft
from tests.unit.test_documents import services  # noqa: F401
from tests.unit.test_public_app import request


EDITOR = {"cognito:groups": ["policy-editors"]}
APPROVER = {"cognito:groups": ["policy-approvers"]}
PUBLISHER = {"cognito:groups": ["policy-publishers"]}
DRAFT = "/admin/policies/CONFLICT-DRAFT"
SOURCE = "/admin/policies/CONFLICT-LIVE"
ROUTE = DRAFT + "/conflicts"
MODEL = "global.anthropic.claude-haiku-5-5"


def draft(path, content, revision=None):
    status, result = request(path, "PATCH", claims=EDITOR, data={
        "action": "save_draft", "expected_revision": revision,
        "draft": {"title": "Synthetic policy", "category": "Fixture", "content": content},
    })
    assert status == 200, result
    return result


def published(path, content):
    status, result = publish_draft(path, draft(path, content)["revision"])
    assert status == 200, result
    return result


@pytest.fixture
def fixture(services, monkeypatch):
    monkeypatch.setattr(policy_conflict_engine, "today", lambda: "2026-11-16")
    published("/admin/policies/RELATED", "Receipt must be filed.")
    reference = published(SOURCE, """1. Hạn xác nhận: 2027-01-15
2. Giới hạn bồi thường: tối đa 10 %
3. Chứng từ: bắt buộc
4. Requires policy: RELATED
5. Mã xác nhận vận chuyển dùng để đối chiếu hồ sơ khách hàng.""")
    proposed = draft(DRAFT, """1. Hạn xác nhận: 2027-01-20
2. Giới hạn bồi thường: tối thiểu 20 %
3. Chứng từ: tùy chọn
4. Excludes policy: RELATED
5. Hồ sơ khách hàng được kiểm tra bằng mã xác nhận vận chuyển không dùng cho đối chiếu.""")
    return proposed, reference


def scan(fixture, classify=False):
    return request(ROUTE, "POST", claims=EDITOR, data={
        "expected_revision": fixture[0]["revision"], "classify": classify,
    })


def decision(batch, finding, *, owner="reviewer", claims=APPROVER, action="confirm"):
    return request(ROUTE, "PATCH", owner=owner, claims=claims, data={
        "expected_revision": batch["revision"], "finding_id": finding["id"],
        "decision": action, "reason": "Verified the exact evidence and comparable scope.",
    })


@pytest.mark.parametrize(("left", "right", "kind"), [
    ("Start: 2027-01-02", "Start: 2027-01-03", "date"),
    ("Start: 2027-02-30", "Start: 2027-01-03", None),
    ("Limit: at least 10 %", "Limit: at most 8 %", "numeric"),
    ("Limit: at least 10 %", "Limit: at most 12 %", None),
    ("Limit: 10 vnd", "Limit: 12 usd", None),
    ("Must produce receipt", "No requirement: optional", None),
    ("Chứng từ: bắt buộc", "Chứng từ: tùy chọn", "obligation"),
    ("Phải nộp hóa đơn", "Không phải nộp hóa đơn", "obligation"),
    ("Requires policy: RELATED", "Excludes policy: RELATED", "relationship"),
    ("Requires policy: UNTRACKED", "Excludes policy: UNTRACKED", None),
])
def test_labelled_rules(left, right, kind):
    assert disagreement(facts(left), facts(right), {"RELATED"}) == kind


def test_full_scan_review_and_rerun_preserve_human_decision(fixture, monkeypatch, caplog):
    provider = Mock(side_effect=AssertionError("An offline scan must not get a model client"))
    monkeypatch.setattr("policy_assistant.service.Service.generation_client", provider)
    assert request(ROUTE)[0] == 403
    assert request(ROUTE, claims=PUBLISHER)[0] == 403
    assert request(ROUTE, claims=EDITOR)[1]["findings"] == []
    assert scan(fixture, classify=True)[0] == 409
    status, batch = scan(fixture)
    assert status == 200, batch
    assert not batch["classification_available"]
    assert {row["kind"] for row in batch["findings"]} >= {"date", "numeric", "relationship", "obligation", "related_text"}
    assert all(row["status"] == "pending" and row["published"]["version_id"] == fixture[1]["current_version_id"]
               for row in batch["findings"])
    selected = next(row for row in batch["findings"] if row["kind"] == "date")
    assert selected["draft"]["version_id"] == fixture[0]["draft_version_id"]
    assert decision(batch, selected, claims=EDITOR)[0] == 403
    assert decision(batch, selected, owner="alice")[0] == 403
    status, after = decision(batch, selected)
    assert status == 200, after
    verified = next(row for row in after["findings"] if row["id"] == selected["id"])
    assert verified["status"] == "confirmed" and verified["review"]["actor"] == "reviewer"
    assert decision(batch, selected)[0] == 409
    other = next(row for row in after["findings"] if row["id"] != selected["id"])
    assert decision(after, other, action="dismiss")[0] == 200
    _, repeated = scan(fixture)
    assert next(row for row in repeated["findings"] if row["id"] == verified["id"]) == verified
    assert request(ROUTE, claims=APPROVER)[1] == repeated
    audit = request("/admin/audit", claims={"cognito:groups":["security-auditors"]})[1]["events"]
    assert {"policy.conflict.scan", "policy.conflict.confirm", "policy.conflict.dismiss"} <= {row["action"] for row in audit}
    assert verified["review"]["reason"] not in json.dumps(audit)
    assert selected["draft"]["excerpt"] not in caplog.text
    provider.assert_not_called()


def test_non_overlapping_windows_exclude_candidate(services, monkeypatch):
    monkeypatch.setattr(policy_conflict_engine, "today", lambda: "2026-11-16")
    live = published(SOURCE, "Limit: 40 %")
    status, _ = request(SOURCE, "PATCH", claims=PUBLISHER,
                        data={"action":"archive", "expected_revision":live["revision"]})
    assert status == 200
    proposed = draft(DRAFT, "Limit: 10 %")
    status, result = scan((proposed, live))
    assert status == 200 and result["findings"] == []
    assert policy_conflict_engine.scope_window(
        {"effective_from":"2026-12-01"}, {"effective_until":"2026-11-30"}, "2026-11-16") is None


def test_changed_head_prevents_confirmation_and_fresh_scan_excludes_stale_source(fixture):
    status, batch = scan(fixture)
    assert status == 200
    status, _ = request(SOURCE, "PATCH", claims=PUBLISHER, data={
        "action": "archive", "expected_revision": fixture[1]["revision"],
    })
    assert status == 200
    assert decision(batch, batch["findings"][0])[0] == 409
    status, rescanned = scan(fixture)
    assert status == 200 and rescanned["findings"] == []


def test_missing_snapshot_at_transaction_boundary_leaves_no_findings(fixture, monkeypatch):
    service = app._service()
    versions = policy_versions.versions_table(service)
    client = service.client("dynamodb")
    real = client.transact_write_items

    def intercept(**options):
        if any(op.get("Put", {}).get("Item", {}).get("pk", {}).get("S", "").startswith("conflict#")
               for op in options["TransactItems"]):
            versions.delete_item(Key={"policy_id":"CONFLICT-LIVE", "version_id":fixture[1]["current_version_id"]})
        return real(**options)

    monkeypatch.setattr(client, "transact_write_items", intercept)
    monkeypatch.setattr(app, "_service", lambda: service)
    assert scan(fixture)[0] == 409
    assert request(ROUTE, claims=EDITOR)[1]["findings"] == []


def test_opt_in_classifier_is_mocked_and_cannot_confirm_or_invent_pairs(fixture, monkeypatch):
    monkeypatch.setenv("CONFLICT_AI_ENABLED", "true")
    monkeypatch.setenv("BEDROCK_MODEL_ID", MODEL)
    monkeypatch.setenv("BEDROCK_INFERENCE_ENABLED", "true")
    service = app._service()
    wrong = False

    def converse(**options):
        assert options["modelId"] == MODEL
        candidates = json.loads(options["messages"][0]["content"][0]["text"])
        assert 0 < len(candidates) <= 5
        assert all(set(pair) == {"pair_id", "draft", "published"} for pair in candidates)
        rows = [{"pair_id": pair["pair_id"], "signal": "potential_conflict"} for pair in candidates]
        if wrong:
            rows[0]["pair_id"] = "invented"
        return {"stopReason": "tool_use", "output": {"message": {"content": [
            {"toolUse": {"name": "classify_conflicts", "input": {"pairs": rows}}},
        ]}}}

    mock = Mock()
    mock.converse.side_effect = converse
    service._clients["bedrock-runtime"] = mock
    monkeypatch.setattr(app, "_service", lambda: service)
    status, batch = scan(fixture, classify=True)
    assert status == 200, batch
    assert any(row.get("ai_signal") == "potential_conflict" for row in batch["findings"])
    assert all(row["status"] == "pending" for row in batch["findings"])
    wrong = True
    assert scan(fixture, classify=True)[0] == 502
    assert request(ROUTE, claims=EDITOR)[1]["revision"] == batch["revision"]
    assert mock.converse.call_count == 2
