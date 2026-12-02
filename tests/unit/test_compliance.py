import json
from unittest.mock import patch

from evaluation.orchestration import APPROVER, AUDITOR, DRAFT, EDITOR, advance, conflict_case, fixture, start, until
from policy_assistant import compliance, policy_admin, policy_versions
from policy_assistant.service import now


ROOT = compliance.ROOT
REVIEWER = "eval-reviewer"
EDITOR_ID = "eval-alice"
FIX = "Thời hạn hoàn tiền: 12 ngày\nChứng từ: tùy chọn"


def submit(trace, body, owner=EDITOR_ID, groups=EDITOR):
    return trace.request(ROOT, owner=owner, groups=groups, body=body)


def update(trace, case, action, owner=REVIEWER, groups=APPROVER, **fields):
    return trace.request(f"{ROOT}/{case['case_id']}", method="PATCH", owner=owner, groups=groups,
                         body={"action": action, "expected_revision": case["revision"], **fields})


def changed(trace, case, action, **fields):
    code, result = update(trace, case, action, **fields)
    assert code == 200, result
    return result


def open_case(trace, draft):
    scan = conflict_case(trace, draft)
    finding = next(row for row in scan["findings"] if row["kind"] == "numeric")
    body = {"source": "conflict", "policy_id": "WORKFLOW-DRAFT", "finding_id": finding["id"]}
    code, case = submit(trace, body)
    assert code == 200, case
    return case, body


def approved_publication(trace, content=FIX, **dates):
    code, head = trace.request(DRAFT, groups=EDITOR)
    assert code == 200
    fields = {"title": "Chính sách đã sửa", "category": "Evaluation", "keywords": [], "content": content, **dates}
    with patch.object(policy_admin, "now", side_effect=now):
        for action, owner, groups, extra in (
            ("save_draft", EDITOR_ID, EDITOR, {"draft": fields}),
            ("submit_review", EDITOR_ID, EDITOR, {}),
            ("approve", REVIEWER, APPROVER, {}),
            ("publish", "eval-publisher", ["policy-publishers"], {}),
        ):
            code, head = trace.request(DRAFT, owner=owner, groups=groups, body={
                "action": action, "expected_revision": head["revision"], **extra,
            })
            assert code == 200, head
    return head["current_version_id"]


def through_task(trace, draft):
    case, _ = open_case(trace, draft)
    case = changed(trace, case, "claim_review")
    case = changed(trace, case, "decide", decision="confirm", reason="The same refund window disagrees.")
    case = changed(trace, case, "add_task", title="Align the refund window")
    return changed(trace, case, "claim_task", owner=EDITOR_ID, groups=EDITOR, task_id=case["tasks"][0]["task_id"])


def submit_task(trace, case, version, line=1):
    return update(trace, case, "submit_task", owner=EDITOR_ID, groups=EDITOR, task_id=case["tasks"][0]["task_id"],
                  policy_id="WORKFLOW-DRAFT", version_id=version, line=line, reason="Aligned the affected clause.")


def test_case_lifecycle_rechecks_published_evidence_and_exports_redacted_audit():
    with fixture() as (trace, draft):
        case, recipe = open_case(trace, draft)
        assert case["state"] == "OPEN" and case["finding"]["draft"]["version_id"] == draft["draft_version_id"]
        assert submit(trace, recipe)[1]["case_id"] == case["case_id"]
        assert update(trace, case, "claim_review", owner=EDITOR_ID, groups=APPROVER)[0] == 403
        opened = case
        case = changed(trace, case, "claim_review")
        assert update(trace, opened, "claim_review", owner="eval-other", groups=APPROVER)[0] == 409
        assert update(trace, case, "decide", owner="eval-other", groups=APPROVER, decision="confirm", reason="Other")[0] == 403
        case = changed(trace, case, "decide", decision="confirm", reason="PRIVATE-HUMAN-RATIONALE")
        assert update(trace, case, "resolve", reason="Missing tasks")[0] == 409
        case = changed(trace, case, "add_task", title="Correct refund deadline")
        task_id = case["tasks"][0]["task_id"]
        assert update(trace, case, "claim_task", groups=EDITOR + APPROVER, task_id=task_id)[0] == 403
        case = changed(trace, case, "claim_task", owner=EDITOR_ID, groups=EDITOR, task_id=task_id)
        assert submit_task(trace, case, draft["draft_version_id"])[0] == 409
        version = approved_publication(trace)
        code, case = submit_task(trace, case, version)
        assert code == 200, case
        assert update(trace, case, "verify_task", owner=EDITOR_ID, groups=APPROVER, task_id=task_id, reason="Self review")[0] == 403
        case = changed(trace, case, "verify_task", task_id=task_id, reason="Verified the new line.")
        case = changed(trace, case, "resolve", reason="Refund terms are aligned.")
        assert case["state"] == "RESOLVED" and case["tasks"][0]["evidence"]["version_id"] == version
        endpoint = ROOT + "/" + case["case_id"]
        assert trace.request(endpoint + "/audit", groups=EDITOR)[0] == 403
        assert trace.request(endpoint, groups=AUDITOR)[0] == 403
        assert trace.request(ROOT, groups=AUDITOR)[1]["cases"][0]["state"] == "RESOLVED"
        code, report = trace.request(endpoint + "/audit", groups=AUDITOR)
        assert code == 200 and report["as_of_sequence"] == 8
        assert [row["action"] for row in report["events"]] == [
            "opened", "claim_review", "decide", "add_task", "claim_task", "submit_task", "verify_task", "resolve",
        ]
        assert "PRIVATE-HUMAN-RATIONALE" not in json.dumps(report)
        assert all("excerpt" not in item for item in report["evidence"])
        _, global_events = trace.request("/admin/audit", groups=AUDITOR)
        assert len([row for row in global_events["events"] if row["resource"] == case["case_id"]]) == 8


def test_analysis_owned_intake_deduplicates_and_enforces_rbac():
    with fixture() as (trace, draft):
        case, _ = open_case(trace, draft)
        _, run = start(trace)
        assert advance(trace, run)[0] == 200
        run = trace.request(f"/admin/analysis/{run['execution_id']}", groups=EDITOR)[1]
        result, _ = until(trace, run)
        data = {"source": "analysis", "execution_id": result["execution_id"], "finding_id": case["case_id"]}
        assert submit(trace, data, owner="other")[0] == 404
        assert submit(trace, data, groups=["organization-admins"])[0] == 403
        assert submit(trace, {**data, "excerpt": "caller data"})[0] == 400
        assert submit(trace, data)[1]["revision"] == case["revision"]
        _, report = trace.request(f"/admin/analysis/{run['execution_id']}/report", groups=EDITOR)
        other = next(finding for finding in report["report"]["findings"] if finding["id"] != case["case_id"])
        code, opened = submit(trace, {**data, "finding_id": other["id"]})
        assert code == 200 and opened["provenance"]["source"] == "analysis"
        assert trace.request(ROOT, owner=None)[0] == 401


def test_concurrent_review_claim_records_only_winner():
    with fixture() as (trace, draft):
        case, _ = open_case(trace, draft)
        client = trace.service.client("dynamodb")
        original = client.transact_write_items
        intercepted = False

        def claim_concurrently(**kwargs):
            nonlocal intercepted
            if not intercepted and any(op.get("Put", {}).get("Item", {}).get("pk", {}).get("S", "").startswith("compliance#")
                                       for op in kwargs["TransactItems"]):
                intercepted = True
                assert update(trace, case, "claim_review", owner="eval-winner")[0] == 200
            return original(**kwargs)

        with patch.object(client, "transact_write_items", side_effect=claim_concurrently):
            assert update(trace, case, "claim_review")[0] == 409
        _, report = trace.request(f"{ROOT}/{case['case_id']}/audit", groups=AUDITOR)
        assert [item["actor"] for item in report["events"]] == [EDITOR_ID, "eval-winner"]


def test_draft_changes_block_confirmation_but_can_be_dismissed():
    with fixture() as (trace, draft):
        case, _ = open_case(trace, draft)
        case = changed(trace, case, "claim_review")
        assert approved_publication(trace)
        assert update(trace, case, "decide", decision="confirm", reason="Stale draft")[0] == 409
        case = changed(trace, case, "decide", decision="dismiss", reason="Draft replaced before review")
        assert case["state"] == "DISMISSED"


def test_evidence_cannot_change_between_verification_and_commit():
    with fixture() as (trace, draft):
        case = through_task(trace, draft)
        version = approved_publication(trace)
        code, case = submit_task(trace, case, version)
        assert code == 200, case
        versions = policy_versions.versions_table(trace.service)
        client = trace.service.client("dynamodb")
        original = client.transact_write_items

        def lose_snapshot(**kwargs):
            if any(op.get("ConditionCheck", {}).get("TableName") == versions.name for op in kwargs["TransactItems"]):
                versions.delete_item(Key={"policy_id": "WORKFLOW-DRAFT", "version_id": version})
            return original(**kwargs)

        task_id = case["tasks"][0]["task_id"]
        with patch.object(client, "transact_write_items", side_effect=lose_snapshot):
            assert update(trace, case, "verify_task", task_id=task_id, reason="Checked")[0] == 409
        current = trace.request(f"{ROOT}/{case['case_id']}", groups=APPROVER)[1]
        assert current["tasks"][0]["state"] == "SUBMITTED" and current["revision"] == case["revision"]
        assert changed(trace, case, "return_task", task_id=task_id, reason="Needs fresh proof")["tasks"][0]["state"] == "ASSIGNED"


def test_new_publication_requires_reverification_before_resolution():
    with fixture() as (trace, draft):
        case = through_task(trace, draft)
        old_version = approved_publication(trace)
        _, case = submit_task(trace, case, old_version)
        task_id = case["tasks"][0]["task_id"]
        case = changed(trace, case, "verify_task", task_id=task_id, reason="Initial check")
        new_version = approved_publication(trace, FIX + "\nCông bố thời hạn mới cho khách.")
        assert update(trace, case, "resolve", reason="Old evidence")[0] == 409
        case = changed(trace, case, "return_task", task_id=task_id, reason="Link the current publication")
        code, case = submit_task(trace, case, new_version)
        assert code == 200, case
        case = changed(trace, case, "verify_task", task_id=task_id, reason="Updated check")
        assert changed(trace, case, "resolve", reason="Current evidence verified")["state"] == "RESOLVED"


def test_future_fix_is_on_record_but_cannot_be_verified_until_effective():
    with fixture() as (trace, draft):
        case = through_task(trace, draft)
        future = approved_publication(trace, effective_from="2027-01-01")
        code, case = submit_task(trace, case, future)
        assert code == 200, case
        task_id = case["tasks"][0]["task_id"]
        assert update(trace, case, "verify_task", task_id=task_id, reason="Premature verification")[0] == 409
