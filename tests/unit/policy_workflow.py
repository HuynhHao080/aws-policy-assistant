"""Approval helpers for tests using the normal HTTP handler."""


def approve_draft(path, revision, editor="alice"):
    from tests.unit.test_public_app import request

    code, review = request(path, "PATCH", owner=editor, claims={"cognito:groups": ["policy-editors"]},
                           data={"action": "submit_review", "expected_revision": revision})
    assert code == 200, review
    code, approval = request(path, "PATCH", owner="independent-approver", claims={"cognito:groups": ["policy-approvers"]},
                             data={"action": "approve", "expected_revision": review["revision"]})
    assert code == 200, approval
    return approval


def publish_draft(path, revision, editor="alice"):
    from tests.unit.test_public_app import request

    approved = approve_draft(path, revision, editor)
    return request(path, "PATCH", claims={"cognito:groups": ["policy-publishers"]},
                   data={"action": "publish", "expected_revision": approved["revision"]})
