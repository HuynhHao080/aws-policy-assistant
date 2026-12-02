"""Supervisor, DynamoDB checkpoints, and owner-scoped analysis HTTP routes."""
import base64
import hashlib
import json
import logging
import os
import re
import time
from dataclasses import asdict
from uuid import uuid4

from boto3.dynamodb.conditions import Key
from boto3.dynamodb.types import TypeSerializer
from botocore.exceptions import BotoCoreError, ClientError

try:
    from . import analysis_agents as agents, policy_versions as versions
    from .policy_conflict_engine import MODEL
    from .policy_validity import today
    from .quality import account_guard
    from .service import Problem, bedrock_enabled, encode, now
except ImportError:
    import analysis_agents as agents
    import policy_versions as versions
    from policy_conflict_engine import MODEL
    from policy_validity import today
    from quality import account_guard
    from service import Problem, bedrock_enabled, encode, now

WORKFLOW = "draft_impact"
INDEX = "AnalysisByOwner"
TERMINAL = {"COMPLETED", "FAILED", "CANCELLED", "PARTIAL"}
TRANSITIONS = {
    "REQUESTED": ("AUTHORIZED", ("supervisor",)),
    "AUTHORIZED": ("RETRIEVING", ("supervisor",)),
    "RETRIEVING": ("ANALYZING", ("retrieval",)),
    "ANALYZING": ("VERIFYING", ("conflict",)),
    "VERIFYING": ("REPORTING", ("verification", "risk")),
    "REPORTING": ("COMPLETED", ("reporting",)),
}
ATTEMPTS = 2
LEASE_SECONDS = 35
STEP_SECONDS = 26
RUN_SECONDS = 15 * 60
RETENTION = 30 * 86400
PAGE_SIZE = 10
ID = re.compile(r"[a-f0-9]{32}")
KEY = re.compile(r"[A-Za-z0-9_-]{16,80}")
LOCATION = re.compile(r"/admin/analysis(?:/([a-f0-9]{32})(?:/(advance|report|cancel))?)?")
serialize = TypeSerializer().serialize
log = logging.getLogger(__name__)


def encoded(item):
    return {key: serialize(value) for key, value in item.items()}


def model_enabled():
    return (os.environ.get("ANALYSIS_AI_ENABLED") == "true" and os.environ.get("CONFLICT_AI_ENABLED") == "true"
            and bedrock_enabled())


def pk(owner, execution_id):
    return f"analysis#{owner}#{execution_id}"


def usage(service):
    return service.table("USAGE_TABLE_NAME")


def active(service, actor, execution_id):
    actor.require(agents.PERMISSIONS)
    item = usage(service).get_item(Key={"pk": pk(actor.subject, execution_id)}, ConsistentRead=True).get("Item")
    if item and item.get("analysis_owner") == actor.subject and item.get("expires_at", 0) > time.time():
        return item
    return None


def view(row):
    fields = ("execution_id", "workflow", "state", "revision", "started_at", "updated_at",
              "completed_at", "steps", "warnings", "error", "report_ref", "model", "attempt")
    return {name: row[name] for name in fields if name in row} | {
        "policy_id": row["plan"]["policy_id"], "draft_version_id": row["plan"]["draft_version_id"],
        "in_flight": row.get("lease_until", 0) > time.time(),
        "resumable": row["state"] not in TERMINAL,
    }


def transaction(service, actor, row, previous=None, *, extra=(), action=None, request_id=None):
    """Fence every mutation against competing writers and active account deletion."""
    actor.require(agents.PERMISSIONS)
    if row["analysis_owner"] != actor.subject:
        raise Problem(404, "Analysis is unavailable")
    write = {"TableName": usage(service).name, "Item": encoded(row),
             "ConditionExpression": "attribute_not_exists(pk) OR expires_at<=:now",
             "ExpressionAttributeValues": encoded({":now": int(time.time())})}
    if previous:
        write.update(ConditionExpression="#rev=:rev AND analysis_owner=:owner AND expires_at>:now",
                     ExpressionAttributeNames={"#rev": "revision"},
                     ExpressionAttributeValues=encoded({":rev": previous["revision"], ":owner": actor.subject,
                                                        ":now": int(time.time())}))
    operations = [account_guard(service, actor.subject), {"Put": write}, *extra]
    if action:
        audit = {"scope": "admin", "event_id": now() + "#" + uuid4().hex, "actor": actor.subject,
                 "action": action, "resource": row["execution_id"], "request_id": request_id,
                 "expires_at": int(time.time()) + RETENTION}
        operations.append({"Put": {"TableName": service.table("AUDIT_TABLE_NAME").name, "Item": encoded(audit)}})
    service.client("dynamodb").transact_write_items(TransactItems=operations)


def rejection(exc):
    if isinstance(exc, ClientError) and exc.response["Error"]["Code"] == "TransactionCanceledException":
        return [reason.get("Code") for reason in exc.response.get("CancellationReasons", [])]
    return []


def replace(service, actor, row, previous, action=None, request_id=None):
    try:
        transaction(service, actor, row, previous, action=action, request_id=request_id)
    except ClientError as exc:
        if set(rejection(exc)) & {"ConditionalCheckFailed", "TransactionConflict"}:
            raise Problem(409, "Analysis changed; refresh its status") from None
        raise


def quota_writes(service, owner, stamp):
    limits = ((f"analysisquota#user#{owner}#{stamp[:10]}", 8),
              (f"analysisquota#global#{stamp[:7]}", int(os.environ.get("ANALYSIS_PER_MONTH", "200"))))
    return [{"Update": {
        "TableName": usage(service).name, "Key": {"pk": {"S": key}},
        "UpdateExpression": "SET expires_at=:ttl ADD #count :one",
        "ConditionExpression": "attribute_not_exists(#count) OR #count<:limit",
        "ExpressionAttributeNames": {"#count": "count"},
        "ExpressionAttributeValues": encoded({":ttl": int(time.time()) + 65 * 86400, ":one": 1, ":limit": limit}),
    }} for key, limit in limits]


def start(service, actor, data, request_id):
    actor.require(agents.PERMISSIONS)
    if (set(data) - {"workflow", "policy_id", "draft_version_id", "idempotency_key", "classify"}
            or data.get("workflow") != WORKFLOW or type(data.get("classify", False)) is not bool
            or not isinstance(data.get("policy_id"), str) or not agents.POLICY_ID.fullmatch(data["policy_id"])
            or not isinstance(data.get("idempotency_key"), str) or not KEY.fullmatch(data["idempotency_key"])):
        raise Problem(400, "Invalid analysis request")
    version = versions.validated_version(data["draft_version_id"]) if "draft_version_id" in data else None
    execution_id = hashlib.sha256(f"{actor.subject}\0{data['idempotency_key']}".encode()).hexdigest()[:32]
    spec = {"policy_id": data["policy_id"], "expected_draft_version": version, "classify": data.get("classify", False)}

    def replay(existing):
        if existing["request"] != spec:
            raise Problem(409, "Idempotency key was used for a different request")
        return view(existing)

    existing = active(service, actor, execution_id)
    if existing:
        return replay(existing)
    if spec["classify"] and not model_enabled():
        raise Problem(409, "Analysis model classification is disabled")
    head = agents.draft(service, actor, spec["policy_id"], version)
    stamp = now()
    plan = agents.Plan(spec["policy_id"], head["draft_version_id"], versions.checksum(head["draft_data"]), today(), spec["classify"])
    row = {"pk": pk(actor.subject, execution_id), "analysis_owner": actor.subject,
           "analysis_order": f"{stamp}#{execution_id}", "execution_id": execution_id, "request": spec,
           "workflow": WORKFLOW, "plan": asdict(plan), "state": "REQUESTED", "revision": uuid4().hex, "attempt": 0,
           "started_at": stamp, "updated_at": stamp, "deadline": int(time.time()) + RUN_SECONDS,
           "expires_at": int(time.time()) + RETENTION, "steps": [], "warnings": []}
    try:
        transaction(service, actor, row, extra=quota_writes(service, actor.subject, stamp),
                    action="analysis.requested", request_id=request_id)
    except ClientError as exc:
        reasons = rejection(exc)
        if not reasons:
            raise
        existing = active(service, actor, execution_id)
        if existing:
            return replay(existing)
        if "ConditionalCheckFailed" in reasons[2:4]:
            raise Problem(429, "Analysis start quota reached") from None
        raise Problem(409, "Analysis request changed; retry with the same key") from None
    return view(row)


def listing(service, actor, params):
    actor.require(agents.PERMISSIONS)
    if set(params) - {"next_token"}:
        raise Problem(400, "Invalid analysis history parameters")
    args = {"IndexName": INDEX, "KeyConditionExpression": Key("analysis_owner").eq(actor.subject),
            "ScanIndexForward": False, "Limit": PAGE_SIZE}
    token = params.get("next_token")
    if token is not None:
        try:
            if not isinstance(token, str) or not 0 < len(token) <= 1200:
                raise ValueError()
            cursor = json.loads(base64.b64decode(token, altchars=b"-_", validate=True))
            identifier = cursor["pk"].rsplit("#", 1)[-1]
            if (set(cursor) != {"pk", "analysis_owner", "analysis_order"} or not ID.fullmatch(identifier)
                    or cursor["analysis_owner"] != actor.subject or cursor["pk"] != pk(actor.subject, identifier)
                    or not re.fullmatch(r"[0-9TZ:+.\-]{20,40}#[a-f0-9]{32}", cursor["analysis_order"])
                    or not cursor["analysis_order"].endswith("#" + identifier)):
                raise ValueError()
            args["ExclusiveStartKey"] = cursor
        except (TypeError, AttributeError, KeyError, ValueError):
            raise Problem(400, "Invalid analysis cursor") from None
    page = usage(service).query(**args)
    rows = []
    for entry in page.get("Items", []):
        execution = active(service, actor, entry["pk"].rsplit("#", 1)[-1])
        if execution:
            rows.append(view(execution))
    return {"executions": rows,
            "next_token": encode(page["LastEvaluatedKey"]) if page.get("LastEvaluatedKey") else None,
            "classification_available": model_enabled()}


def trace(row, request_id, agents_used, result, duration_ms):
    log.info("%s", json.dumps({"event": "analysis_step", "request_id": request_id,
                              "execution_id": row["execution_id"], "state": row["state"],
                              "agents": agents_used, "outcome": result, "duration_ms": duration_ms}))


def finish(row, state, error=None):
    row.update(state=state, completed_at=now(), error=error)
    row.pop("retrieval", None)
    row.pop("detection", None)
    row.pop("verified", None)


def check_time(row, deadline, reserve=0):
    if time.monotonic() + reserve >= deadline or time.time() + reserve >= row["deadline"]:
        raise Problem(503, "Analysis step time budget exceeded")


def run_step(service, actor, row, allow_model, check_budget):
    actor.require(agents.PERMISSIONS)
    if row["analysis_owner"] != actor.subject or row["workflow"] != WORKFLOW:
        raise Problem(404, "Analysis is unavailable")
    plan = agents.Plan(**row["plan"])
    state = row["state"]
    check_budget()
    if state in ("REQUESTED", "AUTHORIZED"):
        agents.draft(service, actor, plan.policy_id, plan.draft_version_id, plan.draft_checksum)
    elif state == "RETRIEVING":
        result = agents.retrieval_agent(service, actor, plan)
        row["retrieval"] = {"sources": result["sources"]}
        row["warnings"] += result["warnings"]
    elif state == "ANALYZING":
        result = agents.conflict_agent(service, actor, plan, allow_model, check_budget)
        row["detection"] = {"findings": result["findings"], "checked_policies": result["checked_policies"]}
        row["warnings"] += result["warnings"]
        if result["model"]:
            row["model"] = result["model"]
    elif state == "VERIFYING":
        verified = agents.verification_agent(service, actor, plan, row.get("retrieval", {}),
                                             row.get("detection", {}), check_budget)
        row["warnings"] += verified["warnings"]
        row["verified"] = verified
    elif state == "REPORTING":
        row["report"] = agents.reporting_agent(plan, row["verified"], row["warnings"],
                                               row.get("detection", {}).get("checked_policies"))
        row["report_ref"] = f"/admin/analysis/{row['execution_id']}/report"
    check_budget()


def step_failure(row, state, code, can_retry):
    if can_retry and row["attempt"] < ATTEMPTS:
        return state, "retryable"
    if state not in ("RETRIEVING", "ANALYZING") or code == "source_changed":
        finish(row, "FAILED", code)
        return "FAILED", "failed"
    row["warnings"].append(state.lower() + "_" + code)
    return TRANSITIONS[state][0], "partial"


def advance(service, actor, prior, expected, request_id):
    if prior["state"] in TERMINAL:
        return view(prior)
    if prior["revision"] != expected or prior.get("lease_until", 0) > time.time():
        raise Problem(409, "Analysis changed or is already running; refresh its status")
    base = {**prior, "revision": uuid4().hex, "updated_at": now()}
    if time.time() >= prior["deadline"]:
        finish(base, "FAILED", "run_deadline")
        base.pop("lease_until", None)
        replace(service, actor, base, prior, "analysis.failed", request_id)
        return view(base)
    state = prior["state"]
    next_state, actors = TRANSITIONS[state]
    if prior["attempt"] >= ATTEMPTS:
        base["state"], outcome = step_failure(base, state, "interrupted", False)
        base["steps"] = (prior["steps"] + [{"state": state, "agents": list(actors), "attempt": int(prior["attempt"]),
                                            "outcome": outcome, "error": "interrupted", "duration_ms": 0}])
        base.pop("lease_until", None)
        base["attempt"] = 0
        replace(service, actor, base, prior, "analysis.failed" if base["state"] == "FAILED" else None, request_id)
        return view(base)
    started = time.monotonic()
    requested_model = state == "ANALYZING" and prior["plan"]["model_requested"]
    allow_model = requested_model and not prior.get("model_reserved") and model_enabled()
    claim = {**base, "attempt": prior["attempt"] + 1, "lease_until": int(time.time()) + LEASE_SECONDS}
    if allow_model:
        # A lost response or interrupted Lambda cannot trigger a second paid attempt.
        claim["model_reserved"] = True
        claim["model"] = {"model_id": MODEL, "outcome": "reserved"}
    replace(service, actor, claim, prior)
    result = {**claim, "warnings": list(claim["warnings"])}
    code = None
    try:
        run_step(service, actor, result, allow_model, lambda reserve=0: check_time(claim, started + STEP_SECONDS, reserve))
        outcome = "succeeded"
    except (Problem, ClientError, BotoCoreError) as exc:
        # Retain the last checkpoint, even when a tool failed after returning some work.
        result = {**claim, "warnings": list(claim["warnings"])}
        status = exc.status if isinstance(exc, Problem) else 503
        code = {409: "source_changed", 502: "invalid_output"}.get(status, "tool_unavailable")
        next_state, outcome = step_failure(result, state, code, status >= 503)
    if requested_model and result.get("model", {}).get("outcome") == "reserved":
        result["model"] = {"model_id": MODEL, "outcome": "unverified"}
    elapsed = round((time.monotonic() - started) * 1000)
    summary = {"state": state, "agents": list(actors), "attempt": int(claim["attempt"]),
               "outcome": outcome, "duration_ms": elapsed}
    if code:
        summary["error"] = code
    result.update(state=next_state, revision=uuid4().hex, updated_at=now(), steps=claim["steps"] + [summary],
                  attempt=claim["attempt"] if next_state == state else 0)
    result.pop("lease_until", None)
    result["warnings"] = sorted(set(result["warnings"]))
    if next_state == "COMPLETED":
        finish(result, "PARTIAL" if result["warnings"] else "COMPLETED")
    action = "analysis." + result["state"].lower() if result["state"] in TERMINAL else None
    replace(service, actor, result, claim, action, request_id)
    trace(result, request_id, list(actors), outcome, elapsed)
    return view(result)


def handle(service, method, path, actor, data, params, request_id):
    actor.require(agents.PERMISSIONS)
    route = LOCATION.fullmatch(path)
    if not route:
        raise Problem(404, "Analysis is unavailable")
    identifier, action = route.groups()
    if identifier is None:
        return listing(service, actor, params) if method == "GET" else start(service, actor, data, request_id)
    row = active(service, actor, identifier)
    if not row:
        raise Problem(404, "Analysis is unavailable")
    if method == "GET" and action == "report":
        if "report" not in row or row["state"] not in ("COMPLETED", "PARTIAL"):
            raise Problem(409, "Analysis report is not available")
        return {"execution_id": identifier, "state": row["state"], "report": row["report"]}
    if method == "GET" and not action:
        return view(row)
    if method == "POST" and action == "advance":
        if set(data) != {"expected_revision"} or not isinstance(data["expected_revision"], str) or not ID.fullmatch(data["expected_revision"]):
            raise Problem(400, "An execution revision is required")
        return advance(service, actor, row, data["expected_revision"], request_id)
    if method == "POST" and action == "cancel":
        if data:
            raise Problem(400, "Unexpected cancellation parameters")
        if row["state"] in TERMINAL:
            return view(row)
        result = {**row, "revision": uuid4().hex, "updated_at": now()}
        finish(result, "CANCELLED")
        result.pop("lease_until", None)
        replace(service, actor, result, row, "analysis.cancelled", request_id)
        return view(result)
    raise Problem(405, "Unsupported analysis operation")
