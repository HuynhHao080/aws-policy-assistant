import json
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch

import pytest
from botocore.exceptions import ClientError

from evaluation.orchestration import APPROVER, AUDITOR, EDITOR, fixture
from policy_assistant import compliance, compliance_operations as ops, compliance_policy as policy
from tests.unit.test_compliance import EDITOR_ID, approved_publication, changed, open_case, submit_task, through_task, update

MANAGER = ["organization-admins"]
MANAGER_ID = "eval-manager"
TARGET = "eval-new-reviewer"
PRIVATE = "PRIVATE-REASSIGNMENT-REASON"


def endpoint(case):
    return f"{compliance.ROOT}/{case['case_id']}/operations"


def action(trace, case, verb, groups=MANAGER, owner=MANAGER_ID, **fields):
    return trace.request(endpoint(case), method="PATCH", owner=owner, groups=groups,
                         body={"action": verb, "expected_revision": case["revision"], **fields})


def directory():
    client = Mock()
    states = {"inactive": False, "removed": False, "missing": False}

    def user(**query):
        if states["missing"]:
            raise ClientError({"Error": {"Code": "UserNotFoundException", "Message": "directory private"}}, "AdminGetUser")
        return {"UserAttributes": [{"Name": "sub", "Value": query["Username"]},
                                   {"Name": "email", "Value": "private@example.invalid"}],
                "Enabled": not states["inactive"], "UserStatus": "CONFIRMED"}

    client.admin_get_user.side_effect = user
    client.admin_list_groups_for_user.side_effect = lambda **_: {
        "Groups": [] if states["removed"] else [{"GroupName": "policy-approvers"}]}
    return client, states


def test_reassignment_eligibility_and_audit_visibility(monkeypatch):
    with fixture() as (trace, draft):
        case, _ = open_case(trace, draft)
        case = changed(trace, case, "claim_review")
        client, states = directory()
        monkeypatch.setenv("USER_POOL_ID", "mock_pool")
        trace.service._clients["cognito-idp"] = client
        assert action(trace, case, "reassign", groups=APPROVER, reviewer=TARGET, reason=PRIVATE)[0] == 403
        assert action(trace, case, "reassign", groups=["administrators"], reviewer=TARGET, reason=PRIVATE)[0] == 403
        for denied in (EDITOR_ID, MANAGER_ID):
            assert trace.request(endpoint(case), groups=MANAGER, owner=MANAGER_ID, body={"reviewer": denied})[1] == {
                "eligibility": "independence_required"}
        assert trace.request(endpoint(case), groups=MANAGER, body={"reviewer": "mail@example.invalid"})[0] == 400
        for field in ("inactive", "removed", "missing"):
            states[field] = True
            assert action(trace, case, "reassign", reviewer=TARGET, reason=PRIVATE)[0] == 409
            states[field] = False
        assert trace.request(endpoint(case), groups=MANAGER, owner=MANAGER_ID, body={"reviewer": TARGET})[1] == {
            "eligibility": "eligible"}
        code, result = action(trace, case, "reassign", reviewer=TARGET, reason=PRIVATE)
        assert code == 200, result
        reassigned = result["case"]
        assert reassigned["reviewer"] == TARGET and reassigned["state"] == "IN_REVIEW"
        assert action(trace, case, "reassign", reviewer="another", reason=PRIVATE)[0] == 409
        assert update(trace, reassigned, "decide", decision="dismiss", reason="superseded")[0] == 403
        states["removed"] = True
        assert update(trace, reassigned, "decide", owner=TARGET, decision="dismiss", reason="revoked JWT role")[0] == 403
        assert update(trace, reassigned, "decide", owner=TARGET, groups=EDITOR, decision="dismiss", reason="No grant")[0] == 403
        _, history = trace.request(endpoint(case) + "/history", groups=MANAGER)
        event = history["events"][0]
        assert (event["previous_reviewer"], event["new_reviewer"], event["reason"]) == ("eval-reviewer", TARGET, PRIVATE)
        _, audit = trace.request(f"{compliance.ROOT}/{case['case_id']}/audit", groups=AUDITOR)
        assert PRIVATE not in json.dumps(audit) and "private@example.invalid" not in json.dumps(result)
        assert len([event for event in audit["events"] if event["action"] == "reassign"]) == 1


def test_closure_wins_race_and_reassignment_event_is_not_written(monkeypatch):
    with fixture() as (trace, draft):
        case = through_task(trace, draft)
        version = approved_publication(trace)
        _, case = submit_task(trace, case, version)
        case = changed(trace, case, "verify_task", task_id=case["tasks"][0]["task_id"], reason="Checked")
        client, _ = directory()
        trace.service._clients["cognito-idp"] = client
        monkeypatch.setenv("USER_POOL_ID", "mock_pool")
        db = trace.service.client("dynamodb")
        original = db.transact_write_items
        intercepted = False

        def resolve_while_reassigning(**kwargs):
            nonlocal intercepted
            if not intercepted and any(item.get("Put", {}).get("Item", {}).get("managed_review") for item in kwargs["TransactItems"]):
                intercepted = True
                assert changed(trace, case, "resolve", reason="Close verified case")["state"] == "RESOLVED"
            return original(**kwargs)

        with patch.object(db, "transact_write_items", side_effect=resolve_while_reassigning):
            assert action(trace, case, "reassign", reviewer=TARGET, reason="New reviewer")[0] == 409
        _, report = trace.request(endpoint(case) + "/history", groups=MANAGER)
        assert report["events"] == []


def test_two_reassignments_have_one_atomic_winner(monkeypatch):
    with fixture() as (trace, draft):
        case, _ = open_case(trace, draft)
        client, _ = directory()
        trace.service._clients["cognito-idp"] = client
        monkeypatch.setenv("USER_POOL_ID", "mock_pool")
        db = trace.service.client("dynamodb")
        original = db.transact_write_items
        intercepted = False

        def transfer_to_second_reviewer(**kwargs):
            nonlocal intercepted
            if not intercepted and any(item.get("Put", {}).get("Item", {}).get("managed_review") for item in kwargs["TransactItems"]):
                intercepted = True
                assert action(trace, case, "reassign", reviewer="winner", reason="Independent transfer")[0] == 200
            return original(**kwargs)

        with patch.object(db, "transact_write_items", side_effect=transfer_to_second_reviewer):
            assert action(trace, case, "reassign", reviewer=TARGET, reason="Stale transfer")[0] == 409
        _, history = trace.request(endpoint(case) + "/history", groups=MANAGER)
        assert [event["new_reviewer"] for event in history["events"]] == ["winner"]


def test_overdue_evaluation_has_idempotent_acknowledgement(monkeypatch):
    with fixture() as (trace, draft):
        case, _ = open_case(trace, draft)
        at = policy.timestamp(case["created_at"]) + timedelta(days=3)
        monkeypatch.setattr(policy, "clock", lambda: at)
        code, first = action(trace, case, "evaluate_escalations")
        assert code == 200 and {alert["rule"] for alert in first["escalations"]} == {"unassigned", "review_overdue"}
        assert action(trace, first["case"], "evaluate_escalations")[1]["case"]["revision"] == first["case"]["revision"]
        code, acknowledged = action(trace, first["case"], "acknowledge_escalation", escalation_id="review_overdue")
        assert code == 200
        assert action(trace, acknowledged["case"], "acknowledge_escalation", escalation_id="review_overdue")[1] == acknowledged
        _, history = trace.request(endpoint(case) + "/history", groups=MANAGER)
        assert [event["action"] for event in history["events"]] == ["acknowledge_escalation", "evaluate_escalations"]


def test_ineligible_reviewer_generates_in_app_escalation(monkeypatch):
    with fixture() as (trace, draft):
        case, _ = open_case(trace, draft)
        case = changed(trace, case, "claim_review")
        client, states = directory()
        states["inactive"] = True
        trace.service._clients["cognito-idp"] = client
        monkeypatch.setenv("USER_POOL_ID", "mock_pool")
        code, result = action(trace, case, "evaluate_escalations")
        assert code == 200
        former = next(alert for alert in result["escalations"] if alert["rule"] == "reviewer_ineligible")
        states["inactive"] = False
        code, transfer = action(trace, result["case"], "reassign", reviewer=TARGET, reason="Restore coverage")
        assert code == 200, transfer
        states["inactive"] = True
        code, latest = action(trace, transfer["case"], "evaluate_escalations")
        assert code == 200
        renewed = next(alert for alert in latest["escalations"] if alert["rule"] == "reviewer_ineligible")
        assert renewed["id"] != former["id"]


def test_backlog_reports_partial_coverage_and_keeps_metrics_redacted(monkeypatch):
    with fixture() as (trace, draft):
        case, _ = open_case(trace, draft)
        actual = compliance.get(trace.service, case["case_id"])
        other = "d" * 32
        compliance.table(trace.service).put_item(Item={**actual, "case_id": other, "pk": "compliance#" + other,
            "case_order": actual["created_at"] + "#" + other, "tasks": [{"task_id": other, "state": "OPEN"}]})
        monkeypatch.setattr(ops, "SAMPLE_LIMIT", 1)
        code, result = trace.request(ops.PATH, groups=MANAGER)
        assert code == 200, result
        assert not result["coverage"]["complete"] and result["coverage"]["evaluated"] == 1
        monkeypatch.setattr(ops, "SAMPLE_LIMIT", 10)
        code, result = trace.request(ops.PATH, groups=MANAGER)
        assert code == 200 and result["open"] == 2 and result["coverage"]["complete"]
        assert not result["coverage"]["deadline_data_complete"] and result["missing_deadlines"] == 1
        assert result["average_resolution_hours"] is None and "excerpt" not in json.dumps(result)
        assert trace.request(ops.PATH, groups=EDITOR)[0] == 403


@pytest.mark.parametrize("settings", [
    {"retention_days": {"evidence": 0}}, {"retention_days": {"cases": True}}, {"retention_days": {"unknown": 1}},
    {"deadlines": {"assignment_days": 8, "review_days": 3}}, {"deadlines": {"warning_hours": 80, "task_days": 1}},
])
def test_invalid_retention_or_deadline_policy(settings):
    with pytest.raises(ValueError):
        policy.configure(settings)


def test_deadline_boundary_uses_utc_and_reports_legacy_unknown():
    at = datetime(2026, 1, 4, tzinfo=timezone.utc)
    case = {"state": "IN_REVIEW", "reviewer": "r", "created_at": "2026-01-01T07:00:00+07:00",
            "tasks": [{"state": "OPEN", "task_id": "legacy"}]}
    config = policy.configure({})
    early = policy.deadlines(case, config, at - timedelta(microseconds=1))
    assert not early["review_overdue"] and early["missing_deadlines"] == 1
    assert "review_approaching" in policy.alert_candidates(early, config, at - timedelta(microseconds=1), "eligible")
    exact = policy.deadlines(case, config, at)
    assert exact["review_overdue"] and "review_overdue" in policy.alert_candidates(exact, config, at, "eligible")


def test_hold_and_archive_are_audited_non_destructive_operations(monkeypatch):
    with fixture() as (trace, draft):
        case, _ = open_case(trace, draft)
        case = changed(trace, case, "claim_review")
        case = changed(trace, case, "decide", decision="dismiss", reason="Closed")
        ended = policy.timestamp(case["decision"]["at"])
        when = ended + timedelta(days=729)
        monkeypatch.setattr(policy, "clock", lambda: when)
        assert trace.request(endpoint(case), groups=AUDITOR)[1]["retention"]["status"] == "retained"
        assert action(trace, case, "archive", groups=AUDITOR, reason="Premature")[0] == 409
        when = ended + timedelta(days=730)
        assert trace.request(endpoint(case), groups=AUDITOR)[1]["retention"]["status"] == "eligible"
        assert action(trace, case, "set_hold", reason="Wrong role")[0] == 403
        code, hold = action(trace, case, "set_hold", groups=AUDITOR, reason="PRIVATE-HOLD-REASON")
        assert code == 200 and hold["retention"]["status"] == "held"
        assert action(trace, hold["case"], "archive", groups=AUDITOR, reason="Held")[0] == 409
        _, released = action(trace, hold["case"], "release_hold", groups=AUDITOR, reason="Hold reviewed")
        _, archived = action(trace, released["case"], "archive", groups=AUDITOR, reason="Eligibility verified")
        assert archived["retention"]["status"] == "archived"
        assert "expires_at" not in compliance.get(trace.service, case["case_id"])
        _, auditor = trace.request(endpoint(case) + "/history", groups=AUDITOR)
        _, manager = trace.request(endpoint(case) + "/history", groups=MANAGER)
        assert "PRIVATE-HOLD-REASON" in json.dumps(auditor) and "PRIVATE-HOLD-REASON" not in json.dumps(manager)
        assert trace.request(endpoint(case), groups=AUDITOR)[1]["retention"]["status"] == "archived"
