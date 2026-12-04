"""UTC deadlines and read-only retention policy for compliance operations."""
import json
import os
from collections import Counter
from datetime import datetime, timedelta, timezone

try:
    from .service import Problem
except ImportError:
    from service import Problem

CLOSED = {"DISMISSED", "RESOLVED"}
DEFAULT_DEADLINES = {"assignment_days": 1, "review_days": 3, "task_days": 7, "warning_hours": 24}
DEFAULT_RETENTION = {"cases": 365, "decisions": 365, "audit_events": 730,
                     "evidence": 730, "remediation": 365, "reports": 365}


def configure(raw):
    if not isinstance(raw, dict) or set(raw) - {"deadlines", "retention_days"}:
        raise ValueError("Invalid policy shape")
    sections = {}
    for section, defaults, maximum in (("deadlines", DEFAULT_DEADLINES, 365), ("retention_days", DEFAULT_RETENTION, 36500)):
        values = raw.get(section, {})
        if (not isinstance(values, dict) or set(values) - set(defaults)
                or any(type(value) is not int or not 1 <= value <= maximum for value in values.values())):
            raise ValueError("Invalid policy values")
        sections[section] = {**defaults, **values}
    days = sections["deadlines"]
    if days["assignment_days"] > days["review_days"] or days["warning_hours"] > min(days["review_days"], days["task_days"]) * 24:
        raise ValueError("Inconsistent deadline policy")
    return sections


def configuration():
    try:
        return configure(json.loads(os.environ.get("COMPLIANCE_OPERATIONS_POLICY", "{}")))
    except (ValueError, TypeError):
        raise Problem(503, "Compliance operations policy is invalid") from None


def clock():
    return datetime.now(timezone.utc)


def timestamp(value):
    try:
        instant = datetime.fromisoformat(value)
        return instant.astimezone(timezone.utc) if instant.tzinfo else None
    except (TypeError, ValueError, OverflowError):
        return None


def encoded_time(value):
    return value.isoformat() if value else None


def due(start, days):
    try:
        return start + timedelta(days=days) if start else None
    except OverflowError:
        return None


def deadlines(case, policy, at):
    settings = policy["deadlines"]
    active = case["state"] not in CLOSED
    created = timestamp(case.get("created_at"))
    review_pending = case["state"] in ("OPEN", "IN_REVIEW")
    review = due(created, settings["review_days"]) if review_pending else None
    unassigned = active and not case.get("reviewer")
    assignment = due(timestamp(case.get("unassigned_since")) or created, settings["assignment_days"]) if unassigned else None
    missing = int(active and created is None)
    tasks = []
    for task in case.get("tasks", []):
        if active and task["state"] != "VERIFIED":
            deadline = due(timestamp(task.get("created_at")), settings["task_days"])
            missing += deadline is None
            tasks.append({"task_id": task["task_id"], "due_at": encoded_time(deadline),
                          "overdue": bool(deadline and deadline <= at)})
    overdue_review = bool(review and review <= at)
    overdue_assignment = bool(assignment and assignment <= at)
    return {"age_days": max(0, (at - created).days) if active and created else None,
            "review_due_at": encoded_time(review), "assignment_due_at": encoded_time(assignment),
            "review_overdue": overdue_review, "assignment_overdue": overdue_assignment,
            "tasks": tasks, "missing_deadlines": missing,
            "overdue": overdue_review or overdue_assignment or any(task["overdue"] for task in tasks)}


def terminal_at(case):
    if case["state"] == "RESOLVED":
        return timestamp((case.get("resolution") or {}).get("at"))
    if case["state"] == "DISMISSED":
        return timestamp((case.get("decision") or {}).get("at"))
    return None


def retention(case, policy, at):
    terminal = terminal_at(case)
    milestones = {name: encoded_time(due(terminal, days)) for name, days in policy["retention_days"].items()}
    release = max(milestones.values()) if all(milestones.values()) else None
    hold = case.get("legal_hold")
    archive = case.get("archive")
    if hold:
        status = "held"
    elif archive:
        status = "archived"
    elif case["state"] not in CLOSED:
        status = "active"
    elif not release:
        status = "unknown"
    else:
        status = "eligible" if timestamp(release) <= at else "retained"
    return {"status": status, "eligible_at": release, "class_eligible_at": milestones,
            "terminal_at": encoded_time(terminal), "legal_hold": hold, "archive": archive}


def severity(case):
    kind = case["finding"]["kind"]
    if case["state"] == "DISMISSED":
        return "none"
    confirmed = (case.get("decision") or {}).get("outcome") == "confirm"
    if confirmed and kind in ("numeric", "obligation"):
        return "high"
    if kind == "related_text" and not confirmed:
        return "low"
    return "medium"


def alert_candidates(timing, policy, at, reviewer_status):
    warning = at + timedelta(hours=policy["deadlines"]["warning_hours"])
    candidates = {}
    review = timestamp(timing["review_due_at"])
    if timing["assignment_overdue"]:
        candidates["unassigned"] = {}
    if timing["review_overdue"]:
        candidates["review_overdue"] = {}
    elif review and review <= warning:
        candidates["review_approaching"] = {}
    for task in timing["tasks"]:
        task_due = timestamp(task["due_at"])
        if task_due and task_due <= warning:
            rule = "task_overdue" if task["overdue"] else "task_approaching"
            candidates[rule + "#" + task["task_id"]] = {"task_id": task["task_id"]}
    if reviewer_status in ("inactive", "role_missing"):
        candidates["reviewer_ineligible"] = {}
    return candidates


def metrics(cases, policy, at):
    counts = dict.fromkeys(("open", "awaiting_assignment", "awaiting_review", "overdue_cases",
                           "overdue_tasks", "missing_deadlines", "missing_resolution_times"), 0)
    owners, severities, aging, retention_counts = Counter(), Counter(), Counter(), Counter()
    durations, alerts = [], []
    for case in cases:
        retention_counts[retention(case, policy, at)["status"]] += 1
        if case["state"] == "RESOLVED":
            closed, created = terminal_at(case), timestamp(case["created_at"])
            if closed and created and closed >= created:
                durations.append((closed - created).total_seconds() / 3600)
            else:
                counts["missing_resolution_times"] += 1
        if case["state"] in CLOSED:
            continue
        timing = deadlines(case, policy, at)
        counts["open"] += 1
        counts["awaiting_assignment"] += not case.get("reviewer")
        counts["awaiting_review"] += case["state"] in ("OPEN", "IN_REVIEW")
        counts["overdue_cases"] += timing["overdue"]
        counts["overdue_tasks"] += sum(task["overdue"] for task in timing["tasks"])
        counts["missing_deadlines"] += timing["missing_deadlines"]
        owners[case.get("reviewer") or "unassigned"] += 1
        severities[severity(case)] += 1
        age = timing["age_days"]
        bucket = "unknown" if age is None else next((label for cutoff, label in ((2, "0–1"), (7, "2–6"), (30, "7–29")) if age < cutoff), "30+")
        aging[bucket] += 1
        for alert in case.get("escalations", {}).values():
            if alert["state"] == "OPEN":
                alerts.append({"case_id": case["case_id"], "policy_id": case["finding"]["draft"]["policy_id"], **alert})
    alerts.sort(key=lambda alert: (alert["detected_at"], alert["case_id"], alert["id"]), reverse=True)
    return counts | {"by_owner": dict(owners), "by_severity": dict(severities), "aging_days": dict(aging),
                     "retention": dict(retention_counts), "resolution_samples": len(durations),
                     "average_resolution_hours": round(sum(durations) / len(durations), 2) if durations else None,
                     "open_escalations": len(alerts), "escalations": alerts[:25]}
