"""Submit an owned, versioned PDF and coordinate content reuse in DynamoDB."""
import hashlib
import re
import time
from uuid import uuid4

from boto3.dynamodb.types import TypeSerializer
from botocore.exceptions import ClientError

try:
    from .quality import account_guard
    from .service import MAX_BYTES, Problem, now, text
except ImportError:
    from quality import account_guard
    from service import MAX_BYTES, Problem, now, text


RECEIPT = "pdf_duplicate"
CLAIM = "pdf_ingestion"
REUSABLE = ("pending", "processing", "ocr_pending", "processed")
MAX_COMMIT_ATTEMPTS = 4
VERSION_UNAVAILABLE = "The uploaded version is unavailable; upload the file again"
EXACT_VERSION_ERRORS = {"403", "404", "405", "AccessDenied", "MethodNotAllowed", "NotFound", "NoSuchKey", "NoSuchVersion"}
encode = TypeSerializer().serialize


def item_key(doc_id):
    return {"doc_id": {"S": doc_id}}


def read(service, doc_id):
    return service.docs.get_item(Key={"doc_id": doc_id}, ConsistentRead=True).get("Item", {})


def expected_fingerprint(data):
    version = data.get("expected_version_id")
    try:
        valid_version = isinstance(version, str) and version not in ("", "null") and len(version.encode("utf-8")) <= 1024
    except UnicodeError:
        valid_version = False
    if not valid_version:
        raise Problem(400, "expected_version_id must be a non-null S3 version ID")
    digest = data.get("expected_sha256")
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", digest):
        raise Problem(400, "expected_sha256 must be a 64-character hexadecimal SHA-256")
    return version, digest.lower()


def pdf_fingerprint(service, key, expected_version=None):
    s3 = service.client("s3")
    target = {"Bucket": service.bucket, "Key": key}
    if expected_version is not None:
        target["VersionId"] = expected_version
    try:
        head = s3.head_object(**target)
    except ClientError as exc:
        code = exc.response["Error"]["Code"]
        if expected_version is not None and code in EXACT_VERSION_ERRORS:
            raise Problem(409, VERSION_UNAVAILABLE) from None
        if code in {"404", "403", "NoSuchKey", "NotFound", "AccessDenied"}:
            raise Problem(409, "Upload the file before submitting") from None
        raise
    version = head.get("VersionId")
    if expected_version is not None and (head.get("DeleteMarker") or version != expected_version):
        raise Problem(409, VERSION_UNAVAILABLE)
    size = head["ContentLength"]
    if head.get("ContentType") != "application/pdf" or not 0 < size <= MAX_BYTES:
        raise Problem(400, "Upload must be a non-empty PDF of at most 10 MiB")
    if not version or version == "null":
        raise Problem(503, "Document bucket versioning must be enabled")
    try:
        obj = s3.get_object(**(target | {"VersionId": version}))
    except ClientError as exc:
        code = exc.response["Error"]["Code"]
        if code in {"404", "NoSuchVersion", "NoSuchKey"} or (
                expected_version is not None and code in EXACT_VERSION_ERRORS):
            raise Problem(409, VERSION_UNAVAILABLE) from None
        raise
    digest, length = hashlib.sha256(), 0
    signature = b""
    stream = obj["Body"]
    try:
        if expected_version is not None and (obj.get("DeleteMarker") or obj.get("VersionId") != expected_version):
            raise Problem(409, VERSION_UNAVAILABLE)
        while chunk := stream.read(min(65536, size - length + 1)):
            length += len(chunk)
            if length > size:
                raise Problem(409, "The uploaded version could not be verified")
            digest.update(chunk)
            if expected_version is not None and len(signature) < 5:
                signature += chunk[:5 - len(signature)]
    finally:
        stream.close()
    if length != size:
        raise Problem(409, "The uploaded version could not be verified")
    if expected_version is not None and signature != b"%PDF-":
        raise Problem(400, "The uploaded version is not a PDF")
    return version, size, digest.hexdigest()


def schedule(service, doc, fields, claim_key, claim):
    owner, doc_id = doc["owner_id"], doc["doc_id"]
    table = service.docs.name
    target_id = claim.get("target_id")
    target = read(service, target_id) if target_id else {}
    reuse = bool(target and target.get("status") in REUSABLE)
    if claim and (claim.get("owner_id") != owner or claim.get("record_type") != CLAIM or not target_id):
        raise Problem(503, "Ingestion state requires operator review")
    if target and (target.get("owner_id") != owner or (reuse and target.get("ingestion_key") != claim_key)):
        raise Problem(503, "Ingestion state requires operator review")
    operations = [account_guard(service, owner)]
    if reuse:
        names = {":owner": owner, ":marker": claim_key}
        statuses = {f":s{i}": status for i, status in enumerate(REUSABLE)}
        operations.append({"ConditionCheck": {
            "TableName": table, "Key": item_key(target_id),
            "ConditionExpression": "owner_id=:owner AND ingestion_key=:marker AND #s IN (" + ",".join(statuses) + ")",
            "ExpressionAttributeNames": {"#s": "status"},
            "ExpressionAttributeValues": {k: encode(v) for k, v in (names | statuses).items()},
        }})
        changes = {"status": "duplicate", "record_type": RECEIPT, "duplicate_of": target_id,
                   "expires_at": int(time.time()) + 30 * 86400, "updated_at": fields["updated_at"]}
    else:
        changes = fields
        if claim_key:
            changes = fields | {"ingestion_key": claim_key}
            put = {
                "TableName": table,
                "Item": {k: encode(v) for k, v in {
                    "doc_id": claim_key, "target_id": doc_id, "owner_id": owner, "record_type": CLAIM,
                }.items()},
                "ConditionExpression": "attribute_not_exists(doc_id)",
            }
            if target_id:
                put["ConditionExpression"] = "target_id=:previous AND owner_id=:owner"
                put["ExpressionAttributeValues"] = {":previous": encode(target_id), ":owner": encode(owner)}
            operations.append({"Put": put})
    aliases = {f"#f{i}": name for i, name in enumerate(changes)}
    values = {f":v{i}": encode(value) for i, value in enumerate(changes.values())}
    assignments = [f"{alias}={value}" for alias, value in zip(aliases, values)]
    condition = "owner_id=:owner AND #state=:awaiting AND s3_key=:key"
    if doc.get("require_version") is True:
        condition += " AND require_version=:strict AND submit_expires_at>:clock"
        values.update({":strict": encode(True), ":clock": encode(int(time.time()))})
    operations.append({"Update": {
        "TableName": table, "Key": item_key(doc_id),
        "UpdateExpression": "SET " + ", ".join(assignments) + (" REMOVE filename, title, created_at" if reuse else ""),
        "ConditionExpression": condition,
        "ExpressionAttributeNames": {"#state": "status", **aliases},
        "ExpressionAttributeValues": {":owner": encode(owner), ":awaiting": encode("awaiting_upload"),
                                      ":key": encode(doc["s3_key"]), **values},
    }})
    service.client("dynamodb").transact_write_items(TransactItems=operations, ClientRequestToken=uuid4().hex)
    if reuse:
        return {"doc_id": target_id, "status": target["status"], "deduplicated": True}
    result = {"doc_id": doc_id, "status": "pending"}
    if doc.get("require_version") is True:
        result["s3_version"] = fields["s3_version"]
    return result


def recoverable_conflict(exc):
    code = exc.response["Error"]["Code"]
    if code in ("TransactionConflictException", "TransactionInProgressException"):
        return True
    reasons = {reason.get("Code") for reason in exc.response.get("CancellationReasons", [])}
    allowed = {"None", None, "TransactionConflict", "ConditionalCheckFailed"}
    return code == "TransactionCanceledException" and bool(reasons - {"None", None}) and reasons <= allowed


def persist_session(service, item):
    owner = item["owner_id"]
    try:
        service.client("dynamodb").transact_write_items(
            TransactItems=[account_guard(service, owner), {"Put": {
                "TableName": service.docs.name,
                "Item": {k: encode(v) for k, v in item.items()},
                "ConditionExpression": "attribute_not_exists(doc_id)",
            }}],
            ClientRequestToken=uuid4().hex,
        )
    except ClientError as exc:
        if recoverable_conflict(exc):
            check_account(service, owner)
        raise


def check_account(service, owner):
    state = service.table("USAGE_TABLE_NAME").get_item(
        Key={"pk": "account#" + owner}, ConsistentRead=True,
    ).get("Item", {})
    if state.get("state") == "deleting":
        raise Problem(410, "Account deletion is in progress") from None


def release_claim(service, doc):
    marker = doc.get("ingestion_key")
    if not marker:
        return
    try:
        service.docs.delete_item(
            Key={"doc_id": marker},
            ConditionExpression="record_type=:kind AND owner_id=:owner AND target_id=:target",
            ExpressionAttributeValues={":kind": CLAIM, ":owner": doc["owner_id"], ":target": doc["doc_id"]},
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise


def existing_submission(service, doc, owner, expected=None):
    if doc.get("record_type") == RECEIPT:
        target = read(service, doc["duplicate_of"])
        if target.get("owner_id") != owner or target.get("record_type") or target.get("status") not in (*REUSABLE, "failed"):
            raise Problem(409, "The original document is no longer available; start a new upload")
        return {"doc_id": target["doc_id"], "status": target["status"], "deduplicated": True}
    if doc["status"] in (*REUSABLE, "failed"):
        result = {"doc_id": doc["doc_id"], "status": doc["status"]}
        if expected is not None:
            if (doc.get("s3_version"), doc.get("content_sha256")) != expected:
                raise Problem(409, "A different version or SHA-256 was already submitted")
            result["s3_version"] = expected[0]
        return result
    if doc["status"] != "awaiting_upload":
        raise Problem(409, "Create a new upload session for this document")
    return None


def submit(service, owner, data):
    doc_id = text(data.get("doc_id"), "doc_id", 100)
    key = text(data.get("s3_key"), "s3_key", 250)
    fingerprint = None
    for attempt in range(MAX_COMMIT_ATTEMPTS + 1):
        doc = read(service, doc_id)
        if doc.get("owner_id") != owner or doc.get("record_type") not in (None, RECEIPT) or doc.get("status") == "deleted":
            raise Problem(404, "Document not found")
        if key != doc.get("s3_key"):
            raise Problem(400, "s3_key must match the upload session")
        versioned = doc.get("require_version") is True
        supplied = "expected_version_id" in data or "expected_sha256" in data
        if versioned != supplied:
            raise Problem(409, "The submit fingerprint must match the upload session mode")
        expected = expected_fingerprint(data) if versioned else None
        previous = existing_submission(service, doc, owner, expected)
        if previous:
            return previous
        if versioned and doc.get("submit_expires_at", 0) <= int(time.time()):
            raise Problem(409, "The version-bound upload session has expired")
        if key != f"quarantine/{doc_id}/document":
            raise Problem(409, "Create a new upload session for this document")
        if attempt == MAX_COMMIT_ATTEMPTS:
            break
        if fingerprint is None:
            fingerprint = pdf_fingerprint(service, key, expected[0]) if versioned else pdf_fingerprint(service, key)
        version, size, digest = fingerprint
        if versioned and digest != expected[1]:
            raise Problem(409, "The uploaded version does not match expected_sha256")
        marker = None
        if not (versioned or doc.get("keep_separate")):
            marker = "pdf-dedup#" + hashlib.sha256((owner + "\0" + digest).encode()).hexdigest()
        stamp = now()
        fields = {"status": "pending", "updated_at": stamp, "submitted_at": stamp, "s3_version": version,
                  "size_bytes": size, "content_sha256": digest, "dispatch_id": uuid4().hex, "attempts": 0}
        claim = read(service, marker) if marker else {}
        if claim.get("target_id") == doc_id:
            # Another submit for this session committed after this read of the document.
            continue
        try:
            return schedule(service, doc, fields, marker, claim)
        except ClientError as exc:
            if not recoverable_conflict(exc):
                raise
            check_account(service, owner)
            time.sleep(.02 * (attempt + 1))
    raise Problem(409, "Ingestion is changing; retry the same upload session")
