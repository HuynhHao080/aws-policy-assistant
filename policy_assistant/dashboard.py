"""Bounded, aggregate-only operational reads for the enterprise dashboard."""
import os
from collections import Counter
from datetime import datetime, timedelta, timezone
from statistics import median
from typing import TypedDict

from boto3.dynamodb.conditions import Key

try:
    from .quality import summary as quality_summary
    from .service import Problem
except ImportError:
    from quality import summary as quality_summary
    from service import Problem


PAGE_SIZE = 50
MAX_PAGES = 2
ACTIVE = ("pending", "processing", "ocr_pending")
COMPLETE = ("processed", "failed")
SAFE_ERRORS = frozenset({
    "processing_retry_limit", "invalid_pdf", "encrypted_pdf", "pdf_page_limit", "pdf_integrity_mismatch",
    "pdf_size_limit", "pdf_text_limit", "active_pdf_content", "ocr_page_limit",
    "ocr_failed", "ocr_no_text", "invalid_upload_session",
})


class Day(TypedDict):
    day: str
    processed: int
    failed: int


def bounded_read(operation, **args):
    rows = []
    continuation = None
    for _ in range(MAX_PAGES):
        page = operation(Limit=PAGE_SIZE, **args)
        rows.extend(page.get("Items", []))
        continuation = page.get("LastEvaluatedKey")
        if not continuation:
            break
        args["ExclusiveStartKey"] = continuation
    return rows, bool(continuation)


def catalogue(table):
    rows, partial = bounded_read(
        table.scan, ProjectionExpression="publication_state, draft_data.#title",
        ExpressionAttributeNames={"#title": "title"},
    )
    return {
        "total": len(rows),
        "published": sum(row.get("publication_state") == "published" for row in rows),
        "draft": sum(row.get("publication_state") == "draft" or bool(row.get("draft_data")) for row in rows),
        "partial": partial,
    }


def instant(value):
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value)
    except ValueError:
        return None
    return stamp.astimezone(timezone.utc) if stamp.tzinfo else None


def document_summary(table, start, end):
    calendar: dict[str, Day] = {}
    for offset in range((end.date() - start.date()).days + 1):
        day = (start.date() + timedelta(days=offset)).isoformat()
        calendar[day] = {"day": day, "processed": 0, "failed": 0}
    counts = {}
    partial_statuses = []
    errors = Counter()
    durations = []
    latest = None
    for status in ACTIVE + COMPLETE:
        condition = Key("status").eq(status)
        if status in COMPLETE:
            condition &= Key("updated_at").between(start.date().isoformat(), end.isoformat())
        rows, partial = bounded_read(
            table.query, IndexName="StatusUpdatedAt", KeyConditionExpression=condition,
            ScanIndexForward=False, ProjectionExpression="updated_at, submitted_at, error_code, record_type",
        )
        if partial:
            partial_statuses.append(status)
        counts[status] = 0
        for row in rows:
            if row.get("record_type"):
                continue
            updated = instant(row.get("updated_at"))
            if status in COMPLETE:
                if not updated or not start <= updated <= end:
                    continue
                calendar[updated.date().isoformat()][status] += 1
                latest = updated if latest is None else max(updated, latest)
                if status == "failed":
                    code = row.get("error_code")
                    errors[code if isinstance(code, str) and code in SAFE_ERRORS else "other"] += 1
                else:
                    submitted = instant(row.get("submitted_at"))
                    if submitted and submitted <= updated:
                        durations.append((updated - submitted).total_seconds())
            counts[status] += 1
    return {
        "statuses": counts, "partial_statuses": partial_statuses,
        "active_total": sum(counts[status] for status in ACTIVE),
        "completed_total": sum(counts[status] for status in COMPLETE),
        "duration": {
            "sample_count": len(durations),
            "mean_seconds": round(sum(durations) / len(durations), 1) if durations else None,
            "median_seconds": round(median(durations), 1) if durations else None,
        },
        "timeline": list(calendar.values()), "failure_categories": dict(errors),
        "last_completion_at": latest.isoformat() if latest else None,
    }


def audit_summary(table, start, end):
    rows, partial = bounded_read(
        table.query,
        KeyConditionExpression=Key("scope").eq("admin")
        & Key("event_id").between(start.date().isoformat(), end.isoformat() + "#~"),
        ProjectionExpression="#action", ExpressionAttributeNames={"#action": "action"},
        ScanIndexForward=False,
    )
    counts = dict.fromkeys(("policy", "shop", "ticket", "other"), 0)
    for row in rows:
        action = row.get("action")
        family = action.split(".", 1)[0] if isinstance(action, str) else None
        counts[family if family in counts else "other"] += 1
    return {"counts": counts, "partial": partial}


def summary(service, params, include_audit=False):
    days = params.get("days", "7")
    if days not in ("7", "14", "30") or set(params) - {"days"}:
        raise Problem(400, "Use days=7, 14 or 30")
    observed = datetime.now(timezone.utc)
    start = (observed - timedelta(days=int(days) - 1)).replace(hour=0, minute=0, second=0, microsecond=0)
    quality = quality_summary(service, {})
    usage = service.table("USAGE_TABLE_NAME")
    reservations = []
    for month in reversed(quality["available_months"]):
        row = usage.get_item(Key={"pk": "global#question#" + month}, ConsistentRead=True).get("Item", {})
        reservations.append({"month": month, "count": int(row["count"]) if "count" in row else None})
    return {
        "observed_at": observed.isoformat(),
        "window": {"start_at": start.isoformat(), "end_at": observed.isoformat()},
        "catalogue": catalogue(service.policies),
        "documents": document_summary(service.docs, start, observed),
        "ai": {
            "month": quality["month"], "tracking_started_at": quality["started_at"],
            "saved_answers": quality["counts"]["answers"] if quality["started_at"] else None,
            "average_response_ms": quality["average_response_ms"],
            "daily_limit_per_user": int(os.environ.get("QUESTIONS_PER_USER_DAY", "20")),
            "model_id": os.environ.get("BEDROCK_MODEL_ID") or None,
            "quota_reservations": reservations,
            "provider_calls": None, "error_rate": None, "input_tokens": None,
            "output_tokens": None, "estimated_cost": None, "measured_cost": None, "daily_trend": None,
        },
        "health": {"api": "responding", "queue_depth": None, "bedrock": None},
        "audit_activity": audit_summary(service.table("AUDIT_TABLE_NAME"), start, observed) if include_audit else None,
        "retryable_failed_jobs": None,
    }
