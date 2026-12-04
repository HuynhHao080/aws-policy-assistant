"""Immutable publication snapshots and bounded version lookups."""
import hashlib
import json
import re
from datetime import datetime, date, timedelta, timezone
from uuid import uuid4

from boto3.dynamodb.conditions import Key
from boto3.dynamodb.types import TypeSerializer

try:
    from .policy_validity import DATE_FIELDS, state, today
    from .service import Problem
except ImportError:
    from policy_validity import DATE_FIELDS, state, today
    from service import Problem

FIELDS = ("title", "category", "content", "keywords", *DATE_FIELDS)
VERSION = re.compile(r"v[0-9]{12}-[0-9a-f]{32}")
VIETNAM = timezone(timedelta(hours=7))
encode = TypeSerializer().serialize


def snapshot(item):
    return {key: item[key] for key in FIELDS if key in item}


def checksum(item):
    raw = json.dumps(snapshot(item), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def new_id(number):
    return f"v{number:012d}-{uuid4().hex}"


def version_id(item):
    if item.get("current_version_id"):
        return item["current_version_id"]
    suffix = hashlib.sha256((item["policy_id"] + "\0" + checksum(item)).encode()).hexdigest()[:32]
    return f"v000000000000-{suffix}"


def legacy_snapshot(item):
    if (not item or item.get("current_version_id") or not item.get("content")
            or item.get("publication_state") not in ("published", "archived")):
        return None
    return {
        "policy_id": item["policy_id"], "version_id": version_id(item), "version_number": 0,
        "content_checksum": checksum(item), "fields": snapshot(item),
        "published_at": item.get("published_at"),
        "author": None, "published_by": item.get("published_by"), "approval": None,
        "supersedes_version_id": None, "legacy": True,
    }


def versions_table(service):
    return service.table("POLICY_VERSIONS_TABLE_NAME")


def read_snapshot(service, policy_id, version):
    return versions_table(service).get_item(
        Key={"policy_id": policy_id, "version_id": version}, ConsistentRead=True,
    ).get("Item")


def put_snapshot(service, item):
    return {"Put": {
        "TableName": versions_table(service).name,
        "Item": {key: encode(value) for key, value in item.items()},
        "ConditionExpression": "attribute_not_exists(policy_id)",
    }}


def preserve_legacy(service, head):
    old = legacy_snapshot(head)
    if not old:
        return []
    existing = read_snapshot(service, old["policy_id"], old["version_id"])
    if not existing:
        return [put_snapshot(service, old)]
    if existing.get("content_checksum") != old["content_checksum"] or checksum(existing["fields"]) != old["content_checksum"]:
        raise Problem(409, "Legacy snapshot integrity check failed")
    return []


def validated_version(value):
    if not isinstance(value, str) or not VERSION.fullmatch(value):
        raise Problem(400, "Invalid policy version ID")
    return value


def verified(item):
    if not item or not isinstance(item.get("fields"), dict) or item.get("content_checksum") != checksum(item["fields"]):
        raise Problem(404, "Policy version is unavailable")
    return item


def exact(service, head, selected):
    validated_version(selected)
    item = read_snapshot(service, head["policy_id"], selected)
    if not item:
        old = legacy_snapshot(head)
        if old and old["version_id"] == selected:
            item = old
    return verified(item)


def lifecycle(head, version):
    if version_id(head) != version:
        return "superseded"
    return "published" if head.get("publication_state") == "published" else "archived"


def view(head, item, internal=False):
    result = {**item["fields"], **{key: item[key] for key in (
        "policy_id", "version_id", "version_number", "content_checksum", "published_at", "supersedes_version_id",
    )}, "publication_state": lifecycle(head, item["version_id"])}
    if internal:
        result.update(author=item.get("author"), published_by=item.get("published_by"), approval=item.get("approval"),
                      legacy=bool(item.get("legacy")))
    return result


def version_page(service, head, limit, cursor=None):
    args = {"KeyConditionExpression": Key("policy_id").eq(head["policy_id"]), "Limit": limit,
            "ConsistentRead": True, "ScanIndexForward": False}
    if cursor:
        args["ExclusiveStartKey"] = {"policy_id": head["policy_id"], "version_id": validated_version(cursor)}
    page = versions_table(service).query(**args)
    rows = page.get("Items", [])
    next_token = page.get("LastEvaluatedKey", {}).get("version_id")
    old = legacy_snapshot(head)
    if (old and not next_token and (not cursor or cursor > old["version_id"])
            and not any(row["version_id"] == old["version_id"] for row in rows)):
        if len(rows) < limit:
            rows.append(old)
        else:
            next_token = rows[-1]["version_id"]
    return rows, next_token


def history(service, head, params):
    try:
        limit = int(params.get("limit", "20"))
        if not 1 <= limit <= 50:
            raise ValueError()
    except (TypeError, ValueError):
        raise Problem(400, "limit must be between 1 and 50") from None
    rows, token = version_page(service, head, limit, params.get("next_token"))
    entries = []
    for row in rows:
        metadata = view(head, verified(row), internal=True)
        metadata.pop("content", None)
        metadata.pop("keywords", None)
        entries.append(metadata)
    return {"versions": entries, "next_token": token}


def day_value(raw):
    try:
        if not isinstance(raw, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", raw):
            raise ValueError()
        return date.fromisoformat(raw)
    except ValueError:
        raise Problem(400, "effective_on must be a real YYYY-MM-DD date") from None


def local_day(value):
    try:
        instant = datetime.fromisoformat(value) if isinstance(value, str) else None
        return instant.astimezone(VIETNAM).date() if instant and instant.tzinfo else None
    except (ValueError, OverflowError):
        return None


def effective(service, head, raw_day):
    day = day_value(raw_day)
    if day.isoformat() > today():
        raise Problem(400, "effective_on cannot be in the future")
    cursor = None
    expected = head.get("current_version_id")
    for _ in range(4):
        rows, cursor = version_page(service, head, 25, cursor)
        for item in rows:
            if expected is not None and item["version_id"] != expected:
                raise Problem(409, "Historical policy snapshots are incomplete")
            expected = item.get("supersedes_version_id")
            start = local_day(item.get("published_at"))
            archived = local_day(item.get("preceding_archive_at"))
            if start and day < start:
                if archived and archived <= day:
                    raise Problem(404, "The policy was withdrawn on that date")
                if item.get("preceding_archive_unknown"):
                    raise Problem(409, "Historical publication availability is unknown for that date")
            if start and start <= day and state(item["fields"], day.isoformat()) == "active":
                return verified(item)
        if not cursor:
            if expected is not None:
                raise Problem(409, "Historical policy snapshots are incomplete")
            raise Problem(404, "No known published policy version is effective on that date")
    raise Problem(409, "Historical lookup reached its read limit; select a version ID")


def public_version(service, head, params):
    if set(params) not in ({"version_id"}, {"effective_on"}):
        raise Problem(400, "Choose either version_id or effective_on")
    if not head or head.get("publication_state") != "published":
        raise Problem(404, "Policy version is unavailable")
    selected = exact(service, head, params["version_id"]) if "version_id" in params else effective(service, head, params["effective_on"])
    if state(selected["fields"]) in ("invalid", "upcoming"):
        raise Problem(404, "Policy version is unavailable")
    return view(head, selected)
