import json
from datetime import datetime, timezone
from unittest.mock import Mock, patch

import boto3
import pytest

from policy_assistant import app, dashboard, quality
from tests.unit.test_documents import event, services  # noqa: F401
from tests.unit.test_public_app import request


class FixedClock(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 11, 16, 12, tzinfo=timezone.utc).astimezone(tz)


@pytest.fixture
def dashboard_store(services, monkeypatch):
    monkeypatch.setattr(dashboard, "datetime", FixedClock)
    monkeypatch.setattr(quality, "datetime", FixedClock)
    return services[0], boto3.resource("dynamodb", region_name="ap-southeast-1").Table("TestUsage")


def get_dashboard(days="7", group="organization-admins"):
    return request("/admin/dashboard", claims={"cognito:groups": [group]}, params={"days": days})


def add_record(table, key, status, updated_at, **fields):
    table.put_item(Item={"doc_id": key, "status": status, "updated_at": updated_at, **fields})


def test_dashboard_uses_only_aggregate_data_and_utc_day_boundaries(dashboard_store, monkeypatch, caplog):
    docs, usage = dashboard_store
    monkeypatch.setenv("BEDROCK_MODEL_ID", "global.anthropic.claude-haiku-5-5")
    add_record(docs, "private-processed", "processed", "2026-11-10T00:00:00+00:00",
               submitted_at="2026-11-09T23:59:00+00:00", filename="private-file.pdf", owner_id="private-actor")
    add_record(docs, "private-failed", "failed", "2026-11-16T06:00:00+00:00", error_code="invalid_pdf")
    add_record(docs, "private-unclassified", "failed", "2026-11-16T08:00:00+00:00", error_code="private-error")
    add_record(docs, "old", "processed", "2026-11-09T23:59:59+00:00")
    add_record(docs, "future", "failed", "2026-11-16T12:00:01+00:00")
    add_record(docs, "missing", "processed", "2026-11-16T09:00:00+00:00")
    add_record(docs, "pending", "pending", "2026-10-19T00:00:00+00:00")
    add_record(docs, "account-job", "processing", "2026-11-10T00:00:00+00:00", record_type="account_deletion")
    for row in [
        {"policy_id": "private-policy", "publication_state": "published", "draft_data": {"title": "private-title"}},
        {"policy_id": "draft-policy", "publication_state": "draft"},
        {"policy_id": "archive-policy", "publication_state": "archived"},
    ]:
        app.table.put_item(Item=row)
    usage.put_item(Item={"pk": "quality#2026-11", "started_at": "2026-11-01T00:00:00+00:00",
                         "answers": 3, "latency_ms": 1900, "expires_at": 4102444800})
    usage.put_item(Item={"pk": "global#question#2026-11", "count": 8})
    status, data = get_dashboard()
    assert status == 200
    assert data["catalogue"] == {"total": 3, "draft": 2, "published": 1, "partial": False}
    result = data["documents"]
    assert result["active_total"] == 1
    assert result["completed_total"] == 4
    assert result["partial_statuses"] == []
    assert result["duration"] == {"sample_count": 1, "median_seconds": 60, "mean_seconds": 60}
    assert result["timeline"][0] == {"day": "2026-11-10", "processed": 1, "failed": 0}
    assert result["timeline"][-1] == {"day": "2026-11-16", "processed": 1, "failed": 2}
    assert result["failure_categories"] == {"invalid_pdf": 1, "other": 1}
    assert data["ai"]["quota_reservations"] == [{"month": "2026-10", "count": None}, {"month": "2026-11", "count": 8}]
    assert data["ai"]["saved_answers"] == 3
    assert data["ai"]["average_response_ms"] == 633
    assert data["ai"]["input_tokens"] is data["ai"]["error_rate"] is data["ai"]["estimated_cost"] is None
    for marker in ("private-file", "private-error", "private-policy", "private-title", "private-actor", "private-processed"):
        assert marker not in json.dumps(data)
        assert marker not in caplog.text


def test_empty_and_unavailable_are_distinct(dashboard_store):
    _, result = get_dashboard("30")
    assert result["catalogue"]["total"] == result["documents"]["completed_total"] == 0
    assert len(result["documents"]["timeline"]) == 30
    assert result["documents"]["last_completion_at"] is None
    assert result["documents"]["duration"]["mean_seconds"] is None
    assert result["ai"]["saved_answers"] is None
    assert result["health"] == {"api": "responding", "queue_depth": None, "bedrock": None}


def test_audit_counts_require_separate_grant_and_return_no_event_details(dashboard_store):
    audit = boto3.resource("dynamodb", region_name="ap-southeast-1").Table("TestAudit")
    audit.put_item(Item={"scope": "admin", "event_id": "2026-11-12T08:00:00+00:00#private-id",
                         "action": "policy.publish", "actor": "private-audited-actor"})
    audit.put_item(Item={"scope": "admin", "event_id": "2026-11-09T08:00:00+00:00#old",
                         "action": "ticket.update"})
    assert get_dashboard()[1]["audit_activity"] is None
    status, result = request("/admin/dashboard", claims={
        "cognito:groups": ["organization-admins", "security-auditors"],
    })
    assert status == 200
    assert result["audit_activity"] == {"counts": {"policy": 1, "shop": 0, "ticket": 0, "other": 0}, "partial": False}
    assert "private" not in json.dumps(result["audit_activity"])


def test_bounded_read_follows_continuation_once_and_keeps_partial_marker():
    operation = Mock(side_effect=[
        {"Items": [{"value": 1}], "LastEvaluatedKey": {"k": "one"}},
        {"Items": [{"value": 2}], "LastEvaluatedKey": {"k": "two"}},
    ])
    rows, partial = dashboard.bounded_read(operation, ProjectionExpression="value")
    assert rows == [{"value": 1}, {"value": 2}] and partial
    assert operation.call_count == 2
    assert operation.call_args_list[1].kwargs == {
        "ProjectionExpression": "value", "Limit": 50, "ExclusiveStartKey": {"k": "one"},
    }


def test_capped_pages_surface_partial_counts(dashboard_store, monkeypatch):
    docs, _ = dashboard_store
    monkeypatch.setattr(dashboard, "PAGE_SIZE", 1)
    for index in range(3):
        add_record(docs, str(index), "failed", f"2026-11-16T0{index}:00:00+00:00")
        app.table.put_item(Item={"policy_id": str(index), "publication_state": "draft"})
    status, data = get_dashboard("14")
    assert status == 200
    assert data["catalogue"] == {"total": 2, "draft": 2, "published": 0, "partial": True}
    assert data["documents"]["partial_statuses"] == ["failed"]
    assert data["documents"]["statuses"]["failed"] == 2


@pytest.mark.parametrize("days", ["0", "90", "7.0", 7, ["7"], None])
def test_invalid_window_is_rejected(days, services):
    assert get_dashboard(days)[0] == 400


@pytest.mark.parametrize("group", ["viewers", "platform-admins", "security-auditors", "support-operators", "policy-editors"])
def test_dashboard_permissions_deny_non_organization_roles_before_backend(group):
    with patch.object(app, "_service") as backend:
        assert get_dashboard(group=group)[0] == 403
        backend.assert_not_called()


def test_anonymous_dashboard_returns_401():
    assert app.lambda_handler(event("/admin/dashboard", user=None), None)["statusCode"] == 401
