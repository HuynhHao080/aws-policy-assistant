"""Supervisor operations on the existing compliance case and append-only audit stream."""
import hashlib
import os

from boto3.dynamodb.conditions import Attr, Key
from botocore.exceptions import BotoCoreError, ClientError

try:
    from . import compliance as cases, compliance_policy as policy
    from .authorization import AuthorizationError, IDENTITY
    from .quality import account_guard
    from .service import Problem, encode, text
except ImportError:
    import compliance as cases
    import compliance_policy as policy
    from authorization import AuthorizationError, IDENTITY
    from quality import account_guard
    from service import Problem, encode, text

PATH = "/admin/compliance/operations"
SAMPLE_LIMIT = 50
RETENTION_ACTIONS = {"set_hold", "release_hold", "archive", "restore_archive"}
FIELDS = {
    "reassign": ("reviewer", "reason"),
    "evaluate_escalations": (),
    "acknowledge_escalation": ("escalation_id",),
    **dict.fromkeys(RETENTION_ACTIONS, ("reason",)),
}


def reviewer_status(service, subject):
    pool = os.environ.get("USER_POOL_ID")
    if not pool:
        raise Problem(503, "Reviewer directory is unavailable")
    account = cases.table(service).get_item(Key={"pk": "account#" + subject}, ConsistentRead=True).get("Item", {})
    if account.get("state") in ("deleting", "deleted"):
        return "inactive"
    directory = service.reviewer_directory()
    query = {"UserPoolId": pool, "Username": subject}
    try:
        user = directory.admin_get_user(**query)
        actual = next((attr["Value"] for attr in user.get("UserAttributes", []) if attr["Name"] == "sub"), None)
        if actual != subject or user.get("Enabled") is not True or user.get("UserStatus") not in ("CONFIRMED", "EXTERNAL_PROVIDER"):
            return "inactive"
        for _ in range(2):
            memberships = directory.admin_list_groups_for_user(Limit=60, **query)
            if any(group["GroupName"] == "policy-approvers" for group in memberships.get("Groups", [])):
                return "eligible"
            token = memberships.get("NextToken")
            if not token:
                return "role_missing"
            query["NextToken"] = token
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "UserNotFoundException":
            return "inactive"
        raise Problem(503, "Reviewer directory is unavailable") from None
    except BotoCoreError:
        raise Problem(503, "Reviewer directory is unavailable") from None
    raise Problem(503, "Reviewer eligibility could not be verified")


def validate_review_actor(service, case, subject):
    # Production SAM always provides the pool. Legacy local fixtures may omit it.
    if (case.get("managed_review") or os.environ.get("USER_POOL_ID")) and reviewer_status(service, subject) != "eligible":
        raise AuthorizationError(403)


def eligibility(service, actor, case, subject):
    actor.require(("compliance.reassign",))
    if not isinstance(subject, str) or not IDENTITY.fullmatch(subject):
        raise Problem(400, "Provide the reviewer's Cognito subject ID")
    if case["state"] in policy.CLOSED:
        return "closed"
    if subject == actor.subject or cases.review_conflict(case, subject):
        return "independence_required"
    if subject == case.get("reviewer"):
        return "already_assigned"
    return reviewer_status(service, subject)


def view(case, config, at):
    return {"case": cases.summary(case), "observed_at": at.isoformat(), "severity": policy.severity(case),
            "deadlines": policy.deadlines(case, config, at), "retention": policy.retention(case, config, at),
            "escalations": list(case.get("escalations", {}).values())}


def backlog(service, config, at):
    table = cases.table(service)
    page = table.query(IndexName=cases.INDEX, KeyConditionExpression=Key("case_queue").eq(cases.QUEUE),
                       ScanIndexForward=False, Limit=SAMPLE_LIMIT)
    keys = [{"pk": entry["pk"]} for entry in page.get("Items", [])]
    rows = service.db.batch_get_item(RequestItems={table.name: {"Keys": keys, "ConsistentRead": True}}) if keys else {}
    data = rows.get("Responses", {}).get(table.name, [])
    missing = len(keys) - len(data)
    result = policy.metrics(data, config, at)
    return result | {"observed_at": at.isoformat(), "policy": config, "coverage": {
        "complete": not page.get("LastEvaluatedKey") and missing == 0,
        "deadline_data_complete": result["missing_deadlines"] == 0,
        "index_exhausted": not bool(page.get("LastEvaluatedKey")),
        "evaluated": len(data), "missing_rows": missing, "limit": SAMPLE_LIMIT,
        "index_consistency": "eventual", "cohort": "newest_by_creation",
    }}


def history(service, actor, case, params):
    scope = "compliance#" + case["case_id"]
    key = cases.cursor(params, {"scope": scope}, {"scope", "event_id"})
    page = service.table("AUDIT_TABLE_NAME").query(
        KeyConditionExpression=Key("scope").eq(scope) & Key("event_id").lte(f"{int(case['sequence']):012d}"),
        FilterExpression=Attr("action").is_in(sorted(FIELDS)), ConsistentRead=True, ScanIndexForward=False, Limit=25,
        **({"ExclusiveStartKey": key} if key else {}),
    )
    events = []
    for row in page.get("Items", []):
        event = {field: value for field, value in row.items() if field not in ("scope", "private_reason")}
        permission = "compliance.retention" if row["action"] in RETENTION_ACTIONS else "compliance.reassign"
        if permission in actor.permissions and "private_reason" in row:
            event["reason"] = row["private_reason"]
        events.append(event)
    return {"events": events, "next_token": encode(page["LastEvaluatedKey"]) if page.get("LastEvaluatedKey") else None}


def change_retention(case, action, data, config, at, actor):
    reason = text(data["reason"], "Reason", 700)
    status = policy.retention(case, config, at)
    marker = {"at": at.isoformat(), "by": actor.subject}
    if action == "set_hold":
        cases.require_state(not status["legal_hold"], "A legal hold is already active")
        case["legal_hold"] = marker
    elif action == "release_hold":
        cases.require_state(bool(status["legal_hold"]), "A legal hold is not active")
        case.pop("legal_hold")
    elif action == "archive":
        cases.require_state(status["status"] == "eligible", "The case is not eligible for archive")
        case["archive"] = marker
    else:
        cases.require_state(bool(status["archive"]), "The case is not archived")
        case.pop("archive")
    return {"private_reason": reason}


def evaluate_escalations(service, case, config, at):
    if case["state"] in policy.CLOSED:
        raise Problem(409, "A terminal case cannot be escalated")
    reviewer = case.get("reviewer")
    eligibility_status = reviewer_status(service, reviewer) if reviewer else None
    candidates = policy.alert_candidates(policy.deadlines(case, config, at), config, at, eligibility_status)
    alerts = case.setdefault("escalations", {})
    added = []
    for identity, detail in candidates.items():
        cycle = {
            "unassigned": case.get("unassigned_since") or case["created_at"],
            "reviewer_ineligible": case.get("reviewer_assignment") or reviewer,
        }.get(identity)
        identifier = identity if not cycle else identity + "#" + hashlib.sha256(cycle.encode()).hexdigest()[:24]
        if (alerts.get(identity) or {}).get("id") == identifier:
            continue
        alerts[identity] = {"id": identifier, "state": "OPEN", "rule": identity.split("#", 1)[0],
                            "detected_at": at.isoformat(), **detail}
        added.append(identifier)
    return {"escalation_ids": added} if added else None


def mutate(service, actor, case, data, config, at, request_id):
    action = data.get("action")
    if not isinstance(action, str) or action not in FIELDS or set(data) != {"action", "expected_revision", *FIELDS[action]}:
        raise Problem(400, "Invalid compliance operations request")
    cases.require_state(data["expected_revision"] == case["revision"], "Case changed; refresh before updating")
    original = {"revision": case["revision"], "sequence": case["sequence"]}
    conditions = []
    if action == "reassign":
        reason = text(data["reason"], "Reassignment reason", 700)
        subject = data["reviewer"]
        cases.require_state(eligibility(service, actor, case, subject) == "eligible", "The proposed reviewer is ineligible")
        detail = {"previous_reviewer": case["reviewer"], "new_reviewer": subject, "private_reason": reason}
        case.update(reviewer=subject, reviewer_assignment=case["revision"], managed_review=True)
        case.pop("unassigned_since", None)
        if case["state"] == "OPEN":
            case["state"] = "IN_REVIEW"
        conditions.append(account_guard(service, subject))
    elif action in RETENTION_ACTIONS:
        detail = change_retention(case, action, data, config, at, actor)
    elif action == "evaluate_escalations":
        detail = evaluate_escalations(service, case, config, at)
        if detail is None:
            return view(case, config, at)
    else:
        identifier = data["escalation_id"]
        if not isinstance(identifier, str) or len(identifier) > 70:
            raise Problem(400, "Invalid escalation identifier")
        alert = next((alert for alert in case.get("escalations", {}).values() if alert["id"] == identifier), None)
        if not alert:
            raise Problem(404, "Escalation is unavailable")
        if alert["state"] == "ACKNOWLEDGED":
            return view(case, config, at)
        alert.update(state="ACKNOWLEDGED", acknowledged_at=at.isoformat(), acknowledged_by=actor.subject)
        detail = {"escalation_id": identifier}
    cases.commit(service, actor, case, original, action, request_id, conditions=conditions, detail=detail)
    return view(case, config, at)


def handle(service, method, path, actor, data, params, request_id):
    config, at = policy.configuration(), policy.clock()
    if path == PATH:
        if params:
            raise Problem(400, "Unexpected backlog parameters")
        return backlog(service, config, at)
    identifier = path[len(cases.ROOT) + 1:].split("/", 1)[0]
    case = cases.get(service, identifier)
    if not case:
        raise Problem(404, "Case is unavailable")
    if path.endswith("/history"):
        return history(service, actor, case, params)
    if params:
        raise Problem(400, "Unexpected case operations parameters")
    if method == "GET":
        return view(case, config, at)
    if method == "POST":
        if set(data) != {"reviewer"}:
            raise Problem(400, "Provide one reviewer subject ID")
        return {"eligibility": eligibility(service, actor, case, data["reviewer"])}
    return mutate(service, actor, case, data, config, at, request_id)
