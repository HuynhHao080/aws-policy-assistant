"""Policy analysis tools. All source access is scoped to the authenticated request."""
import hashlib
import re
import time
from dataclasses import asdict, dataclass
from typing import TypedDict

try:
    from . import policy_conflict_engine as conflict, policy_versions as versions
    from .assistant import rank_evidence
    from .policy_conflict_rules import disagreement, facts
    from .policy_validity import state as validity
    from .service import Problem, now
except ImportError:
    import policy_conflict_engine as conflict
    import policy_versions as versions
    from assistant import rank_evidence
    from policy_conflict_rules import disagreement, facts
    from policy_validity import state as validity
    from service import Problem, now

PERMISSIONS = ("analysis.run", "policy.read", "policy.review")
POLICY_ID = re.compile(r"[A-Za-z0-9_-]{1,80}")
CHECKSUM = re.compile(r"[a-f0-9]{64}")
RETRIEVAL_LIMIT = 5
FINDING_KINDS = {"date", "numeric", "obligation", "relationship", "related_text"}
SIGNALS = {"potential_conflict", "compatible", "uncertain"}
PROCESSES = {
    "refunds": ("hoàn tiền", "refund"),
    "warranty": ("bảo hành", "warranty"),
    "fulfillment": ("giao hàng", "delivery", "shipping"),
    "support": ("hỗ trợ", "support"),
    "payments": ("thanh toán", "payment"),
}


@dataclass(frozen=True)
class Plan:
    policy_id: str
    draft_version_id: str
    draft_checksum: str
    effective_on: str
    model_requested: bool


def excerpt_hash(excerpt):
    return hashlib.sha256(excerpt.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Evidence:
    policy_id: str
    version_id: str
    checksum: str
    line: int
    line_checksum: str
    scope: str

    @classmethod
    def from_line(cls, row, scope):
        return cls(row["policy_id"], row["version_id"], row["checksum"], row["line"],
                   excerpt_hash(row["excerpt"]), scope)

    @classmethod
    def read(cls, value):
        ref = cls(**value)
        if (not POLICY_ID.fullmatch(ref.policy_id) or not versions.VERSION.fullmatch(ref.version_id)
                or not CHECKSUM.fullmatch(ref.checksum) or not CHECKSUM.fullmatch(ref.line_checksum)
                or ref.scope not in ("draft", "published")
                or ref.line != int(ref.line) or not 1 <= ref.line <= conflict.MAX_DRAFT_LINES):
            raise ValueError("Invalid evidence reference")
        return cls(ref.policy_id, ref.version_id, ref.checksum, int(ref.line), ref.line_checksum, ref.scope)


class Risk(TypedDict):
    severity: str
    processes: list[str]
    uncertainty: str


class Retrieval(TypedDict):
    sources: list[dict]
    warnings: list[str]


class Detection(TypedDict):
    findings: list[dict]
    checked_policies: int
    warnings: list[str]
    model: dict | None


class Review(TypedDict):
    sources: list[dict]
    findings: list[dict]
    warnings: list[str]
    verified_at: str


def draft(service, actor, policy_id, version=None, checksum=None):
    actor.require(PERMISSIONS)
    head = conflict.current_policy(service, policy_id)
    if not head or not head.get("draft_data") or not head.get("draft_version_id"):
        raise Problem(409, "A saved versioned draft is required")
    if (version is not None and version != head["draft_version_id"]
            or checksum is not None and checksum != versions.checksum(head["draft_data"])):
        raise Problem(409, "The analyzed draft changed")
    return head


def retrieval_agent(service, actor, plan: Plan) -> Retrieval:
    """Return up to five pinned lines from bounded published policy retrieval."""
    origin = draft(service, actor, plan.policy_id, plan.draft_version_id, plan.draft_checksum)
    actor.require(PERMISSIONS)
    catalogue, truncated = conflict.catalogue(service)
    candidates = []
    for policy in catalogue:
        if not isinstance(policy.get("content"), str) or validity(policy, plan.effective_on) != "active":
            continue
        rows, cut = conflict.lines(policy, versions.version_id(policy), conflict.MAX_PUBLISHED_LINES)
        truncated |= cut
        candidates.extend({**row, "policy_version_id": row["version_id"], "source_location": f"line:{row['line']}"}
                          for row in rows)
    fields = origin["draft_data"]
    ranked = rank_evidence(candidates, fields["title"] + " " + fields["category"], "")
    return {"sources": [asdict(Evidence.from_line(row, "published")) for row in ranked[:RETRIEVAL_LIMIT]],
            "warnings": ["retrieval_limited"] if truncated else []}


def conflict_agent(service, actor, plan: Plan, allow_model, check_budget) -> Detection:
    head = draft(service, actor, plan.policy_id, plan.draft_version_id, plan.draft_checksum)
    actor.require(PERMISSIONS)
    findings, count, truncated = conflict.detect(service, head, plan.effective_on)
    warnings = ["conflict_scan_limited"] if truncated else []
    model = None
    has_pairs = any(row["kind"] == "related_text" for row in findings)
    if plan.model_requested and allow_model and has_pairs:
        try:
            actor.require(PERMISSIONS)
            conflict.verify(service, head, findings, plan.effective_on)
            check_budget(reserve=23)
            actor.require(PERMISSIONS)
            model = conflict.classify(service, actor.subject, findings) | {"outcome": "succeeded"}
        except Problem as exc:
            warnings.append({409: "model_evidence_changed", 429: "model_quota",
                             502: "model_invalid_output", 503: "model_unavailable"}.get(exc.status, "model_failed"))
    elif plan.model_requested and not allow_model:
        warnings.append("model_attempt_unavailable")
    elif plan.model_requested:
        model = {"outcome": "no_candidates"}
    output = []
    for row in findings:
        kind = row["kind"]
        if kind not in FINDING_KINDS or row["status"] != "pending" or row["id"] != conflict.pair_id(row["draft"], row["published"]):
            raise Problem(502, "Invalid conflict candidate")
        candidate = {"id": row["id"], "kind": kind, "draft": asdict(Evidence.from_line(row["draft"], "draft")),
                     "published": asdict(Evidence.from_line(row["published"], "published")),
                     "overlap_from": row["overlap_from"], "overlap_until": row["overlap_until"]}
        if row.get("ai_signal") in SIGNALS and model:
            candidate.update(signal=row["ai_signal"], signal_model=model["model_id"])
        output.append(candidate)
    return {"findings": output, "checked_policies": count, "warnings": warnings, "model": model}


def risk_agent(kind, status, excerpts) -> Risk:
    """Assess operational priority using evidence phrases and recorded human status."""
    normalized = " ".join(excerpts).casefold()
    processes = [process for process, phrases in PROCESSES.items()
                 if any(re.search(r"(?<!\w)" + phrase + r"(?!\w)", normalized) for phrase in phrases)]
    if status == "dismissed":
        return {"severity": "none", "processes": [], "uncertainty": "dismissed_by_reviewer"}
    severity = "high" if status == "confirmed" and kind in ("numeric", "obligation") else "medium"
    if kind == "related_text" and status != "confirmed":
        severity = "low"
    return {"severity": severity, "processes": processes,
            "uncertainty": "review_required" if status == "pending" else "impact_unmeasured"}


def stored_reviews(service, actor, plan):
    actor.require(PERMISSIONS)
    item = service.table("USAGE_TABLE_NAME").get_item(
        Key={"pk": f"conflict#{plan.policy_id}#{plan.draft_version_id}"}, ConsistentRead=True,
    ).get("Item", {})
    if item.get("expires_at", 0) <= time.time():
        return {}
    return {row["id"]: row for row in item.get("findings", [])}


def verification_agent(service, actor, plan, retrieval, detection, check_budget) -> Review:
    head = draft(service, actor, plan.policy_id, plan.draft_version_id, plan.draft_checksum)
    reviews = stored_reviews(service, actor, plan)
    cached = {}
    warnings = set()

    def resolve_reference(value, scope, active_only=False):
        check_budget()
        actor.require(PERMISSIONS)
        ref = Evidence.read(value)
        if ref.scope != scope:
            raise ValueError("Invalid evidence scope")
        if scope == "draft":
            if ref.policy_id != plan.policy_id or ref.version_id != plan.draft_version_id or ref.checksum != plan.draft_checksum:
                raise ValueError("Invalid draft evidence")
            fields = head["draft_data"]
        else:
            if ref.policy_id not in cached:
                policy = conflict.current_policy(service, ref.policy_id)
                if not policy or policy.get("publication_state") != "published":
                    raise Problem(409, "Published source unavailable")
                frozen = versions.exact(service, policy, versions.version_id(policy))
                if frozen["content_checksum"] != versions.checksum(policy):
                    raise Problem(409, "Published source changed")
                cached[ref.policy_id] = frozen
            frozen = cached[ref.policy_id]
            fields = frozen["fields"]
            if frozen["version_id"] != ref.version_id or frozen["content_checksum"] != ref.checksum:
                raise ValueError("Stale published source")
            if active_only and validity(fields, plan.effective_on) != "active":
                raise ValueError("Invalid effective date")
        lines = fields["content"].splitlines()
        excerpt = lines[ref.line - 1].strip()
        if not 0 < len(excerpt) <= 500 or excerpt_hash(excerpt) != ref.line_checksum:
            raise ValueError("Evidence line changed")
        return ref, excerpt, fields

    sources = []
    for source in retrieval.get("sources", [])[:RETRIEVAL_LIMIT]:
        try:
            ref, _, _ = resolve_reference(source, "published", active_only=True)
        except (ValueError, IndexError, AttributeError, TypeError, KeyError, Problem) as exc:
            if isinstance(exc, Problem) and exc.status not in (400, 404, 409):
                raise
            warnings.add("retrieval_evidence_rejected")
        else:
            sources.append(asdict(ref))

    findings = []
    for row in detection.get("findings", [])[:conflict.MAX_FINDINGS]:
        try:
            proposed, left, proposal = resolve_reference(row["draft"], "draft")
            published, right, publication = resolve_reference(row["published"], "published")
            window = conflict.scope_window(proposal, publication, plan.effective_on)
            kind = row["kind"]
            if (proposed.policy_id == published.policy_id or not window
                    or row["id"] != conflict.pair_id(asdict(proposed), asdict(published))
                    or window != (row["overlap_from"], row["overlap_until"]) or kind not in FINDING_KINDS):
                raise ValueError("Invalid finding")
            one, two = facts(left), facts(right)
            known = set()
            if kind == "relationship":
                actor.require(PERMISSIONS)
                target = conflict.current_policy(service, one[1]) if one and one[0] == "relationship" else None
                if not target or target.get("publication_state") != "published":
                    raise ValueError("Policy relationship unavailable")
                known.add(target["policy_id"])
            if kind == "related_text":
                if (one and two and one[:2] == two[:2]) or not conflict.comparable({"excerpt": left}, {"excerpt": right}):
                    raise ValueError("Unsupported similarity")
            elif disagreement(one, two, known) != kind:
                raise ValueError("Unsupported contradiction")
        except (ValueError, IndexError, AttributeError, TypeError, KeyError, Problem) as exc:
            if isinstance(exc, Problem) and exc.status not in (400, 404, 409):
                raise
            warnings.add("conflict_evidence_rejected")
            continue
        prior = reviews.get(row["id"], {})
        decision = prior.get("review", {})
        reviewed = (prior.get("status") in ("confirmed", "dismissed") and decision.get("at")
                    and decision.get("actor") and decision["actor"] != head.get("draft_author")
                    and isinstance(decision.get("reason"), str) and decision["reason"].strip()
                    and prior.get("kind") == row["kind"]
                    and prior.get("draft", {}).get("excerpt") == left and prior.get("published", {}).get("excerpt") == right
                    and conflict.pair_id(prior["draft"], prior["published"]) == row["id"])
        status = prior["status"] if reviewed else "pending"
        finding = {"id": row["id"], "kind": kind, "draft": asdict(proposed), "published": asdict(published),
                   "overlap_from": window[0], "overlap_until": window[1], "status": status,
                   "risk": risk_agent(kind, status, (left, right))}
        if kind == "related_text" and row.get("signal") in SIGNALS and row.get("signal_model") == conflict.MODEL:
            finding.update(signal=row["signal"], signal_model=conflict.MODEL)
        if reviewed:
            finding["review"] = {"source": "policy_conflict_review", "at": decision["at"]}
        findings.append(finding)
    # An edit during analysis invalidates the draft anchor even if no findings exist.
    draft(service, actor, plan.policy_id, plan.draft_version_id, plan.draft_checksum)
    return {"sources": sources, "findings": findings, "warnings": sorted(warnings), "verified_at": now()}


def reporting_agent(plan: Plan, verified: Review, warnings, checked_policies):
    findings = verified["findings"]
    return {"policy_id": plan.policy_id, "draft_version_id": plan.draft_version_id,
            "effective_on": plan.effective_on, "verified_at": verified["verified_at"],
            "checked_policies": checked_policies,
            "sources": verified["sources"], "findings": findings, "warnings": sorted(set(warnings)),
            "review_counts": {status: sum(row["status"] == status for row in findings)
                              for status in ("pending", "confirmed", "dismissed")},
            "risk_counts": {level: sum(row["risk"]["severity"] == level for row in findings)
                            for level in ("high", "medium", "low", "none")},
            "summary": f"{len(verified['sources'])} verified references; {len(findings)} evidence-backed candidates.",
            "assessment_scope": "operational_triage"}
