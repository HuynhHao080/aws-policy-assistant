"""Resolve only server-issued finding and publication references."""
import time

try:
    from . import analysis_workflow as analysis, policy_conflict_engine as conflicts, policy_versions as versions
    from .analysis_agents import Evidence, FINDING_KINDS, excerpt_hash
    from .policy_admin import expected_condition, revision
    from .policy_validity import today
    from .service import Problem
except ImportError:
    import analysis_workflow as analysis
    import policy_conflict_engine as conflicts
    import policy_versions as versions
    from analysis_agents import Evidence, FINDING_KINDS, excerpt_hash
    from policy_admin import expected_condition, revision
    from policy_validity import today
    from service import Problem


def guards(service, heads, snapshots):
    conditions = [{"ConditionCheck": {
        "TableName": service.policies.name, "Key": {"policy_id": {"S": row["policy_id"]}},
        **expected_condition(row, revision(row)),
    }} for row in {item["policy_id"]: item for item in heads}.values()]
    for row in {(item["policy_id"], item["version_id"]): item for item in snapshots}.values():
        conditions.append({"ConditionCheck": {
            "TableName": versions.versions_table(service).name,
            "Key": {key: {"S": row[key]} for key in ("policy_id", "version_id")},
            "ConditionExpression": "content_checksum=:checksum",
            "ExpressionAttributeValues": {":checksum": {"S": row["content_checksum"]}},
        }})
    return conditions


def publication(service, policy_id, version_id):
    head = conflicts.current_policy(service, policy_id)
    if not head or head.get("publication_state") != "published" or versions.version_id(head) != version_id:
        raise Problem(409, "The evidence publication changed")
    try:
        snapshot = versions.exact(service, head, version_id)
    except Problem:
        raise Problem(409, "The evidence snapshot is unavailable") from None
    if snapshot["content_checksum"] != versions.checksum(head):
        raise Problem(409, "The evidence publication checksum changed")
    return head, snapshot


def line_at(fields, line):
    lines = fields["content"].splitlines()
    if not 1 <= line <= len(lines):
        raise Problem(409, "The evidence line is unavailable")
    excerpt = lines[line - 1].strip()
    if not 0 < len(excerpt) <= 500:
        raise Problem(409, "The evidence line is unavailable")
    return excerpt


def from_pin(raw, fields, expected_scope, version_id):
    try:
        ref = Evidence.read(raw)
    except (KeyError, TypeError, AttributeError, ValueError):
        raise Problem(409, "The finding reference is invalid") from None
    if ref.scope != expected_scope or ref.version_id != version_id or ref.checksum != versions.checksum(fields):
        raise Problem(409, "The finding source changed")
    excerpt = line_at(fields, ref.line)
    if ref.line_checksum != excerpt_hash(excerpt):
        raise Problem(409, "The finding line changed")
    return {"policy_id": ref.policy_id, "version_id": ref.version_id, "checksum": ref.checksum,
            "line": ref.line, "excerpt": excerpt}


def verify_original(service, finding):
    head = conflicts.current_policy(service, finding["draft"]["policy_id"])
    author = head.get("draft_author") if head else None
    if not head or not head.get("draft_data") or not head.get("draft_version_id") or not author:
        raise Problem(409, "The originating draft is unavailable")
    if finding["kind"] not in FINDING_KINDS or conflicts.pair_id(finding["draft"], finding["published"]) != finding["id"]:
        raise Problem(409, "The finding reference is invalid")
    heads, snapshots = conflicts.verify(service, head, [finding], today())
    return author, guards(service, heads, snapshots)


def intake(service, actor, data):
    actor.require(("compliance.create", "policy.review"))
    source = data["source"]
    if source == "analysis":
        actor.require(("analysis.run", "policy.read"))
        row = analysis.active(service, actor, data["execution_id"])
        if not row or row["state"] not in ("COMPLETED", "PARTIAL") or not row.get("report"):
            raise Problem(404, "Finding is unavailable")
        raw = next((item for item in row["report"]["findings"] if item["id"] == data["finding_id"]), None)
        if not raw:
            raise Problem(404, "Finding is unavailable")
        draft_ref, published_ref = raw["draft"], raw["published"]
        origin = conflicts.current_policy(service, draft_ref["policy_id"])
        if not origin or not origin.get("draft_data") or not origin.get("draft_version_id"):
            raise Problem(409, "The originating draft is unavailable")
        _, frozen = publication(service, published_ref["policy_id"], published_ref["version_id"])
        finding = {"id": raw["id"], "kind": raw["kind"],
                   "draft": from_pin(draft_ref, origin["draft_data"], "draft", origin["draft_version_id"]),
                   "published": from_pin(published_ref, frozen["fields"], "published", frozen["version_id"])}
        provenance = {"source": source, "execution_id": row["execution_id"]}
        original = row
        if raw.get("signal_model") == conflicts.MODEL and raw.get("signal") in ("potential_conflict", "compatible", "uncertain"):
            provenance.update(model_id=conflicts.MODEL, signal=raw["signal"])
    else:
        head = conflicts.current_policy(service, data["policy_id"])
        if not head or not head.get("draft_version_id"):
            raise Problem(404, "Finding is unavailable")
        key = f"conflict#{head['policy_id']}#{head['draft_version_id']}"
        scan = service.table("USAGE_TABLE_NAME").get_item(Key={"pk": key}, ConsistentRead=True).get("Item", {})
        raw = next((item for item in scan.get("findings", []) if item["id"] == data["finding_id"]), None)
        if not raw or scan.get("expires_at", 0) <= time.time():
            raise Problem(404, "Finding is unavailable")
        finding = {key: raw[key] for key in ("id", "kind", "draft", "published")}
        provenance = {"source": source, "scan_revision": scan["revision"]}
        original = scan
        if raw.get("ai_signal") in ("potential_conflict", "compatible", "uncertain"):
            provenance.update(model_id=conflicts.MODEL, signal=raw["ai_signal"])
    if raw["status"] == "dismissed":
        raise Problem(409, "A dismissed source finding cannot open a case")
    provenance["finding_status"] = raw["status"]
    author, conditions = verify_original(service, finding)
    conditions.append({"ConditionCheck": {
        "TableName": service.table("USAGE_TABLE_NAME").name, "Key": {"pk": {"S": original["pk"]}},
        "ConditionExpression": "#rev=:rev AND expires_at>:now",
        "ExpressionAttributeNames": {"#rev": "revision"},
        "ExpressionAttributeValues": {":rev": {"S": original["revision"]}, ":now": {"N": str(int(time.time()))}},
    }})
    return finding, provenance, author, conditions


def remediation(service, case, policy_id, version_id, line):
    originals = {case["finding"][key]["policy_id"]: case["finding"][key] for key in ("draft", "published")}
    if policy_id not in originals:
        raise Problem(400, "Remediation must cite one of the two affected policies")
    head, frozen = publication(service, policy_id, version_id)
    original = originals[policy_id]
    if (not head.get("current_version_id") or frozen.get("legacy") or not frozen.get("approval")
            or not frozen.get("published_at") or frozen["published_at"] <= case["decision"]["at"]
            or frozen["content_checksum"] == original["checksum"]):
        raise Problem(409, "Cite a newer approved publication")
    excerpt = line_at(frozen["fields"], line)
    if excerpt_hash(excerpt) == excerpt_hash(original["excerpt"]):
        raise Problem(409, "Cite the changed remediation clause")
    reference = {"policy_id": policy_id, "version_id": version_id, "checksum": frozen["content_checksum"],
                 "line": line, "line_checksum": excerpt_hash(excerpt)}
    return reference, head, frozen
