"""Durable dispatch, bounded PDF extraction, deletion and stuck-job recovery."""
import hashlib
import io
import json
import logging
import os
import time
from uuid import uuid4
from datetime import datetime, timedelta, timezone

from boto3.dynamodb.conditions import Key, Attr
from boto3.dynamodb.types import TypeDeserializer
from botocore.exceptions import ClientError
from pypdf import PdfReader
from pypdf.errors import PdfReadError

try:
    from . import output_reconciliation as outputs
    from .ingestion import CLAIM, release_claim
    from .service import MAX_BYTES, Problem, now
except ImportError:
    import output_reconciliation as outputs
    from ingestion import CLAIM, release_claim
    from service import MAX_BYTES, Problem, now

log = logging.getLogger(__name__)
MAX_ATTEMPTS = 3
MAX_REDELIVERY_WAIT = timedelta(hours=1)


def extract(raw):
    if not raw.startswith(b"%PDF-"):
        raise Problem(422, "invalid_pdf")
    try:
        reader = PdfReader(io.BytesIO(raw), strict=False)
        if reader.is_encrypted:
            raise Problem(422, "encrypted_pdf")
        if not 1 <= len(reader.pages) <= 100:
            raise Problem(422, "pdf_page_limit")
        chunks = []
        total = 0
        for number, page in enumerate(reader.pages, 1):
            # Do not execute PDF scripts, embedded files, annotations or links.
            if page.get("/AA") or page.get("/JS"):
                raise Problem(422, "active_pdf_content")
            content = (page.extract_text() or "").replace("\x00", "").strip()
            total += len(content)
            if total > 300_000:
                raise Problem(422, "pdf_text_limit")
            for start in range(0, len(content), 1200):
                fragment = content[start:start + 1400].strip()
                if fragment:
                    chunks.append({"page": number, "text": fragment})
        return {"pages": len(reader.pages), "chunks": chunks}
    except (PdfReadError, ValueError, KeyError, TypeError, RecursionError):
        raise Problem(422, "invalid_pdf") from None


def parse_document(service, doc, raw):
    import os
    function = os.environ.get("PDF_PARSER_FUNCTION_NAME")
    if not function:
        # Offline tests use the identical pure parsing function without AWS Lambda.
        if os.environ.get("ALLOW_LOCAL_PDF_PARSER") != "true":
            raise RuntimeError("Isolated PDF parser is not configured")
        return extract(raw)
    url = service.client("s3").generate_presigned_url("get_object", Params={"Bucket": service.bucket, "Key": doc["s3_key"], "VersionId": doc["s3_version"]}, ExpiresIn=120)
    response = service.client("lambda").invoke(FunctionName=function, InvocationType="RequestResponse", Payload=json.dumps({"doc_id": doc["doc_id"], "source_url": url}).encode())
    try:
        payload = json.loads(response["Payload"].read())
    finally:
        response["Payload"].close()
    if response.get("FunctionError") or not isinstance(payload, dict) or payload.get("retry"):
        raise RuntimeError("PDF parser temporarily unavailable")
    allowed_errors = {"invalid_pdf", "encrypted_pdf", "pdf_page_limit", "active_pdf_content", "pdf_text_limit", "pdf_size_limit"}
    if payload.get("error_code") in allowed_errors:
        raise Problem(422, payload["error_code"])
    if type(payload.get("pages")) is not int or not 1 <= payload["pages"] <= 100 or not isinstance(payload.get("chunks"), list) or len(payload["chunks"]) > 500:
        raise RuntimeError("Invalid PDF parser response")
    chunks = []
    for chunk in payload["chunks"]:
        if not isinstance(chunk, dict) or type(chunk.get("page")) is not int or not 1 <= chunk["page"] <= payload["pages"] or not isinstance(chunk.get("text"), str) or len(chunk["text"]) > 1400:
            raise RuntimeError("Invalid PDF parser chunk")
        chunks.append({"page": chunk["page"], "text": chunk["text"]})
    if sum(len(c["text"]) for c in chunks) > 400000:
        raise RuntimeError("PDF parser response exceeded text bound")
    return {"pages": payload["pages"], "chunks": chunks}


def ocr_result(service, job_id):
    args = {"JobId": job_id, "MaxResults": 1000}
    pages = {}
    total = 0
    while True:
        result = service.client("textract").get_document_text_detection(**args)
        if result["JobStatus"] == "IN_PROGRESS":
            return None
        if result["JobStatus"] != "SUCCEEDED":
            raise Problem(422, "ocr_failed")
        for block in result.get("Blocks", []):
            if block.get("BlockType") == "LINE":
                value = block.get("Text", "")
                total += len(value)
                if total > 300_000:
                    raise Problem(422, "pdf_text_limit")
                pages.setdefault(int(block.get("Page", 1)), []).append(value)
        if not result.get("NextToken"):
            break
        args["NextToken"] = result["NextToken"]
    chunks = []
    for number, lines in sorted(pages.items()):
        value = "\n".join(lines)
        chunks.extend({"page": number, "text": value[start:start + 1400]} for start in range(0, len(value), 1200))
    if not chunks:
        raise Problem(422, "ocr_no_text")
    return {"pages": int(result.get("DocumentMetadata", {}).get("Pages", len(pages))), "chunks": chunks, "extraction_method": "textract"}


def dispatch(service, event):
    failures = []
    decode = TypeDeserializer().deserialize
    for record in event.get("Records", []):
        sequence = record.get("dynamodb", {}).get("SequenceNumber")
        try:
            if record.get("eventName") not in ("INSERT", "MODIFY"):
                continue
            new = {k: decode(v) for k, v in record["dynamodb"].get("NewImage", {}).items()}
            old = {k: decode(v) for k, v in record["dynamodb"].get("OldImage", {}).items()}
            legacy_reissued = new.get("legacy_retry_reissued") and not old.get("legacy_retry_reissued")
            if (new.get("status") not in ("pending", "ocr_pending", "deleting", outputs.STATE) or not new.get("dispatch_id")
                    or (old.get("dispatch_id") == new["dispatch_id"] and not legacy_reissued)):
                continue
            import os
            queue = os.environ.get("DOCUMENT_QUEUE_URL")
            if not queue:
                raise RuntimeError("Queue not configured")
            message = {"doc_id": new["doc_id"], "dispatch_id": new["dispatch_id"]}
            if new["status"] == outputs.STATE:
                message["cleanup"] = True
            service.client("sqs").send_message(QueueUrl=queue, MessageBody=json.dumps(message), DelaySeconds=60 if new.get("record_type") == "account_deletion" else 0)
        except Exception:
            log.error("document_dispatch_failed")
            if not sequence:
                raise
            failures.append({"itemIdentifier": sequence})
    return {"batchItemFailures": failures}


def purge_files(service, doc_id):
    s3 = service.client("s3")
    doc = service.docs.get_item(Key={"doc_id": doc_id}, ConsistentRead=True).get("Item", {})
    protected = outputs.protected_keys(doc)
    for prefix in (f"quarantine/{doc_id}/", f"uploads/{doc_id}/", f"documents/{doc_id}/"):
        for page in s3.get_paginator("list_object_versions").paginate(Bucket=service.bucket, Prefix=prefix):
            objects = [{"Key": entry["Key"], "VersionId": entry["VersionId"]} for field in ("Versions", "DeleteMarkers") for entry in page.get(field, []) if entry["Key"] not in protected]
            for start in range(0, len(objects), 1000):
                result = s3.delete_objects(Bucket=service.bucket, Delete={"Objects": objects[start:start + 1000], "Quiet": True})
                if result.get("Errors"):
                    raise RuntimeError("Some object versions could not be deleted")


def owns_processing_lease(service, doc_id, job):
    current = service.docs.get_item(Key={"doc_id": doc_id}, ConsistentRead=True).get("Item", {})
    return (current.get("status") == "processing" and current.get("job_id") == job
            and current.get("lease_until", 0) > int(time.time()))


def discard_uncommitted_outputs(service, doc_id, versions):
    current = service.docs.get_item(Key={"doc_id": doc_id}, ConsistentRead=True).get("Item", {})
    status = current.get("status")
    if status == "deleted":
        # Deleted documents cannot acquire another writer or reuse their prefix.
        purge_files(service, doc_id)
        return status
    committed = {(current.get(prefix + "_key"), current.get(prefix + "_version")) for prefix in ("source", "extraction")}
    s3 = service.client("s3")
    for key, version in versions:
        if version and (key, version) not in committed:
            s3.delete_object(Bucket=service.bucket, Key=key, VersionId=version)
    return status


def fail_exhausted_delivery(service, doc, clock):
    values = {":failed": "failed", ":error": "processing_retry_limit", ":now": now(),
              ":pending": "pending", ":processing": "processing", ":clock": clock, ":max": MAX_ATTEMPTS}
    dispatch = doc.get("dispatch_id")
    condition = "attribute_not_exists(dispatch_id)"
    if dispatch is not None:
        condition = "dispatch_id=:dispatch"
        values[":dispatch"] = dispatch
    condition += (" AND attempts>=:max AND (#s=:pending OR (#s=:processing AND "
                  "(attribute_not_exists(lease_until) OR lease_until<=:clock)))")
    try:
        service.docs.update_item(
            Key={"doc_id": doc["doc_id"]},
            UpdateExpression="SET #s=:failed, updated_at=:now, error_code=:error REMOVE lease_until, job_id",
            ConditionExpression=condition,
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues=values,
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        current = service.docs.get_item(Key={"doc_id": doc["doc_id"]}, ConsistentRead=True).get("Item", {})
        if not (current.get("dispatch_id") == dispatch and current.get("status") == "failed"
                and current.get("error_code") == "processing_retry_limit"):
            return
    raise RuntimeError("Document processing attempts exhausted")


def process(service, doc_id, dispatch_id=None, message_id=None, *, cleanup=False):
    doc = service.docs.get_item(Key={"doc_id": doc_id}, ConsistentRead=True).get("Item")
    if not doc:
        raise ValueError("Document does not exist")
    if cleanup:
        if doc.get("status") == outputs.STATE:
            outputs.reconcile(service, doc, dispatch_id)
        return
    if doc.get("status") == outputs.STATE:
        return
    if doc.get("status") == "deleted" and doc.get("record_type") != "account_deletion":
        # A stale work delivery can be retrying cleanup after a late or ambiguous S3 PUT.
        if dispatch_id is None or doc.get("dispatch_id") != dispatch_id:
            purge_files(service, doc_id)
        return
    if doc.get("record_type") == "account_deletion":
        if doc.get("status") == "deleting":
            resume_account_deletion(service, doc)
        return
    if dispatch_id is not None and doc.get("dispatch_id") != dispatch_id:
        if doc.get("status") == "deleting" and doc.get("record_type") != "account_deletion":
            # Keep an ambiguous PUT's owning delivery alive until it can sweep the tombstone.
            purge_files(service, doc_id)
            if message_id is not None and doc.get("ambiguous_cleanup_message_id") == message_id:
                raise RuntimeError("Document deletion has not yet committed")
        return
    exhausted = doc.get("status") == "failed" and doc.get("error_code") == "processing_retry_limit"
    if not exhausted and doc.get("status") not in ("pending", "ocr_pending", "processing", "deleting"):
        return
    if doc["status"] == "deleting":
        purge_files(service, doc_id)
        release_claim(service, doc)
        try:
            scrub = ("s3_key, s3_version, source_key, source_version, extraction_key, extraction_version, filename, "
                     "title, error_code, ingestion_key, content_sha256, duplicate_of, keep_separate, textract_job_id, "
                     "ocr_started_at, job_id, lease_until, delivery_message_id, ambiguous_cleanup_message_id, "
                     "retry_wait_started_at, legacy_retry_reissued")
            condition = "#s=:deleting AND owner_id=:owner"
            values = {":deleting": "deleting", ":owner": doc["owner_id"], ":now": now()}
            legacy = outputs.legacy_intents(doc)
            if doc.get("output_intents") or legacy:
                # Keep only opaque output identities and scheduling data. The GSI excludes owner-free rows
                # from document listings and the tombstone is ineligible for DynamoDB TTL.
                update = ("SET #s=:cleanup, record_type=:cleanup, updated_at=:now, "
                          "storage_cleanup_group=:group")
                values.update({":cleanup": outputs.STATE, ":group": outputs.cleanup_group(doc["owner_id"])})
                if legacy:
                    update += ", output_intents=:legacy"
                    values[":legacy"] = legacy
                scrub += ", dispatch_id"
                scrub += (", expires_at, owner_id, created_at, submitted_at, page_count, chunk_count, size_bytes, "
                          "attempts, require_version, submit_expires_at")
            else:
                update = "SET #s=:deleted, updated_at=:now, expires_at=:ttl"
                values.update({":deleted": "deleted", ":ttl": int(time.time()) + 30 * 86400})
                scrub += ", output_intents"
            service.docs.update_item(
                Key={"doc_id": doc_id}, UpdateExpression=update + " REMOVE " + scrub,
                ConditionExpression=condition, ExpressionAttributeNames={"#s": "status"}, ExpressionAttributeValues=values,
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise
        return
    account = service.table("USAGE_TABLE_NAME").get_item(Key={"pk": f"account#{doc['owner_id']}"}, ConsistentRead=True).get("Item", {})
    if account.get("state") == "deleting":
        # The account deletion job owns this cleanup.
        return
    previous_delivery = doc.get("delivery_message_id")
    if message_id is not None and previous_delivery is not None and previous_delivery != message_id:
        return  # A second physical message from a stream replay is not the failing SQS delivery.
    if exhausted:
        # Preserve the failure signal for native SQS redrive without running the job again.
        raise RuntimeError("Document processing attempts exhausted")
    job = uuid4().hex
    clock = int(time.time())
    if int(doc.get("attempts", 0)) >= MAX_ATTEMPTS and (
        doc["status"] == "pending"
        or (doc["status"] == "processing" and doc.get("lease_until", 0) <= clock)
    ):
        fail_exhausted_delivery(service, doc, clock)
        return
    try:
        condition = "(#s=:pending OR #s=:ocr OR (#s=:processing AND (attribute_not_exists(lease_until) OR lease_until<=:clock))) AND (attribute_not_exists(attempts) OR attempts<:max)"
        values = {":processing": "processing", ":pending": "pending", ":ocr": "ocr_pending",
                  ":lease": clock + 150, ":clock": clock, ":job": job, ":now": now(), ":one": 1,
                  ":max": MAX_ATTEMPTS, ":empty": outputs.legacy_intents(doc)}
        if dispatch_id is not None:
            condition += " AND dispatch_id=:dispatch"
            values[":dispatch"] = dispatch_id
        if "output_intents" not in doc:
            # An old Worker may begin a PUT after our read but before this first map initialization.
            if "attempts" in doc:
                condition += " AND (attribute_exists(output_intents) OR attempts=:previous_attempts)"
                values[":previous_attempts"] = doc["attempts"]
            else:
                condition += " AND (attribute_exists(output_intents) OR attribute_not_exists(attempts))"
        update = ("SET #s=:processing, lease_until=:lease, job_id=:job, updated_at=:now, "
                  "output_intents=if_not_exists(output_intents,:empty)")
        if message_id is not None:
            condition += " AND (attribute_not_exists(delivery_message_id) OR delivery_message_id=:delivery)"
            values[":delivery"] = message_id
            update += ", delivery_message_id=:delivery"
        doc = service.docs.update_item(Key={"doc_id": doc_id},
                                       UpdateExpression=update + " REMOVE retry_wait_started_at ADD attempts :one",
                                       ConditionExpression=condition, ExpressionAttributeNames={"#s": "status"},
                                       ExpressionAttributeValues=values, ReturnValues="ALL_NEW")["Attributes"]
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        current = service.docs.get_item(Key={"doc_id": doc_id}, ConsistentRead=True).get("Item", {})
        if current.get("dispatch_id") == doc.get("dispatch_id"):
            if ("output_intents" not in doc and "output_intents" not in current
                    and current.get("status") in ("pending", "processing", "ocr_pending")
                    and current.get("attempts") != doc.get("attempts")):
                raise RuntimeError("Retry with a fresh legacy processing snapshot") from None
            previous_delivery = current.get("delivery_message_id")
            if (current.get("status") == "failed" and previous_delivery in (None, message_id)
                    and current.get("error_code") == "processing_retry_limit"):
                raise RuntimeError("Document processing attempts exhausted") from None
            waiting_for_retry = current.get("status") == "pending"
            has_lease = current.get("status") == "processing" and current.get("lease_until", 0) > clock
            if message_id is not None and previous_delivery == message_id and (waiting_for_retry or has_lease):
                # A concurrent delivery of the owning message must stay available if its worker fails.
                raise RuntimeError("Document delivery already holds an active lease") from None
        return
    versions = []
    put_pending = False
    try:
        if not doc.get("s3_version") or doc.get("s3_key") != f"quarantine/{doc_id}/document":
            raise Problem(422, "invalid_upload_session")
        s3 = service.client("s3")
        original = s3.get_object(Bucket=service.bucket, Key=doc["s3_key"], VersionId=doc["s3_version"])
        try:
            raw = original["Body"].read(MAX_BYTES + 1)
        finally:
            original["Body"].close()
        if not 0 < len(raw) <= MAX_BYTES:
            raise Problem(422, "pdf_size_limit")
        if doc.get("content_sha256") and hashlib.sha256(raw).hexdigest() != doc["content_sha256"]:
            raise Problem(422, "pdf_integrity_mismatch")
        if doc.get("textract_job_id"):
            parsed = ocr_result(service, doc["textract_job_id"])
            if parsed is None:
                service.docs.update_item(Key={"doc_id": doc_id}, UpdateExpression="SET #s=:ocr, updated_at=:now, attempts=:zero REMOVE lease_until, job_id, dispatch_id, delivery_message_id, legacy_retry_reissued", ConditionExpression="job_id=:job", ExpressionAttributeNames={"#s": "status"}, ExpressionAttributeValues={":ocr": "ocr_pending", ":now": now(), ":zero": 0, ":job": job})
                return
        else:
            parsed = parse_document(service, doc, raw)
            if not parsed["chunks"]:
                if os.environ.get("TEXTRACT_OCR_ENABLED") == "false":
                    raise Problem(422, "ocr_disabled")
                if parsed["pages"] > 10:
                    raise Problem(422, "ocr_page_limit")
                if not owns_processing_lease(service, doc_id, job):
                    return
                token = hashlib.sha256((doc_id + doc["s3_version"]).encode()).hexdigest()
                started = service.client("textract").start_document_text_detection(DocumentLocation={"S3Object": {"Bucket": service.bucket, "Name": doc["s3_key"], "Version": doc["s3_version"]}}, ClientRequestToken=token)
                service.docs.update_item(Key={"doc_id": doc_id}, UpdateExpression="SET #s=:ocr, updated_at=:now, textract_job_id=:tid, ocr_started_at=:now, attempts=:zero REMOVE lease_until, job_id, dispatch_id, delivery_message_id, legacy_retry_reissued", ConditionExpression="job_id=:job", ExpressionAttributeNames={"#s": "status"}, ExpressionAttributeValues={":ocr": "ocr_pending", ":now": now(), ":tid": started["JobId"], ":zero": 0, ":job": job})
                return
        if not owns_processing_lease(service, doc_id, job):
            return
        # Seal the selected version. The conditional commit below still fences races between services.
        put_pending = True
        source_key, source_version = outputs.put(service, doc, job, "source", raw, "application/pdf")
        put_pending = False
        versions.append((source_key, source_version))
        put_pending = True
        extraction_key, extraction_version = outputs.put(
            service, doc, job, "extraction", json.dumps(parsed, ensure_ascii=False).encode(), "application/json",
        )
        put_pending = False
        versions.append((extraction_key, extraction_version))
        service.docs.update_item(
            Key={"doc_id": doc_id},
            UpdateExpression=("SET #s=:processed, updated_at=:now, source_key=:source, source_version=:sv, "
                              "extraction_key=:extraction, extraction_version=:ev, page_count=:pages, chunk_count=:chunks "
                              "REMOVE lease_until, job_id, error_code, output_intents.#source, output_intents.#extract"),
            ConditionExpression="#s=:processing AND job_id=:job AND owner_id=:owner AND lease_until>:clock",
            ExpressionAttributeNames={"#s": "status", "#source": f"{job}_source", "#extract": f"{job}_extraction"},
            ExpressionAttributeValues={":processed": "processed", ":processing": "processing", ":job": job,
                                       ":owner": doc["owner_id"], ":clock": int(time.time()),
                                       ":now": now(), ":source": source_key, ":sv": source_version, ":extraction": extraction_key,
                                       ":ev": extraction_version, ":pages": parsed["pages"], ":chunks": len(parsed["chunks"])},
        )
    except Exception as exc:
        terminal = isinstance(exc, Problem) or int(doc["attempts"]) >= MAX_ATTEMPTS
        code = exc.message if isinstance(exc, Problem) else ("processing_retry_limit" if terminal else "processing_temporarily_unavailable")
        update = "SET #s=:state, updated_at=:now, error_code=:error"
        values = {":state": "failed" if terminal else "pending", ":now": now(), ":error": code, ":job": job}
        if put_pending and message_id is not None:
            update += ", ambiguous_cleanup_message_id=:delivery"
            values[":delivery"] = message_id
        try:
            service.docs.update_item(
                Key={"doc_id": doc_id}, UpdateExpression=update + " REMOVE lease_until, job_id",
                ConditionExpression="job_id=:job", ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues=values,
            )
        except ClientError as update_error:
            if update_error.response["Error"]["Code"] == "ConditionalCheckFailedException":
                if versions or put_pending:
                    status = discard_uncommitted_outputs(service, doc_id, versions)
                    if put_pending and status in ("deleting", "deleted", outputs.STATE):
                        # A PUT without a receipt can complete after the delete worker's sweep.
                        if message_id is not None:
                            try:
                                service.docs.update_item(
                                    Key={"doc_id": doc_id},
                                    UpdateExpression="SET ambiguous_cleanup_message_id=:delivery",
                                    ConditionExpression="#s IN (:deleting,:deleted)",
                                    ExpressionAttributeNames={"#s": "status"},
                                    ExpressionAttributeValues={":delivery": message_id, ":deleting": "deleting", ":deleted": "deleted"},
                                )
                            except ClientError as cleanup_error:
                                if cleanup_error.response["Error"]["Code"] != "ConditionalCheckFailedException":
                                    raise
                        raise exc from None
                return
            raise
        if not isinstance(exc, Problem):
            raise


def batch(service, event):
    failures = []
    for record in event.get("Records", []):
        try:
            data = json.loads(record.get("body", "{}"))
            if not isinstance(data, dict) or not isinstance(data.get("doc_id"), str) or not data["doc_id"]:
                raise ValueError("Missing doc_id")
            dispatch_id = data.get("dispatch_id")
            if dispatch_id is not None and (not isinstance(dispatch_id, str) or not dispatch_id):
                raise ValueError("Invalid dispatch")
            cleanup = data.get("cleanup", False)
            if type(cleanup) is not bool or (cleanup and dispatch_id is None):
                raise ValueError("Invalid output cleanup delivery")
            process(service, data["doc_id"], dispatch_id, record.get("messageId"), cleanup=cleanup)
        except Exception:
            log.error("document_worker_failed")
            if not record.get("messageId"):
                raise
            failures.append({"itemIdentifier": record["messageId"]})
    return {"batchItemFailures": failures}


def resume_account_deletion(service, job):
    """A delayed delivery may resume the current account job under its own lease."""
    claim = uuid4().hex
    clock = int(time.time())
    try:
        current = service.docs.update_item(
            Key={"doc_id": job["doc_id"]}, UpdateExpression="SET account_claim=:claim, account_lease_until=:lease",
            ConditionExpression=("#s=:deleting AND owner_id=:owner AND record_type=:account_job "
                                 "AND (attribute_not_exists(account_lease_until) OR account_lease_until<=:clock)"),
            ExpressionAttributeNames={"#s": "status"}, ExpressionAttributeValues={
                ":deleting": "deleting", ":owner": job["owner_id"], ":account_job": "account_deletion",
                ":claim": claim, ":lease": clock + outputs.LEASE_SECONDS, ":clock": clock,
            }, ReturnValues="ALL_NEW",
        )["Attributes"]
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        return
    try:
        delete_account(service, current)
    finally:
        try:
            service.docs.update_item(
                Key={"doc_id": job["doc_id"]}, UpdateExpression="REMOVE account_claim, account_lease_until",
                ConditionExpression="account_claim=:claim",
                ExpressionAttributeValues={":claim": claim},
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise


def account_checkpoint(service, job, expression, values):
    service.docs.update_item(
        Key={"doc_id": job["doc_id"]}, UpdateExpression=expression,
        ConditionExpression=("#s=:deleting AND owner_id=:owner AND record_type=:account_job "
                             "AND account_claim=:claim AND account_lease_until>:clock"),
        ExpressionAttributeNames={"#s": "status"},
        ExpressionAttributeValues={":deleting": "deleting", ":owner": job["owner_id"],
                                   ":account_job": "account_deletion", ":claim": job["account_claim"],
                                   ":clock": int(time.time()), **values},
    )


def verify_account_erasure(service, job):
    """Account credentials are revoked. Only terminal storage evidence closes the job."""
    args = {"ConsistentRead": True, "Limit": 100,
            "FilterExpression": Attr("status").eq(outputs.STATE)
            & Attr("storage_cleanup_group").eq(outputs.cleanup_group(job["owner_id"]))}
    if pointer := job.get("account_verify_cursor"):
        args["ExclusiveStartKey"] = pointer
    result = service.docs.scan(**args)
    if result.get("Items"):
        account_checkpoint(service, job, "SET updated_at=:at REMOVE account_verify_cursor", {":at": now()})
    elif pointer := result.get("LastEvaluatedKey"):
        account_checkpoint(service, job, "SET updated_at=:at, account_verify_cursor=:pointer, dispatch_id=:next",
                           {":at": now(), ":pointer": pointer, ":next": uuid4().hex})
    else:
        account_checkpoint(service, job, ("SET #s=:deleted, updated_at=:at, expires_at=:ttl "
                                          "REMOVE account_verify_cursor, identity_deleted"),
                           {":deleted": "deleted", ":at": now(), ":ttl": int(time.time()) + 30 * 86400})


def delete_account(service, job):
    if job.get("identity_deleted"):
        verify_account_erasure(service, job)
        return
    if not os.environ.get("USER_POOL_ID"):
        raise RuntimeError("User pool not configured")
    owner = job["owner_id"]
    args = {"ConsistentRead": True, "FilterExpression": Attr("owner_id").eq(owner), "Limit": 25}
    if pointer := job.get("account_delete_cursor"):
        args["ExclusiveStartKey"] = pointer
    result = service.docs.scan(**args)
    for doc in result.get("Items", []):
        if doc["doc_id"] == job["doc_id"] or doc.get("status") == "deleted" or doc.get("record_type") == CLAIM:
            continue
        if doc.get("status") == "processing" and int(doc.get("lease_until", 0)) > int(time.time()):
            raise RuntimeError("Wait for the document worker lease to expire")
        service.docs.update_item(
            Key={"doc_id": doc["doc_id"]}, UpdateExpression="SET #s=:deleting REMOVE lease_until, job_id, dispatch_id, delivery_message_id",
            ConditionExpression=("owner_id=:owner AND #s<>:deleted AND "
                                 "(#s<>:processing OR attribute_not_exists(lease_until) OR lease_until<=:clock)"),
            ExpressionAttributeNames={"#s": "status"}, ExpressionAttributeValues={
                ":owner": owner, ":deleting": "deleting", ":deleted": "deleted",
                ":processing": "processing", ":clock": int(time.time()),
            },
        )
        process(service, doc["doc_id"])
    if pointer := result.get("LastEvaluatedKey"):
        account_checkpoint(service, job, "SET updated_at=:at, account_delete_cursor=:pointer, dispatch_id=:next",
                           {":at": now(), ":pointer": pointer, ":next": uuid4().hex})
        return
    history = service.table("HISTORY_TABLE_NAME")
    args = {"KeyConditionExpression": Key("owner_id").eq(owner), "ConsistentRead": True}
    while True:
        result = history.query(**args)
        with history.batch_writer() as batch_writer:
            for item in result.get("Items", []):
                batch_writer.delete_item(Key={"owner_id": owner, "conversation_id": item["conversation_id"]})
        if not result.get("LastEvaluatedKey"):
            break
        args["ExclusiveStartKey"] = result["LastEvaluatedKey"]
    if os.environ.get("SUPPORT_TABLE_NAME"):
        support = service.table("SUPPORT_TABLE_NAME")
        args = {"KeyConditionExpression": Key("owner_id").eq(owner), "ConsistentRead": True, "Limit": 50}
        while True:
            result = support.query(**args)
            with support.batch_writer() as batch_writer:
                for item in result.get("Items", []):
                    batch_writer.delete_item(Key={"owner_id": owner, "ticket_id": item["ticket_id"]})
            if not result.get("LastEvaluatedKey"):
                break
            args["ExclusiveStartKey"] = result["LastEvaluatedKey"]
    try:
        service.client("cognito-idp").admin_delete_user(UserPoolId=os.environ["USER_POOL_ID"], Username=job["username"])
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "UserNotFoundException":
            raise
    account_checkpoint(service, job, ("SET updated_at=:at, identity_deleted=:yes "
                                      "REMOVE username, account_delete_cursor, expires_at"),
                       {":at": now(), ":yes": True})
    verify_account_erasure(service, job)


def recover(service, event):
    """Scheduled backstop for stream failures, queue failures and Lambda timeouts."""
    current_time = datetime.now(timezone.utc)
    threshold = (current_time - timedelta(minutes=10)).isoformat()
    redelivery_cutoff = (current_time - MAX_REDELIVERY_WAIT).isoformat()
    clock = int(time.time())
    updated = 0
    for status in ("pending", "processing", "ocr_pending", "deleting"):
        cutoff = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat() if status == "ocr_pending" else threshold
        result = service.docs.query(IndexName="StatusUpdatedAt", KeyConditionExpression=Key("status").eq(status) & Key("updated_at").lt(cutoff), Limit=100)
        for doc in result.get("Items", []):
            ocr_expired = status == "ocr_pending" and doc.get("ocr_started_at", now()) < (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
            dispatch = doc.get("dispatch_id")
            attempts = int(doc.get("attempts", 0))
            reuse_dispatch = bool(dispatch and status in ("processing", "pending") and attempts > 0)
            waiting_since = doc.get("retry_wait_started_at", doc["updated_at"])
            redelivery_expired = reuse_dispatch and waiting_since < redelivery_cutoff
            legacy_reissue = (redelivery_expired and attempts < MAX_ATTEMPTS and not doc.get("delivery_message_id")
                              and not doc.get("legacy_retry_reissued"))
            failed = (ocr_expired or (redelivery_expired and not legacy_reissue)
                      or (status not in ("deleting", "ocr_pending") and attempts >= MAX_ATTEMPTS))
            next_state = "failed" if failed else (status if status in ("deleting", "ocr_pending") else "pending")
            try:
                # An attempted delivery already reached SQS. Keep its generation so native redrive
                # can count the original message, even when Recovery observes a hard timeout first.
                condition = ("#s=:previous AND updated_at=:old AND "
                             "(#s<>:processing OR attribute_not_exists(lease_until) OR lease_until<=:clock) "
                             "AND (attribute_not_exists(account_lease_until) OR account_lease_until<=:clock)")
                values = {":next": next_state, ":now": now(), ":dispatch": dispatch if reuse_dispatch else uuid4().hex,
                          ":error": "processing_retry_limit" if failed else "recovering_stalled_job",
                          ":previous": status, ":old": doc["updated_at"], ":processing": "processing", ":clock": clock}
                if dispatch is None:
                    condition += " AND attribute_not_exists(dispatch_id)"
                else:
                    condition += " AND dispatch_id=:old_dispatch"
                    values[":old_dispatch"] = dispatch
                update = "SET #s=:next, updated_at=:now, dispatch_id=:dispatch, error_code=:error"
                remove = " REMOVE lease_until, job_id, retry_wait_started_at"
                if reuse_dispatch and not failed:
                    update += ", retry_wait_started_at=:waiting"
                    values[":waiting"] = waiting_since
                    remove = " REMOVE lease_until, job_id"
                    if legacy_reissue:
                        update += ", legacy_retry_reissued=:reissued"
                        values[":reissued"] = True
                        values[":waiting"] = values[":now"]
                service.docs.update_item(
                    Key={"doc_id": doc["doc_id"]},
                    UpdateExpression=update + remove,
                    ConditionExpression=condition,
                    ExpressionAttributeNames={"#s": "status"},
                    ExpressionAttributeValues=values,
                )
                updated += 1
            except ClientError as exc:
                if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
                    raise
    return {"recovered": updated + outputs.recover(service)}
