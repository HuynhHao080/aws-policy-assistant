"""Versioned compliance cases, independent review and transaction-backed audit."""
import base64
import json
import re
import time
from uuid import uuid4

from boto3.dynamodb.conditions import Key
from boto3.dynamodb.types import TypeSerializer
from botocore.exceptions import ClientError

try:
    from . import compliance_evidence as evidence, policy_versions as versions
    from .authorization import AuthorizationError
    from .policy_validity import active as policy_active
    from .quality import account_guard
    from .service import Problem, encode, now, text
except ImportError:
    import compliance_evidence as evidence
    import policy_versions as versions
    from authorization import AuthorizationError
    from policy_validity import active as policy_active
    from quality import account_guard
    from service import Problem, encode, now, text


INDEX = "ComplianceCaseQueue"
QUEUE = "compliance"
ROOT = "/admin/compliance/cases"
ID = re.compile(r"[a-f0-9]{32}")
POLICY_ID = re.compile(r"[A-Za-z0-9_-]{1,80}")
MAX_TASKS = 8
encode_value = TypeSerializer().serialize


def encoded(value):
    return {key: encode_value(field) for key, field in value.items()}


def table(service):
    return service.table("USAGE_TABLE_NAME")


def get(service, case_id):
    return table(service).get_item(Key={"pk": "compliance#" + case_id}, ConsistentRead=True).get("Item")


def commit(service, actor, case, original, action, request_id, *, conditions=(), detail=None):
    stamp = now()
    case.update(updated_at=stamp, revision=uuid4().hex, sequence=(original["sequence"] if original else 0) + 1)
    put = {"TableName": table(service).name, "Item": encoded(case),
           "ConditionExpression": "attribute_not_exists(pk)"}
    if original:
        put.update(ConditionExpression="#rev=:rev", ExpressionAttributeNames={"#rev": "revision"},
                   ExpressionAttributeValues=encoded({":rev": original["revision"]}))
    audit_name = service.table("AUDIT_TABLE_NAME").name
    event = {"scope": "compliance#" + case["case_id"], "event_id": f"{int(case['sequence']):012d}",
             "at": stamp, "actor": actor.subject, "action": action, "state": case["state"],
             "request_id": request_id, **(detail or {})}
    admin_event = {"scope": "admin", "event_id": stamp + "#" + uuid4().hex, "actor": actor.subject,
                   "action": "compliance." + action, "resource": case["case_id"], "request_id": request_id,
                   "expires_at": int(time.time()) + 90 * 86400}
    try:
        service.client("dynamodb").transact_write_items(TransactItems=[
            account_guard(service, actor.subject), {"Put": put}, *conditions,
            *({"Put": {"TableName": audit_name, "Item": encoded(row),
                       "ConditionExpression": "attribute_not_exists(event_id)"}} for row in (event, admin_event)),
        ])
    except ClientError as exc:
        reasons = exc.response.get("CancellationReasons", [])
        if exc.response["Error"]["Code"] == "TransactionCanceledException" and any(
            reason.get("Code") in ("ConditionalCheckFailed", "TransactionConflict") for reason in reasons
        ):
            raise Problem(409, "Case or evidence changed; refresh before retrying") from None
        raise


def summary(case):
    return {key: case[key] for key in (
        "case_id", "state", "revision", "created_at", "updated_at", "opened_by", "reviewer",
    )} | {"policy_id": case["finding"]["draft"]["policy_id"], "kind": case["finding"]["kind"]}


def view(case, actor):
    subject = actor.subject
    eligible = not review_conflict(case, subject)
    return summary(case) | {key: case[key] for key in ("finding", "provenance", "decision", "tasks", "resolution")} | {
        "viewer": {"reviewer": case["reviewer"] == subject,
                   "can_claim_review": eligible and "compliance.review" in actor.permissions and not case["reviewer"]
                   and case["state"] in ("OPEN", "REMEDIATING"),
                   "can_remediate": "compliance.remediate" in actor.permissions
                   and subject not in (case["reviewer"], (case["decision"] or {}).get("by")),
                   "subject": subject},
    }


def create(service, actor, data, request_id):
    source = data.get("source")
    field = "execution_id" if source == "analysis" else "policy_id"
    form = ID if field == "execution_id" else POLICY_ID
    if (source not in ("analysis", "conflict") or set(data) != {"source", field, "finding_id"}
            or not isinstance(data.get(field), str) or not form.fullmatch(data[field])
            or not isinstance(data.get("finding_id"), str) or not ID.fullmatch(data["finding_id"])):
        raise Problem(400, "Provide a server-issued finding reference")
    finding, provenance, author, conditions = evidence.intake(service, actor, data)
    case_id = finding["id"]
    existing = get(service, case_id)
    if existing:
        return view(existing, actor)
    stamp = now()
    case = {"pk": "compliance#" + case_id, "case_id": case_id, "case_queue": QUEUE,
            "case_order": stamp + "#" + case_id, "created_at": stamp, "state": "OPEN",
            "opened_by": actor.subject, "draft_author": author, "reviewer": None, "finding": finding,
            "provenance": provenance, "decision": None, "tasks": [], "resolution": None}
    try:
        commit(service, actor, case, None, "opened", request_id, conditions=conditions)
    except Problem as exc:
        existing = get(service, case_id) if exc.status == 409 else None
        if existing:
            return view(existing, actor)
        raise
    return view(case, actor)


def cursor(params, expected, fields):
    if set(params) - {"next_token"}:
        raise Problem(400, "Invalid pagination parameters")
    token = params.get("next_token")
    if token is None:
        return None
    try:
        if not isinstance(token, str) or not 0 < len(token) <= 1000:
            raise ValueError()
        value = json.loads(base64.b64decode(token, altchars=b"-_", validate=True))
        if (set(value) != fields or any(not isinstance(field, str) or not 0 < len(field) <= 160 for field in value.values())
                or any(value[key] != content for key, content in expected.items())):
            raise ValueError()
        if "case_order" in value:
            timestamp, identifier = value["case_order"].rsplit("#", 1)
            if (not re.fullmatch(r"[0-9TZ:+.\-]{20,40}", timestamp) or not ID.fullmatch(identifier)
                    or value["pk"] != "compliance#" + identifier):
                raise ValueError()
        elif not re.fullmatch(r"[0-9]{12}", value["event_id"]):
            raise ValueError()
        return value
    except (ValueError, KeyError, TypeError, AttributeError):
        raise Problem(400, "Invalid pagination token") from None


def listing(service, params):
    key = cursor(params, {"case_queue": QUEUE}, {"case_queue", "case_order", "pk"})
    page = table(service).query(IndexName=INDEX, KeyConditionExpression=Key("case_queue").eq(QUEUE),
                                ScanIndexForward=False, Limit=20, **({"ExclusiveStartKey": key} if key else {}))
    cases = [case for entry in page.get("Items", []) if (case := get(service, entry["pk"].split("#", 1)[1]))]
    return {"cases": [summary(case) for case in cases],
            "next_token": encode(page["LastEvaluatedKey"]) if page.get("LastEvaluatedKey") else None}


def audit_report(service, case, params):
    scope = "compliance#" + case["case_id"]
    key = cursor(params, {"scope": scope}, {"scope", "event_id"})
    page = service.table("AUDIT_TABLE_NAME").query(
        KeyConditionExpression=Key("scope").eq(scope) & Key("event_id").lte(f"{int(case['sequence']):012d}"),
        ConsistentRead=True, Limit=25, **({"ExclusiveStartKey": key} if key else {}),
    )
    references = [{field: value for field, value in case["finding"][slot].items() if field != "excerpt" and field != "title"}
                  for slot in ("draft", "published")]
    events = [{field: value for field, value in row.items() if field not in ("scope", "private_reason")}
              for row in page.get("Items", [])]
    return {"case": summary(case), "as_of_sequence": case["sequence"], "evidence": references,
            "remediation": [{key: task.get(key) for key in ("task_id", "state", "evidence")} for task in case["tasks"]],
            "events": events, "next_token": encode(page["LastEvaluatedKey"]) if page.get("LastEvaluatedKey") else None}


def require_state(condition, message):
    if not condition:
        raise Problem(409, message)


def task_evidence(service, case, ref):
    current, head, snapshot = evidence.remediation(service, case, ref["policy_id"], ref["version_id"], int(ref["line"]))
    if current != ref:
        raise Problem(409, "Remediation evidence changed; return the task for a new submission")
    if not policy_active(snapshot["fields"]):
        raise Problem(409, "The remediation publication is not currently effective")
    return head, snapshot


def review_conflict(case, subject):
    return subject in (case["opened_by"], case["draft_author"]) or any(
        subject in (task.get("assignee"), task.get("submitted_by")) for task in case["tasks"]
    )


def check_reviewer(service, case, subject):
    try:
        from .compliance_operations import validate_review_actor
    except ImportError:
        from compliance_operations import validate_review_actor
    validate_review_actor(service, case, subject)


def review(service, actor, case, data):
    action = data["action"]
    state = case["state"]
    subject = actor.subject
    extra = {}
    conditions = []
    if action == "claim_review":
        if review_conflict(case, subject):
            raise AuthorizationError(403)
        require_state(state in ("OPEN", "REMEDIATING") and not case["reviewer"], "Review is already assigned")
        check_reviewer(service, case, subject)
        case.update(reviewer=subject, reviewer_assignment=case["revision"], state="IN_REVIEW" if state == "OPEN" else state)
        case.pop("unassigned_since", None)
        extra["reviewer"] = subject
        return conditions, extra
    if case["reviewer"] != subject:
        raise AuthorizationError(403)
    check_reviewer(service, case, subject)
    if action == "release_review":
        require_state(state in ("IN_REVIEW", "REMEDIATING"), "This review cannot be released")
        case.update(reviewer=None, state="OPEN" if state == "IN_REVIEW" else state, unassigned_since=now())
        case.pop("reviewer_assignment", None)
        extra["reviewer"] = subject
    elif action == "decide":
        require_state(state == "IN_REVIEW", "Case is not awaiting a decision")
        decision = data["decision"]
        if decision not in ("confirm", "dismiss"):
            raise Problem(400, "Invalid decision")
        if decision == "confirm":
            author, conditions = evidence.verify_original(service, case["finding"])
            if subject == author:
                raise AuthorizationError(403)
        case["decision"] = {"outcome": decision, "by": subject, "at": now(), "reason": text(data["reason"], "Reason", 700)}
        case["state"] = "REMEDIATING" if decision == "confirm" else "DISMISSED"
        extra["decision"] = decision
    elif action == "add_task":
        require_state(state == "REMEDIATING" and len(case["tasks"]) < MAX_TASKS, "Cannot add another task")
        task = {"task_id": uuid4().hex, "title": text(data["title"], "Task title", 180), "state": "OPEN", "created_at": now()}
        case["tasks"].append(task)
        extra["task_id"] = task["task_id"]
    elif action == "resolve":
        require_state(state == "REMEDIATING" and case["tasks"] and all(
            task["state"] == "VERIFIED" for task in case["tasks"]), "Verify every remediation task before closing")
        results = [task_evidence(service, case, task["evidence"]) for task in case["tasks"]]
        conditions = evidence.guards(service, [head for head, _ in results], [snapshot for _, snapshot in results])
        case.update(state="RESOLVED", resolution={"by": subject, "at": now(), "reason": text(data["reason"], "Reason", 700)})
    return conditions, extra


def task_change(service, actor, case, data):
    require_state(case["state"] == "REMEDIATING", "Case is not in remediation")
    subject = actor.subject
    action = data["action"]
    task = next((item for item in case["tasks"] if item["task_id"] == data["task_id"]), None)
    if not task:
        raise Problem(404, "Task is unavailable")
    detail = {"task_id": task["task_id"]}
    conditions = []
    if action == "claim_task":
        if subject in (case["reviewer"], case["decision"]["by"]):
            raise AuthorizationError(403)
        require_state(task["state"] == "OPEN", "Task is already assigned")
        task.update(state="ASSIGNED", assignee=subject)
    elif action in ("release_task", "unassign_task"):
        if subject != (task.get("assignee") if action == "release_task" else case["reviewer"]):
            raise AuthorizationError(403)
        if action == "unassign_task":
            check_reviewer(service, case, subject)
        require_state(task["state"] == "ASSIGNED", "Only an assigned task can be released")
        task.update(state="OPEN", assignee=None)
    elif action == "submit_task":
        if task.get("assignee") != subject or subject in (case["reviewer"], case["decision"]["by"]):
            raise AuthorizationError(403)
        require_state(task["state"] == "ASSIGNED", "Claim the task before submitting evidence")
        if (type(data["line"]) is not int or not 1 <= data["line"] <= 10000 or not isinstance(data["policy_id"], str)
                or not POLICY_ID.fullmatch(data["policy_id"])):
            raise Problem(400, "A policy, exact version and line are required")
        ref, head, frozen = evidence.remediation(service, case, data["policy_id"],
                                                versions.validated_version(data["version_id"]), data["line"])
        conditions = evidence.guards(service, [head], [frozen])
        task.update(state="SUBMITTED", evidence=ref, submitted_by=subject, submitted_at=now(),
                    work_note=text(data["reason"], "Remediation explanation", 700), review=None)
        detail["evidence"] = ref
    else:
        if case["reviewer"] != subject or subject in (task.get("submitted_by"), task.get("assignee")):
            raise AuthorizationError(403)
        check_reviewer(service, case, subject)
        require_state(task["state"] in (("SUBMITTED", "VERIFIED") if action == "return_task" else ("SUBMITTED",)),
                      "The task is not eligible for this review")
        if action == "verify_task":
            head, snapshot = task_evidence(service, case, task["evidence"])
            conditions = evidence.guards(service, [head], [snapshot])
            detail["evidence"] = task["evidence"]
        task.update(state="VERIFIED" if action == "verify_task" else "ASSIGNED",
                    review={"by": subject, "at": now(), "reason": text(data["reason"], "Verification rationale", 700)})
    return conditions, detail


FIELDS = {
    "claim_review": (), "release_review": (), "decide": ("decision", "reason"), "add_task": ("title",),
    "resolve": ("reason",), "claim_task": ("task_id",), "release_task": ("task_id",), "unassign_task": ("task_id",),
    "submit_task": ("task_id", "policy_id", "version_id", "line", "reason"),
    "verify_task": ("task_id", "reason"), "return_task": ("task_id", "reason"),
}


def handle(service, method, path, actor, data, params, request_id):
    if path == ROOT:
        return listing(service, params) if method == "GET" else create(service, actor, data, request_id)
    identifier = path[len(ROOT) + 1:].split("/", 1)[0]
    case = get(service, identifier)
    if not case:
        raise Problem(404, "Case is unavailable")
    if method == "GET":
        return audit_report(service, case, params) if path.endswith("/audit") else view(case, actor)
    action = data.get("action")
    if not isinstance(action, str) or action not in FIELDS or set(data) != {"action", "expected_revision", *FIELDS[action]}:
        raise Problem(400, "Invalid case update")
    if "task_id" in data and (not isinstance(data["task_id"], str) or not ID.fullmatch(data["task_id"])):
        raise Problem(400, "Invalid task identifier")
    require_state(data["expected_revision"] == case["revision"], "Case changed; refresh before updating")
    original = {"revision": case["revision"], "sequence": case["sequence"]}
    operation = task_change if "task_id" in data else review
    conditions, detail = operation(service, actor, case, data)
    commit(service, actor, case, original, action, request_id, conditions=conditions, detail=detail)
    return view(case, actor)
