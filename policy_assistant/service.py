"""Authenticated application operations; no credentials or content in logs."""
import base64
import json
import logging
import os
import re
import time
from datetime import datetime, timezone
from uuid import uuid4

import boto3
from boto3.dynamodb.conditions import Key, Attr
from boto3.dynamodb.types import TypeSerializer
from botocore.config import Config
from botocore.exceptions import ClientError
try:
    from .authorization import AuthorizationError, request_id
except ImportError:
    from authorization import AuthorizationError, request_id

log = logging.getLogger(__name__)
MAX_BYTES = 10 * 1024 * 1024
MAX_EXTRACTION_BYTES = 2_000_000
MAX_PAGE_PREVIEW_CHARS = 20_000
HAIKU_MODEL_ID = "global.anthropic.claude-haiku-5-5"


def bedrock_enabled():
    return os.environ.get("BEDROCK_INFERENCE_ENABLED") == "true" and os.environ.get("BEDROCK_MODEL_ID") == HAIKU_MODEL_ID


class Problem(Exception):
    def __init__(self, status, message):
        self.status, self.message = status, message
        super().__init__(message)


def now():
    return datetime.now(timezone.utc).isoformat()


def body(event):
    try:
        raw = event.get("body") or "{}"
        if len(raw) > 100_000:
            raise ValueError()
        if event.get("isBase64Encoded"):
            raw = base64.b64decode(raw, validate=True).decode("utf-8")
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError()
        return data
    except (ValueError, TypeError, UnicodeError):
        raise Problem(400, "Body must be a valid JSON object") from None


def text(value, name, maximum=200):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > maximum:
        raise Problem(400, f"{name} must contain 1–{maximum} characters")
    return value.strip()


def encode(key):
    return base64.urlsafe_b64encode(json.dumps(key, separators=(",", ":")).encode()).decode()


def cursor(value, owner, keys):
    if not value:
        return None
    try:
        if not isinstance(value, str) or len(value) > 2048:
            raise ValueError()
        key = json.loads(base64.b64decode(value, altchars=b"-_", validate=True))
        if not isinstance(key, dict) or set(key) != set(keys) or key.get("owner_id") != owner or not all(isinstance(v, str) and v for v in key.values()):
            raise ValueError()
        return key
    except (ValueError, TypeError, UnicodeError):
        raise Problem(400, "Invalid next_token") from None


class Service:
    def __init__(self, documents, policies):
        self.docs, self.policies = documents, policies
        self.region = os.environ.get("AWS_REGION", os.environ.get("AWS_DEFAULT_REGION", "ap-southeast-1"))
        self.db = boto3.resource("dynamodb", region_name=self.region)
        self.bucket = os.environ.get("DOCUMENTS_BUCKET_NAME", "")
        self._clients = {}

    def client(self, name):
        if name not in self._clients:
            api_name = "s3" if name in ("s3-output", "s3-reconcile") else name
            options = {"signature_version": "s3v4", "s3": {"addressing_style": "virtual"}} if api_name == "s3" else {}
            endpoint = {"endpoint_url": f"https://s3.{self.region}.amazonaws.com"} if api_name == "s3" else {}
            retries = {"total_max_attempts": 1} if name in ("s3-output", "s3-reconcile") else {"max_attempts": 2}
            read_timeout = {"lambda": 75, "s3-reconcile": 8}.get(name, 35)
            self._clients[name] = boto3.client(api_name, region_name=self.region, config=Config(
                connect_timeout=3, read_timeout=read_timeout, retries=retries, **options), **endpoint)
        return self._clients[name]

    def reviewer_directory(self):
        if "cognito-idp" not in self._clients:
            self._clients["cognito-idp"] = boto3.client(
                "cognito-idp", region_name=self.region,
                config=Config(connect_timeout=2, read_timeout=3, retries={"total_max_attempts": 1}),
            )
        return self._clients["cognito-idp"]

    def generation_client(self):
        if not bedrock_enabled():
            raise Problem(503, "AI inference is disabled")
        if "bedrock-runtime" not in self._clients:
            self._clients["bedrock-runtime"] = boto3.client(
                "bedrock-runtime", region_name=self.region,
                config=Config(connect_timeout=3, read_timeout=20, retries={"total_max_attempts": 1}),
            )
        return self._clients["bedrock-runtime"]

    def table(self, env):
        name = os.environ.get(env)
        if not name:
            raise Problem(503, "Service configuration is incomplete")
        return self.db.Table(name)

    def owned(self, doc_id, owner):
        doc = self.docs.get_item(Key={"doc_id": doc_id}, ConsistentRead=True).get("Item")
        if not doc or doc.get("owner_id") != owner or doc.get("record_type") or doc.get("status") == "deleted":
            raise Problem(404, "Document not found")
        return doc

    def quota(self, owner, kind):
        """Both per-user/day and global/month reservations succeed atomically."""
        table = self.table("USAGE_TABLE_NAME")
        stamp = datetime.now(timezone.utc)
        limits = {
            "upload": (int(os.environ.get("UPLOADS_PER_USER_DAY", "5")), int(os.environ.get("UPLOADS_PER_MONTH", "300"))),
            "question": (int(os.environ.get("QUESTIONS_PER_USER_DAY", "20")), int(os.environ.get("QUESTIONS_PER_MONTH", "2000"))),
            "request": (1000, 100000),
            "feedback": (50,5000),
            "ticket": (int(os.environ.get("TICKETS_PER_USER_DAY", "5")), int(os.environ.get("TICKETS_PER_MONTH", "200"))),
        }
        daily, monthly = limits[kind]
        keys = [(f"user#{owner}#{kind}#{stamp:%Y-%m-%d}", daily), (f"global#{kind}#{stamp:%Y-%m}", monthly)]
        updates = []
        for key, limit in keys:
            updates.append({"Update": {
                "TableName": table.name,
                "Key": {"pk": {"S": key}},
                "UpdateExpression": "SET expires_at = :ttl ADD #n :one",
                "ConditionExpression": "attribute_not_exists(#n) OR #n < :limit",
                "ExpressionAttributeNames": {"#n": "count"},
                "ExpressionAttributeValues": {
                    ":ttl": {"N": str(int(time.time()) + 65 * 86400)},
                    ":one": {"N": "1"}, ":limit": {"N": str(limit)},
                },
            }})
        try:
            self.client("dynamodb").transact_write_items(TransactItems=updates)
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "TransactionCanceledException" and any(reason.get("Code") == "ConditionalCheckFailed" for reason in exc.response.get("CancellationReasons", [])):
                raise Problem(429, "Usage limit reached. Try again after the daily or monthly reset.") from None
            raise

    def audit(self, owner, action, resource, request_id):
        self.table("AUDIT_TABLE_NAME").put_item(Item={"scope": "admin", "event_id": now() + "#" + uuid4().hex, "actor": owner, "action": action, "resource": resource, "request_id": request_id, "expires_at": int(time.time()) + 90 * 86400})

    def policy_change(self, owner, action, policy_id, request_id, item=None, condition=None, version_writes=()):
        serialize = TypeSerializer().serialize
        audit = {"scope": "admin", "event_id": now() + "#" + uuid4().hex, "actor": owner, "action": action, "resource": policy_id, "request_id": request_id, "expires_at": int(time.time()) + 90 * 86400}
        change = {"Put": {"TableName": self.policies.name, "Item": {k: serialize(v) for k, v in item.items()}}} if item else {"Delete": {"TableName": self.policies.name, "Key": {"policy_id": {"S": policy_id}}}}
        if condition:
            change["Put" if item else "Delete"].update(condition)
        try:
            self.client("dynamodb").transact_write_items(TransactItems=[change, *version_writes, {"Put": {"TableName": self.table("AUDIT_TABLE_NAME").name, "Item": {k: serialize(v) for k, v in audit.items()}}}])
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "TransactionCanceledException" and any(reason.get("Code") in ("ConditionalCheckFailed", "TransactionConflict") for reason in exc.response.get("CancellationReasons", [])):
                raise Problem(409, "Policy changed while saving. Reload before retrying.") from None
            raise

    def list_docs(self, owner, params):
        try:
            limit = int(params.get("limit", "20"))
            if not 1 <= limit <= 50:
                raise ValueError()
        except (ValueError, TypeError):
            raise Problem(400, "limit must be an integer from 1 to 50") from None
        args = {"IndexName": "OwnerCreatedAt", "KeyConditionExpression": Key("owner_id").eq(owner), "ScanIndexForward": False, "Limit": limit, "FilterExpression": Attr("status").ne("deleted") & Attr("record_type").not_exists()}
        start = cursor(params.get("next_token"), owner, {"owner_id", "created_at", "doc_id"})
        if start:
            args["ExclusiveStartKey"] = start
        result = self.docs.query(**args)
        return {"documents": [self.public_doc(d) for d in result.get("Items", [])], "next_token": encode(result["LastEvaluatedKey"]) if result.get("LastEvaluatedKey") else None}

    @staticmethod
    def public_doc(doc):
        fields = {"doc_id", "filename", "title", "status", "created_at", "submitted_at", "updated_at", "page_count", "chunk_count", "size_bytes", "error_code", "s3_key"}
        return {key: value for key, value in doc.items() if key in fields}

    def upload(self, owner, data):
        try:
            from .ingestion import persist_session
        except ImportError:
            from ingestion import persist_session
        filename = text(data.get("filename", "document.pdf"), "filename", 180)
        if "/" in filename or "\\" in filename or not filename.lower().endswith(".pdf") or any(ord(c) < 32 for c in filename):
            raise Problem(400, "Choose a PDF filename without path components")
        keep_separate = data.get("keep_separate", False)
        if not isinstance(keep_separate, bool):
            raise Problem(400, "keep_separate must be a boolean")
        require_version = data.get("require_version", False)
        if not isinstance(require_version, bool):
            raise Problem(400, "require_version must be a boolean")
        self.quota(owner, "upload")
        doc_id = "doc-" + uuid4().hex
        key = f"quarantine/{doc_id}/document"
        post = self.client("s3").generate_presigned_post(Bucket=self.bucket, Key=key, Fields={"Content-Type": "application/pdf"}, Conditions=[["content-length-range", 1, MAX_BYTES], {"Content-Type": "application/pdf"}], ExpiresIn=300)
        stamp = now()
        session = {"doc_id": doc_id, "owner_id": owner, "filename": filename, "title": filename[:-4],
                   "s3_key": key, "status": "awaiting_upload", "created_at": stamp, "updated_at": stamp,
                   "keep_separate": keep_separate}
        result = {"doc_id": doc_id, "s3_key": key, "upload_url": post["url"], "upload_fields": post["fields"],
                  "upload_method": "POST", "expires_in": 300}
        if require_version:
            strict = {"require_version": True, "submit_expires_at": int(time.time()) + 15 * 60}
            session.update(strict)
            result.update(strict)
        persist_session(self, session)
        return result

    def submit(self, owner, data):
        try:
            from .ingestion import submit
        except ImportError:
            from ingestion import submit
        return submit(self, owner, data)

    def read_extraction(self, doc):
        """Read a bounded extraction from the server-selected object version."""
        key = doc.get("extraction_key")
        version = doc.get("extraction_version")
        if not key or not version:
            raise Problem(503, "Extracted text is unavailable")
        obj = self.client("s3").get_object(Bucket=self.bucket, Key=key, VersionId=version)
        try:
            raw = obj["Body"].read(MAX_EXTRACTION_BYTES + 1)
        finally:
            obj["Body"].close()
        if len(raw) > MAX_EXTRACTION_BYTES:
            raise Problem(503, "Document index exceeds its configured limit")
        try:
            parsed = json.loads(raw)
            if not isinstance(parsed, dict) or not isinstance(parsed.get("chunks"), list):
                raise ValueError()
            return parsed
        except (ValueError, UnicodeError):
            raise Problem(503, "Extracted text is unavailable") from None

    def document_text(self, owner, doc, params):
        raw_page = params.get("page", "1")
        if not isinstance(raw_page, str) or not re.fullmatch(r"[1-9][0-9]{0,2}", raw_page):
            raise Problem(400, "page must be an integer from 1 to 100")
        page = int(raw_page)
        if page > 100:
            raise Problem(400, "page must be an integer from 1 to 100")
        if doc["status"] != "processed":
            raise Problem(409, "Document is not processed yet")
        extracted = self.read_extraction(doc)
        pages = extracted.get("pages")
        if type(pages) is not int or not 1 <= pages <= 100:
            raise Problem(503, "Extracted text is unavailable")
        if page > pages:
            raise Problem(400, "Page is outside this document")
        chunks = []
        remaining = MAX_PAGE_PREVIEW_CHARS
        truncated = False
        for chunk in extracted["chunks"]:
            if not isinstance(chunk, dict) or chunk.get("page") != page:
                continue
            value = chunk.get("text")
            if not isinstance(value, str) or not value:
                continue
            if len(value) > remaining:
                if remaining:
                    chunks.append(value[:remaining])
                truncated = True
                break
            chunks.append(value)
            remaining -= len(value)
        current = self.owned(doc["doc_id"], owner)
        account = self.table("USAGE_TABLE_NAME").get_item(Key={"pk": f"account#{owner}"}, ConsistentRead=True).get("Item", {})
        if account.get("state") == "deleting":
            raise Problem(410, "Account deletion is in progress")
        if current.get("status") != "processed" or current.get("extraction_version") != doc["extraction_version"]:
            raise Problem(409, "Document changed while loading extracted text")
        return {"doc_id": doc["doc_id"], "title": current.get("title") or current.get("filename"), "page": page,
                "page_count": pages, "chunks": chunks, "truncated": truncated, "extraction_version": doc["extraction_version"]}

    def document_route(self, method, path, owner, data, params):
        if path == "/documents" and method == "GET":
            return self.list_docs(owner, params)
        if path == "/documents/upload-session" and method == "POST":
            return self.upload(owner, data)
        if method == "POST" and path == "/documents/submit":
            return self.submit(owner, data)
        match = re.fullmatch(r"/documents/(doc-[a-f0-9]{32})(?:/(status|download|text))?", path)
        if not match:
            raise Problem(404, "Invalid document endpoint")
        doc_id, action = match.groups()
        doc = self.owned(doc_id, owner)
        if ("extraction_version" in params and (action != "text" or params["extraction_version"] != doc.get("extraction_version"))
                or "source_version" in params and (action != "download" or params["source_version"] != doc.get("source_version"))):
            raise Problem(404, "Document version is unavailable")
        if method == "GET" and action == "status":
            return {**self.public_doc(doc), "s3_key": doc.get("s3_key")}
        if method == "GET" and action == "text":
            try:
                result = self.document_text(owner, doc, params)
            except ClientError as exc:
                if "extraction_version" in params and exc.response["Error"]["Code"] in ("404", "NoSuchKey", "NoSuchVersion", "NotFound"):
                    raise Problem(404, "Document version is unavailable") from None
                raise
            return result
        if method == "GET" and action == "download":
            if doc["status"] != "processed":
                raise Problem(409, "Document is not processed yet")
            storage = self.client("s3")
            target = {"Bucket": self.bucket, "Key": doc["source_key"], "VersionId": doc["source_version"]}
            if "source_version" in params:
                try:
                    storage.head_object(**target)
                except ClientError as exc:
                    if exc.response["Error"]["Code"] in ("404", "NoSuchKey", "NoSuchVersion", "NotFound"):
                        raise Problem(404, "Document version is unavailable") from None
                    raise
            url = storage.generate_presigned_url("get_object", Params={**target, "ResponseContentDisposition": "attachment; filename=policy-document.pdf"}, ExpiresIn=300)
            return {"doc_id": doc_id, "download_url": url, "expires_in": 300,
                    **({"source_version": doc["source_version"]} if "source_version" in params else {})}
        if method == "PATCH" and action is None:
            title = text(data.get("title"), "title", 180)
            self.docs.update_item(Key={"doc_id": doc_id}, UpdateExpression="SET title=:title", ConditionExpression="owner_id=:owner AND attribute_not_exists(record_type) AND #s<>:deleted AND #s<>:deleting", ExpressionAttributeNames={"#s": "status"}, ExpressionAttributeValues={":title": title, ":owner": owner, ":deleted": "deleted", ":deleting": "deleting"})
            return {"doc_id": doc_id, "title": title}
        if method == "DELETE" and action is None:
            if doc["status"] == "deleting":
                return {"doc_id": doc_id, "status": "deleting"}
            if doc["status"] == "processing" and int(doc.get("lease_until", 0)) > int(time.time()):
                raise Problem(409, "Processing is in progress; retry deletion shortly")
            try:
                self.docs.update_item(
                    Key={"doc_id": doc_id},
                    UpdateExpression="SET #s=:deleting, updated_at=:now, dispatch_id=:dispatch REMOVE lease_until, job_id",
                    ConditionExpression=("owner_id=:owner AND attribute_not_exists(record_type) AND #s<>:deleted "
                                         "AND #s<>:deleting AND (#s<>:processing OR attribute_not_exists(lease_until) OR lease_until<=:clock)"),
                    ExpressionAttributeNames={"#s": "status"},
                    ExpressionAttributeValues={":owner": owner, ":deleting": "deleting", ":deleted": "deleted",
                                               ":processing": "processing", ":clock": int(time.time()), ":now": now(),
                                               ":dispatch": uuid4().hex},
                )
            except ClientError as exc:
                if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
                    raise
                current = self.docs.get_item(Key={"doc_id": doc_id}, ConsistentRead=True).get("Item", {})
                if current.get("owner_id") != owner or current.get("record_type") or current.get("status") != "deleting":
                    raise
            return {"doc_id": doc_id, "status": "deleting"}
        raise Problem(405, "Method not allowed")

    def save_answer(self,owner,item,response_ms):
        try:
            from .quality import save_answer
        except ImportError:
            from quality import save_answer
        save_answer(self,owner,item,response_ms)

    def history(self, method, path, owner, params):
        table = self.table("HISTORY_TABLE_NAME")
        if method == "GET" and path == "/conversations":
            args = {"KeyConditionExpression": Key("owner_id").eq(owner), "ScanIndexForward": False, "Limit": 20, "ConsistentRead": True,"FilterExpression":Attr("expires_at").gt(int(time.time()))}
            key = cursor(params.get("next_token"), owner, {"owner_id", "conversation_id"})
            if key:
                args["ExclusiveStartKey"] = key
            result = table.query(**args)
            return {"conversations": result.get("Items", []), "next_token": encode(result["LastEvaluatedKey"]) if result.get("LastEvaluatedKey") else None}
        match = re.fullmatch(r"/conversations/([^/]{1,100})", path)
        if match and method == "DELETE":
            table.delete_item(Key={"owner_id": owner, "conversation_id": match[1]})
            return {"deleted": True}
        raise Problem(405, "Method not allowed")

    def admin(self, method, path, actor, data, params, correlation_id):
        owner = actor.subject
        if path == "/admin/dashboard" and method == "GET":
            try:
                from .dashboard import summary
            except ImportError:
                from dashboard import summary
            return summary(self, params, include_audit="audit.read" in actor.permissions)
        if path == "/admin/quality" and method=="GET":
            try:
                from .quality import summary
            except ImportError:
                from quality import summary
            return summary(self,params)
        if path == "/admin/shop":
            try:
                from .shop import handle
            except ImportError:
                from shop import handle
            return handle(self, method, owner, data, correlation_id)
        if path == "/admin/overview" and method == "GET":
            usage = self.table("USAGE_TABLE_NAME")
            month = datetime.now(timezone.utc).strftime("%Y-%m")
            totals = {kind: int(usage.get_item(Key={"pk": f"global#{kind}#{month}"}, ConsistentRead=True).get("Item", {}).get("count", 0)) for kind in ("upload", "question", "ticket", "request")}
            return {"month": month, "usage": totals, "model_configured": bedrock_enabled(), "limits": {"uploads": int(os.environ.get("UPLOADS_PER_MONTH", "300")), "questions": int(os.environ.get("QUESTIONS_PER_MONTH", "2000")), "tickets": int(os.environ.get("TICKETS_PER_MONTH", "200")), "requests": 100000}}
        if path == "/admin/audit" and method == "GET":
            args = {"KeyConditionExpression": Key("scope").eq("admin"), "ScanIndexForward": False, "Limit": 30}
            if params.get("next_token"):
                try:
                    token = params["next_token"]
                    if not isinstance(token, str) or len(token) > 2048:
                        raise ValueError()
                    key = json.loads(base64.b64decode(token, altchars=b"-_", validate=True))
                    if not isinstance(key, dict) or set(key) != {"scope", "event_id"} or key["scope"] != "admin" or not isinstance(key["event_id"], str):
                        raise ValueError()
                    args["ExclusiveStartKey"] = key
                except (ValueError, TypeError):
                    raise Problem(400, "Invalid next_token") from None
            result = self.table("AUDIT_TABLE_NAME").query(**args)
            return {"events": result.get("Items", []), "next_token": encode(result["LastEvaluatedKey"]) if result.get("LastEvaluatedKey") else None}
        if path == "/admin/tickets" or path.startswith("/admin/tickets/"):
            try:
                from .tickets import handle
            except ImportError:
                from tickets import handle
            return handle(self, method, path, owner, data, params, correlation_id, admin=True)
        if path == "/admin/analysis" or path.startswith("/admin/analysis/"):
            try:
                from .analysis_workflow import handle
            except ImportError:
                from analysis_workflow import handle
            return handle(self, method, path, actor, data, params, correlation_id)
        if path == "/admin/compliance/operations" or re.fullmatch(
            r"/admin/compliance/cases/[a-f0-9]{32}/operations(?:/history)?", path
        ):
            try:
                from .compliance_operations import handle
            except ImportError:
                from compliance_operations import handle
            return handle(self, method, path, actor, data, params, correlation_id)
        if path == "/admin/compliance/cases" or path.startswith("/admin/compliance/cases/"):
            try:
                from .compliance import handle
            except ImportError:
                from compliance import handle
            return handle(self, method, path, actor, data, params, correlation_id)
        conflict = re.fullmatch(r"/admin/policies/([A-Za-z0-9_-]{1,80})/conflicts", path)
        if conflict:
            try:
                from .policy_conflict_engine import handle
            except ImportError:
                from policy_conflict_engine import handle
            return handle(self, method, conflict[1], owner, data, correlation_id)
        if path == "/admin/policies" or path.startswith("/admin/policies/"):
            try:
                from .policy_admin import handle
            except ImportError:
                from policy_admin import handle
            return handle(self, method, path, owner, data, params, correlation_id)
        raise Problem(404, "Invalid administrator endpoint")

    def request_account_deletion(self, owner, username):
        job_id = "account-" + owner
        usage = self.table("USAGE_TABLE_NAME")
        guard = {"pk": f"account#{owner}", "state": "deleting"}
        existing = self.docs.get_item(Key={"doc_id": job_id}, ConsistentRead=True).get("Item")
        if not existing:
            stamp = now()
            job = {"doc_id": job_id, "record_type": "account_deletion", "owner_id": owner,
                   "username": username, "status": "deleting", "created_at": stamp,
                   "updated_at": stamp, "dispatch_id": uuid4().hex}
            serialize = TypeSerializer().serialize
            try:
                self.client("dynamodb").transact_write_items(TransactItems=[
                    {"Put": {"TableName": usage.name, "Item": {k: serialize(v) for k, v in guard.items()}}},
                    {"Put": {"TableName": self.docs.name, "Item": {k: serialize(v) for k, v in job.items()},
                             "ConditionExpression": "attribute_not_exists(doc_id)"}},
                ], ClientRequestToken=uuid4().hex)
            except ClientError as exc:
                if exc.response["Error"]["Code"] != "TransactionCanceledException":
                    raise
                existing = self.docs.get_item(Key={"doc_id": job_id}, ConsistentRead=True).get("Item")
                if not existing:
                    raise
            else:
                return {"status": "deleting", "message": "Your account and private documents are scheduled for permanent deletion."}
        if (existing.get("owner_id") != owner or existing.get("record_type") != "account_deletion"
                or existing.get("status") not in ("deleting", "deleted")):
            raise Problem(409, "Account deletion state requires operator review")
        if existing["status"] == "deleting":
            # Upgrade the guard of a legacy in-progress job if the owner replays the request.
            usage.put_item(Item=guard)
        return {"status": existing["status"], "message": "Account deletion has already been accepted."}

    def handle(self, event, method, path, actor, rule):
        owner = actor.subject
        params = event.get("queryStringParameters") or {}
        data = body(event) if method in ("POST", "PUT", "PATCH") else {}
        if not rule.authorize_action(actor, data.get("action")):
            raise Problem(400, "Invalid action")
        if method == "GET" and path.startswith("/admin/policies/") and params.get("review") == "deadlines":
            actor.require(("policy.review",))
        if path == "/account/delete" and method == "POST":
            if data.get("confirmation") != "DELETE":
                raise Problem(400, "Explicit account deletion confirmation is required")
            username = actor.username
            if not username or not username.strip() or len(username) > 128:
                raise AuthorizationError(401)
            return self.request_account_deletion(owner, username)
        account = self.table("USAGE_TABLE_NAME").get_item(Key={"pk": f"account#{owner}"}, ConsistentRead=True).get("Item", {})
        if account.get("state") == "deleting":
            raise Problem(410, "Account deletion is in progress")
        self.quota(owner, "request")
        if path == "/me" and method == "GET":
            return {"user_id": owner, "email": actor.email, "groups": list(actor.groups), "permissions": sorted(actor.permissions), "limits": {"uploads_per_day": int(os.environ.get("UPLOADS_PER_USER_DAY", "5")), "questions_per_day": int(os.environ.get("QUESTIONS_PER_USER_DAY", "20")), "tickets_per_day": int(os.environ.get("TICKETS_PER_USER_DAY", "5"))}, "ai_available": bedrock_enabled()}
        if path == "/shop" and method == "GET":
            try:
                from .shop import customer, load
            except ImportError:
                from shop import customer, load
            return customer(load(self))
        if path == "/documents" or path.startswith("/documents/"):
            return self.document_route(method, path, owner, data, params)
        if path == "/tickets" or path.startswith("/tickets/"):
            try:
                from .tickets import handle
            except ImportError:
                from tickets import handle
            return handle(self, method, path, owner, body(event) if method == "DELETE" else data, params, request_id(event))
        feedback_match=re.fullmatch(r"/conversations/([^/]{1,150})/feedback",path)
        if feedback_match and method=="PATCH":
            try:
                from .quality import feedback
            except ImportError:
                from quality import feedback
            return feedback(self,owner,feedback_match[1],data)
        if path.startswith("/conversations"):
            return self.history(method, path, owner, params)
        if path.startswith("/admin/"):
            return self.admin(method, path, actor, data, params, request_id(event))
        if path == "/ask" and method == "POST":
            try:
                from .assistant import answer
            except ImportError:
                from assistant import answer
            return answer(self, owner, data)
        raise Problem(404, "Invalid endpoint")
