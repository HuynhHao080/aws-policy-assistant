"""Administrator policy drafts, publication and optimistic concurrency.

Drafts share the existing table but never replace a live published snapshot.
Service.admin calls this module after checking the route and action permissions.
"""
import base64
import json
import re
from uuid import uuid4

try:
    from . import policy_versions as versions
    from .policy_conflicts import review as conflict_review
    from .service import Problem, now, text, encode
    from .policy_validity import bounds, state as validity_state, DATE_FIELDS
except ImportError:
    import policy_versions as versions
    from policy_conflicts import review as conflict_review
    from service import Problem, now, text, encode
    from policy_validity import bounds, state as validity_state, DATE_FIELDS

def revision(item):
    return item.get("revision") or item.get("updated_at") or "legacy"


snapshot = versions.snapshot


def detail(item):
    return {"policy_id": item["policy_id"], "revision": revision(item),
            "publication_state": item.get("publication_state", "unpublished"),
            "validity_state": validity_state(item) if item.get("publication_state") == "published" else "unpublished",
            "current": snapshot(item) if item.get("content") else None,
            "previous_publication": item.get("previous_publication"),
            "draft": snapshot(item["draft_data"]) if item.get("draft_data") else None,
            "draft_state": item.get("draft_state", "draft") if item.get("draft_data") else None,
            "draft_version_id": item.get("draft_version_id"),
            "current_version_id": versions.version_id(item) if item.get("content") or item.get("current_version_id") else None,
            "version_number": item.get("version_number"),
            "updated_at": item.get("edited_at", item.get("updated_at")), "published_at": item.get("published_at")}


def content(data, previous=None):
    if not isinstance(data, dict):
        raise Problem(400, "draft must be an object")
    item = {"title": text(data.get("title"), "title", 180),
            "category": text(data.get("category"), "category", 80),
            "content": text(data.get("content"), "content", 20000)}
    keywords = data.get("keywords", [])
    if not isinstance(keywords, list) or len(keywords) > 30 or any(not isinstance(k, str) or len(k) > 80 for k in keywords):
        raise Problem(400, "keywords must be a list of at most 30 short strings")
    item["keywords"] = keywords
    try:
        item.update(bounds(data, previous))
    except ValueError as exc:
        raise Problem(400, str(exc)) from None
    return item


def expected_condition(item, expected):
    if item is None:
        if expected is not None:
            raise Problem(409, "Policy no longer exists. Reload before saving.")
        return {"ConditionExpression": "attribute_not_exists(policy_id)"}
    if not isinstance(expected, str) or expected != revision(item):
        raise Problem(409, "Policy changed or was not opened for editing. Reload it before saving.")
    if item.get("revision"):
        return {"ConditionExpression": "#rev = :previous", "ExpressionAttributeNames": {"#rev": "revision"}, "ExpressionAttributeValues": {":previous": {"S": item["revision"]}}}
    if item.get("updated_at"):
        return {"ConditionExpression": "attribute_not_exists(#rev) AND updated_at = :previous", "ExpressionAttributeNames": {"#rev": "revision"}, "ExpressionAttributeValues": {":previous": {"S": item["updated_at"]}}}
    return {"ConditionExpression": "attribute_exists(policy_id) AND attribute_not_exists(#rev) AND attribute_not_exists(updated_at)", "ExpressionAttributeNames": {"#rev": "revision"}}


def indexed(fields):
    result = dict(fields)
    for key in ("title", "category", "content"):
        result[key + "_lower"] = result[key].lower()
    result["keywords_lower"] = [k.lower() for k in result["keywords"]]
    return result


def listing(service, params):
    validity = params.get("validity", "all")
    if not isinstance(validity, str) or validity not in {"all", "active", "upcoming", "expired", "invalid"}:
        raise Problem(400, "validity must be all, active, upcoming, expired or invalid")
    try:
        limit = int(params.get("limit", "20"))
        if not 1 <= limit <= 50:
            raise ValueError()
    except (ValueError, TypeError):
        raise Problem(400, "limit must be an integer from 1 to 50") from None
    keyword = params.get("keyword", "")
    if not isinstance(keyword, str) or len(keyword) > 200:
        raise Problem(400, "keyword must be at most 200 characters")
    args = {"Limit": limit, "ConsistentRead": True,
            "ProjectionExpression": "policy_id, #title, category, publication_state, updated_at, edited_at, #rev, effective_from, effective_until, draft_data.#title, draft_data.category",
            "ExpressionAttributeNames": {"#title": "title", "#rev": "revision"}}
    token = params.get("next_token")
    if token:
        try:
            if not isinstance(token, str) or len(token) > 2048:
                raise ValueError()
            key = json.loads(base64.b64decode(token, altchars=b"-_", validate=True))
            if not isinstance(key, dict) or set(key) != {"policy_id"} or not isinstance(key["policy_id"], str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", key["policy_id"]):
                raise ValueError()
            args["ExclusiveStartKey"] = key
        except (ValueError, TypeError, UnicodeError):
            raise Problem(400, "Invalid administrator policy cursor") from None
    result = service.policies.scan(**args)
    rows = []
    for item in result.get("Items", []):
        status = validity_state(item) if item.get("publication_state") == "published" else "unpublished"
        if validity != "all" and status != validity:
            continue
        draft = item.get("draft_data", {})
        title = draft.get("title") or item.get("title") or item["policy_id"]
        category = draft.get("category") or item.get("category", "")
        if keyword.casefold() not in (item["policy_id"] + " " + title + " " + item.get("title", "") + " " + category).casefold():
            continue
        rows.append({"policy_id": item["policy_id"], "title": title, "category": category,
                     "publication_state": item.get("publication_state", "unpublished"),
                     "validity_state": status,
                     **{k: item[k] for k in DATE_FIELDS if k in item},
                     "has_draft": bool(draft), "updated_at": item.get("edited_at", item.get("updated_at"))})
    return {"policies": rows, "next_token": encode(result["LastEvaluatedKey"]) if result.get("LastEvaluatedKey") else None}


def handle(service, method, path, owner, data, params, request_id):
    if path == "/admin/policies" and method == "GET":
        return listing(service, params)
    match = re.fullmatch(r"/admin/policies/([A-Za-z0-9_-]{1,80})", path)
    if not match:
        raise Problem(404, "Invalid administrator policy endpoint")
    policy_id = match[1]
    current = service.policies.get_item(Key={"policy_id": policy_id}, ConsistentRead=True).get("Item")
    if method == "GET":
        if not current:
            raise Problem(404, "Policy not found")
        if params.get("review") == "deadlines":
            return {"revision": revision(current), **conflict_review(service, current)}
        if "version_id" in params:
            return versions.view(current, versions.exact(service, current, params["version_id"]), internal=True)
        if params.get("history") == "true":
            return versions.history(service, current, params)
        return detail(current)
    if method not in ("PATCH", "PUT", "DELETE"):
        raise Problem(405, "Method not allowed")
    if method == "PUT":
        raise Problem(409, "Direct publication is disabled; save a draft, request approval and publish")
    if current and current.get("publication_state") == "deleted":
        raise Problem(409, "Retired policy IDs cannot be edited or reused")
    expected = data.get("expected_revision")
    if method == "DELETE" and expected is None and current:
        expected = revision(current)
    condition = expected_condition(current, expected)
    if method == "DELETE":
        if current is None:
            raise Problem(404, "Policy not found")
        writes = versions.preserve_legacy(service, current)
        tombstone = None
        if current.get("content") and (current.get("current_version_id") or versions.legacy_snapshot(current)):
            tombstone = {"policy_id": policy_id, "publication_state": "deleted",
                         "current_version_id": versions.version_id(current), "version_number": current.get("version_number", 0),
                         "revision": uuid4().hex, "updated_at": now()}
        service.policy_change(owner, "policy.delete", policy_id, request_id, item=tombstone, condition=condition, version_writes=writes)
        return {"deleted": True}
    action = data["action"]
    if not current and action != "save_draft":
        raise Problem(404, "Policy not found")
    item = dict(current or {"policy_id": policy_id, "publication_state": "draft"})
    writes = []
    stamp = now()
    if action == "save_draft":
        item["draft_data"] = content(data.get("draft"), item.get("draft_data") or item)
    elif action == "restore_previous":
        previous = item.get("previous_publication")
        if not previous:
            raise Problem(409, "No previous publication to restore")
        if item.get("draft_data"):
            raise Problem(409, "Discard or publish the existing draft before restoring")
        item["draft_data"] = content(previous["snapshot"])
    elif action == "submit_review":
        if not item.get("draft_data") or item.get("draft_state", "draft") != "draft":
            raise Problem(409, "Save a draft before submitting for review")
        if not item.get("draft_version_id"):
            item["draft_version_id"] = versions.new_id(int(item.get("version_number", 0)) + 1)
        item.setdefault("draft_author", owner)
        item["draft_state"] = "in_review"
    elif action in ("approve", "reject_review"):
        if item.get("draft_state") != "in_review" or not item.get("draft_data"):
            raise Problem(409, "A draft must be in review")
        if owner == item.get("draft_author"):
            raise Problem(403, "The draft author cannot review their own draft")
        if action == "approve":
            item["draft_approval"] = {"actor": owner, "at": stamp, "version_id": item["draft_version_id"],
                                      "content_checksum": versions.checksum(item["draft_data"])}
            item["draft_state"] = "approved"
        else:
            item["draft_state"] = "draft"
    elif action == "publish":
        approval = item.get("draft_approval", {})
        if not item.get("draft_data") or item.get("draft_state") != "approved":
            raise Problem(409, "The exact draft must be approved before publication")
        fields = content(item["draft_data"])
        if (approval.get("version_id") != item.get("draft_version_id") or not approval.get("actor")
                or approval["actor"] == item.get("draft_author") or approval.get("content_checksum") != versions.checksum(fields)):
            raise Problem(409, "The exact draft must be approved before publication")
        previous_version = versions.version_id(item) if item.get("content") and (
            item.get("current_version_id") or versions.legacy_snapshot(item)) else None
        number = int(item.get("version_number", 0)) + 1
        frozen = {"policy_id": policy_id, "version_id": item["draft_version_id"], "version_number": number,
                  "fields": fields, "content_checksum": approval["content_checksum"], "published_at": stamp,
                  "author": item["draft_author"], "published_by": owner, "approval": approval,
                  "supersedes_version_id": previous_version}
        if previous_version and item.get("publication_state") == "archived":
            if item.get("archived_at"):
                frozen["preceding_archive_at"] = item["archived_at"]
            else:
                frozen["preceding_archive_unknown"] = True
        writes = [*versions.preserve_legacy(service, current), versions.put_snapshot(service, frozen)]
        if item.get("content") and snapshot(item) != fields:
            item["previous_publication"] = {
                "snapshot": snapshot(item),
                "published_at": item.get("published_at") or item.get("updated_at"),
            }
        for field in DATE_FIELDS:
            item.pop(field, None)
        for field in ("search_chunks", "embedding_model"):
            item.pop(field, None)
        item.update(indexed(fields))
        item.pop("draft_data", None)
        item.pop("archived_at", None)
        item.update(publication_state="published", published_at=stamp, published_by=owner,
                    current_version_id=frozen["version_id"], version_number=number)
    elif action == "archive":
        if item.get("publication_state") != "published":
            raise Problem(409, "Only a published policy can be archived")
        writes = versions.preserve_legacy(service, current)
        item["publication_state"] = "archived"
        item["archived_at"] = stamp
    elif action == "discard_draft":
        if not item.get("draft_data"):
            raise Problem(409, "No draft to discard")
        item.pop("draft_data")
        if not item.get("content"):
            item["publication_state"] = "archived"
    if action in ("save_draft", "restore_previous"):
        item.update(draft_state="draft", draft_author=owner,
                    draft_version_id=versions.new_id(int(item.get("version_number", 0)) + 1))
        item.pop("draft_approval", None)
    if action in ("publish", "discard_draft"):
        for key in ("draft_state", "draft_author", "draft_version_id", "draft_approval"):
            item.pop(key, None)
    item.update(edited_at=stamp, updated_by=owner, revision=uuid4().hex)
    if current is None or action in {"publish", "archive"}:
        item["updated_at"] = stamp
    audit_action = "policy." + ("draft" if action == "save_draft" else action)
    service.policy_change(owner, audit_action, policy_id, request_id, item, condition=condition, version_writes=writes)
    return {"saved": True, **detail(item)}
