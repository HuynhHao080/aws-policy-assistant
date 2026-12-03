"""Permissions enforced on claims delivered by the API Gateway JWT authorizer."""
import json
import os
import re
from dataclasses import dataclass


VIEWER = frozenset({
    "catalog.read", "profile.read", "account.delete_self", "documents.read_own",
    "documents.upload_own", "documents.submit_own", "documents.edit_own", "documents.delete_own",
    "answers.ask", "history.read_own", "history.feedback_own", "history.delete_own",
    "tickets.read_own", "tickets.create_own", "tickets.edit_own", "tickets.delete_own",
})
GROUP_PERMISSIONS = {
    "viewers": VIEWER,
    "policy-editors": frozenset({"policy.read", "policy.edit", "policy.review", "policy.conflict.read", "analysis.run", "shop.read", "shop.edit",
                                 "compliance.queue", "compliance.read", "compliance.create", "compliance.remediate"}),
    "support-operators": frozenset({"support.read", "support.edit"}),
    "policy-approvers": frozenset({"policy.read", "policy.review", "policy.approve", "policy.conflict.read", "policy.conflict.review", "analysis.run",
                                   "compliance.queue", "compliance.read", "compliance.create", "compliance.review"}),
    "policy-publishers": frozenset({"policy.read", "policy.publish", "policy.delete", "shop.read", "shop.publish"}),
    "security-auditors": frozenset({"audit.read", "compliance.queue", "compliance.audit", "compliance.operate",
                                    "compliance.retention"}),
    "organization-admins": frozenset({"operations.read", "quality.read", "compliance.queue", "compliance.operate",
                                      "compliance.reassign", "compliance.escalate"}),
    "platform-admins": frozenset({"operations.read"}),
    "administrators": frozenset({"operations.read", "quality.read"}),
}
# The existing hosted workspace used a single staff group for its original routes.
LEGACY_ADMIN_PERMISSIONS = frozenset({
    "audit.read", "policy.read", "policy.edit", "policy.review", "policy.publish", "policy.delete",
    "shop.read", "shop.edit", "shop.publish", "support.read", "support.edit",
})
IDENTITY = re.compile(r"[A-Za-z0-9_-]{1,128}")
GROUP = re.compile(r"[A-Za-z0-9_-]{1,128}")


class AuthorizationError(Exception):
    def __init__(self, status):
        self.status = status


@dataclass(frozen=True)
class Principal:
    subject: str
    groups: tuple[str, ...]
    permissions: frozenset[str]
    username: str | None
    email: str

    def require(self, permissions):
        if not self.permissions.issuperset(permissions):
            raise AuthorizationError(403)


def group_names(value):
    if isinstance(value, str):
        value = value.strip()
        if value.startswith("[") and value.endswith("]"):
            try:
                value = json.loads(value)
            except ValueError:
                # HTTP API events can render an array as [group-one, group-two].
                value = [part.strip() for part in value[1:-1].split(",")]
        else:
            value = [value]
    if not isinstance(value, list) or len(value) > 100:
        return ()
    if any(not isinstance(group, str) or not GROUP.fullmatch(group) for group in value):
        return ()
    return tuple(dict.fromkeys(value))


def principal(event):
    claims = event
    for field in ("requestContext", "authorizer", "jwt", "claims"):
        if not isinstance(claims, dict):
            raise AuthorizationError(401)
        claims = claims.get(field)
    if not isinstance(claims, dict) or claims.get("token_use") != "id":
        raise AuthorizationError(401)
    subject = claims.get("sub")
    if not isinstance(subject, str) or not IDENTITY.fullmatch(subject):
        raise AuthorizationError(401)
    groups = group_names(claims.get("cognito:groups"))
    permissions = VIEWER.union(*(GROUP_PERMISSIONS.get(group, ()) for group in groups))
    if "administrators" in groups and os.environ.get("PUBLIC_LEGACY_ADMIN_ACCESS") == "true":
        permissions = permissions.union(LEGACY_ADMIN_PERMISSIONS)
    username = claims.get("cognito:username")
    email = claims.get("email")
    return Principal(subject, groups, permissions, username if isinstance(username, str) else None,
                     email if isinstance(email, str) else "")


def request_id(event):
    context = event.get("requestContext")
    value = context.get("requestId") if isinstance(context, dict) else None
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_+=-]{1,80}", value) else "unknown"


POLICY_ACTIONS = {
    "save_draft": "policy.edit", "restore_previous": "policy.edit", "discard_draft": "policy.edit",
    "submit_review": "policy.edit", "approve": "policy.approve", "reject_review": "policy.approve",
    "publish": "policy.publish", "archive": "policy.publish",
}
SHOP_ACTIONS = {
    "save_draft": "shop.edit", "discard_draft": "shop.edit",
    "publish": "shop.publish", "unpublish": "shop.publish",
}
COMPLIANCE_ACTIONS = {
    **dict.fromkeys(("claim_review", "release_review", "decide", "add_task", "verify_task", "return_task", "resolve"),
                    "compliance.review"),
    **dict.fromkeys(("claim_task", "release_task", "submit_task"), "compliance.remediate"),
    "unassign_task": "compliance.review",
}
COMPLIANCE_OPERATIONS_ACTIONS = {
    "reassign": "compliance.reassign",
    **dict.fromkeys(("evaluate_escalations", "acknowledge_escalation"), "compliance.escalate"),
    **dict.fromkeys(("set_hold", "release_hold", "archive", "restore_archive"), "compliance.retention"),
}


@dataclass(frozen=True)
class Rule:
    permissions: tuple[str, ...] = ()
    actions: dict[str, str] | None = None

    def authorize(self, actor):
        actor.require(self.permissions)
        if self.actions and actor.permissions.isdisjoint(self.actions.values()):
            raise AuthorizationError(403)

    def authorize_action(self, actor, action):
        if self.actions is None:
            return True
        permission = self.actions.get(action) if isinstance(action, str) else None
        if permission is None:
            return False
        actor.require((permission,))
        return True


# Only registered method/path pairs can reach the application's handlers.
POLICY = r"/admin/policies/[^/]+"
DOCUMENT = r"/documents/[^/]+"
HISTORY = r"/conversations/[^/]+"
TICKET = r"/tickets/[^/]+"
STAFF_TICKET = r"/admin/tickets/[^/]+/[^/]+"
CASES = r"/admin/compliance/cases"
ROUTES = tuple((method, re.compile(path), rule) for method, path, rule in (
    ("GET", r"/policies(?:/[^/]+|/)?", Rule(("catalog.read",))),
    ("GET", r"/shop", Rule(("catalog.read",))),
    ("GET", r"/me", Rule(("profile.read",))),
    ("POST", r"/account/delete", Rule(("account.delete_self",))),
    ("POST", r"/ask", Rule(("answers.ask",))),
    ("GET", r"/documents", Rule(("documents.read_own",))),
    ("GET", DOCUMENT + r"/(?:status|download|text)", Rule(("documents.read_own",))),
    ("POST", r"/documents/upload-session", Rule(("documents.upload_own",))),
    ("POST", r"/documents/submit(?:-versioned)?", Rule(("documents.submit_own",))),
    ("PATCH", DOCUMENT, Rule(("documents.edit_own",))),
    ("DELETE", DOCUMENT, Rule(("documents.delete_own",))),
    ("GET", r"/conversations", Rule(("history.read_own",))),
    ("PATCH", HISTORY + r"/feedback", Rule(("history.feedback_own",))),
    ("DELETE", HISTORY, Rule(("history.delete_own",))),
    ("GET", r"/tickets", Rule(("tickets.read_own",))),
    ("POST", r"/tickets", Rule(("tickets.create_own",))),
    ("GET", TICKET, Rule(("tickets.read_own",))),
    ("PATCH", TICKET, Rule(("tickets.edit_own",))),
    ("DELETE", TICKET, Rule(("tickets.delete_own",))),
    ("GET", r"/admin/overview", Rule(("operations.read",))),
    ("GET", r"/admin/dashboard", Rule(("operations.read", "quality.read"))),
    ("GET", r"/admin/quality", Rule(("quality.read",))),
    ("GET", r"/admin/audit", Rule(("audit.read",))),
    ("GET", CASES, Rule(("compliance.queue",))),
    ("POST", CASES, Rule(("compliance.create", "compliance.read"))),
    ("GET", CASES + r"/[a-f0-9]{32}", Rule(("compliance.read",))),
    ("PATCH", CASES + r"/[a-f0-9]{32}", Rule(("compliance.read",), COMPLIANCE_ACTIONS)),
    ("GET", CASES + r"/[a-f0-9]{32}/audit", Rule(("compliance.audit", "audit.read"))),
    ("GET", r"/admin/compliance/operations", Rule(("compliance.operate",))),
    ("GET", CASES + r"/[a-f0-9]{32}/operations(?:/history)?", Rule(("compliance.operate",))),
    ("POST", CASES + r"/[a-f0-9]{32}/operations", Rule(("compliance.operate", "compliance.reassign"))),
    ("PATCH", CASES + r"/[a-f0-9]{32}/operations", Rule(("compliance.operate",), COMPLIANCE_OPERATIONS_ACTIONS)),
    ("GET", r"/admin/analysis(?:/[a-f0-9]{32}(?:/report)?)?", Rule(("analysis.run", "policy.read", "policy.review"))),
    ("POST", r"/admin/analysis(?:/[a-f0-9]{32}/(?:advance|cancel))?", Rule(("analysis.run", "policy.read", "policy.review"))),
    ("GET", r"/admin/tickets", Rule(("support.read",))),
    ("GET", STAFF_TICKET, Rule(("support.read",))),
    ("PATCH", STAFF_TICKET, Rule(("support.edit",))),
    ("GET", r"/admin/policies", Rule(("policy.read",))),
    ("GET", POLICY + r"/conflicts", Rule(("policy.conflict.read",))),
    ("POST", POLICY + r"/conflicts", Rule(("policy.conflict.read",))),
    ("PATCH", POLICY + r"/conflicts", Rule(("policy.conflict.review",))),
    ("GET", POLICY, Rule(("policy.read",))),
    ("PATCH", POLICY, Rule(actions=POLICY_ACTIONS)),
    ("PUT", POLICY, Rule(("policy.edit", "policy.publish"))),
    ("DELETE", POLICY, Rule(("policy.edit", "policy.delete"))),
    ("GET", r"/admin/shop", Rule(("shop.read",))),
    ("PATCH", r"/admin/shop", Rule(actions=SHOP_ACTIONS)),
))


def route_rule(method, path):
    for verb, pattern, rule in ROUTES:
        if method == verb and pattern.fullmatch(path):
            return rule
    return None
