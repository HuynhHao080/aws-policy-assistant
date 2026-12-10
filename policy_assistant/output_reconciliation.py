"""Write-ahead S3 output intents and deleted-document reconciliation."""
import hashlib
import re
import time
from datetime import datetime, timedelta, timezone
from threading import get_ident
from uuid import uuid4

from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError, NoCredentialsError, ParamValidationError, PartialCredentialsError

STATE = "output_cleanup"
LEASE_SECONDS = 150
DISPATCH_WAIT = 240
MAX_PAGE = 50
MAX_OPERATIONS = 12
PAGE_OPERATIONS_PER_RUN = 2
MAX_BACKOFF = 3600
FILENAMES = {"source": "source.pdf", "extraction": "extraction.json"}
# Explicit rejection from the service, with only one possible wire submission.
REJECTED_PUT = {(400, "InvalidRequest"), (400, "InvalidArgument"), (400, "BadDigest"),
                (403, "AccessDenied"), (404, "NoSuchBucket")}


def output_key(doc_id, operation):
    if not re.fullmatch(r"doc-[a-f0-9]{32}", doc_id):
        raise ValueError("Invalid output document ID")
    job, separator, kind = operation.partition("_")
    if not separator or kind not in FILENAMES:
        raise ValueError("Invalid output operation ID")
    if job == "legacy":
        return f"documents/{doc_id}/{FILENAMES[kind]}"
    if not re.fullmatch(r"[a-f0-9]{32}", job):
        raise ValueError("Invalid output operation ID")
    return f"documents/{doc_id}/{job}/{FILENAMES[kind]}"


def cleanup_group(owner):
    return hashlib.sha256(("storage-cleanup:" + owner).encode()).hexdigest()


def legacy_intents(doc):
    # Before write-ahead tracking, even a successful receipt could follow an ambiguous SDK retry.
    if ("output_intents" in doc or not (doc.get("ambiguous_cleanup_message_id") or doc.get("attempts")
            or doc.get("source_key") or doc.get("extraction_key") or doc.get("status") == "processing")):
        return {}
    return {f"legacy_{kind}": {"generation": "legacy", "seen": False} for kind in FILENAMES}


def protected_keys(doc):
    return {output_key(doc["doc_id"], operation) for operation, intent in doc.get("output_intents", {}).items()
            if not intent.get("seen")}


def change_intent(service, doc_id, operation, intent, *, observed):
    """Record remote evidence without requiring the original lease to still be active."""
    values = {":source_generation": intent["generation"], ":unseen": False}
    expression = "REMOVE output_intents.#op"
    if observed:
        values[":yes"] = True
        expression = "SET output_intents.#op.#seen=:yes"
    try:
        service.docs.update_item(
            Key={"doc_id": doc_id}, UpdateExpression=expression,
            ConditionExpression="output_intents.#op.#generation=:source_generation AND output_intents.#op.#seen=:unseen",
            ExpressionAttributeNames={"#op": operation, "#generation": "generation", "#seen": "seen"}, ExpressionAttributeValues=values,
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        # A reconciler may already have observed or removed the exact operation.


def put(service, doc, job, kind, body, content_type):
    operation = f"{job}_{kind}"
    key = output_key(doc["doc_id"], operation)
    intent = {"generation": doc.get("dispatch_id", ""), "seen": False, "phase": "reserved"}
    values = {":owner": doc["owner_id"], ":job": job, ":processing": "processing", ":clock": int(time.time())}
    fence = "#s=:processing AND job_id=:job AND owner_id=:owner AND lease_until>:clock"
    if "dispatch_id" in doc:
        fence += " AND dispatch_id=:generation"
        values[":generation"] = doc["dispatch_id"]
    else:
        fence += " AND attribute_not_exists(dispatch_id)"
    # The map is initialized in the same conditional write that claims the processing lease.
    service.docs.update_item(
        Key={"doc_id": doc["doc_id"]}, UpdateExpression="SET output_intents.#op=:intent",
        ConditionExpression=fence + " AND attribute_not_exists(output_intents.#op) AND size(output_intents)<:max_intents",
        ExpressionAttributeNames={"#s": "status", "#op": operation},
        ExpressionAttributeValues={**values, ":intent": intent, ":max_intents": MAX_OPERATIONS},
    )

    client = service.client("s3-output")
    service.docs.update_item(
        Key={"doc_id": doc["doc_id"]}, UpdateExpression="SET output_intents.#op.#phase=:armed",
        ConditionExpression=fence + " AND output_intents.#op.#phase=:reserved",
        ExpressionAttributeNames={"#s": "status", "#op": operation, "#phase": "phase"},
        ExpressionAttributeValues={**values, ":clock": int(time.time()), ":reserved": "reserved", ":armed": "armed"},
    )
    event = "before-send.s3.PutObject"
    calls = 0
    request_thread = get_ident()

    def one_send(**kwargs):
        nonlocal calls
        if get_ident() != request_thread:
            return
        calls += 1
        if calls > 1:
            raise RuntimeError("Repeated output PUT transmission blocked")

    # Guard service-specific redirects as well as disabling SDK retries on this client.
    client.meta.events.register_first(event, one_send, unique_id=operation)
    try:
        response = client.put_object(Bucket=service.bucket, Key=key, Body=body, ContentType=content_type,
                                     ServerSideEncryption="AES256", IfNoneMatch="*")
    except (NoCredentialsError, ParamValidationError, PartialCredentialsError):
        if calls == 0:
            change_intent(service, doc["doc_id"], operation, intent, observed=False)
        raise
    except ClientError as exc:
        kind = exc.response.get("Error", {}).get("Code")
        status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
        if calls <= 1 and exc.operation_name == "PutObject" and (status, kind) in REJECTED_PUT:
            change_intent(service, doc["doc_id"], operation, intent, observed=False)
        raise
    finally:
        client.meta.events.unregister(event, unique_id=operation)

    version = response.get("VersionId")
    if not isinstance(version, str) or version in ("", "null"):
        raise RuntimeError("A versioned output receipt is required")
    change_intent(service, doc["doc_id"], operation, intent, observed=True)
    return key, version


def stamp(seconds=0):
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()


def claimed_state(doc, claim, operation=None, *, update, values=None):
    """Build a fenced update for operations on deleted, owner-free metadata."""
    condition = ("#s=:cleanup AND record_type=:cleanup AND cleanup_claim=:claim "
                 "AND dispatch_id=:generation AND cleanup_lease_until>:clock")
    names = {"#s": "status"}
    values = {":cleanup": STATE, ":claim": claim, ":generation": doc["dispatch_id"],
              ":clock": int(time.time()), **(values or {})}
    if operation is not None:
        names["#op"] = operation
        condition += " AND attribute_exists(output_intents.#op)"
    for attribute in ("page", "seen"):
        token = ".#op." + attribute
        if token in update:
            names["#" + attribute] = attribute
            update = update.replace(token, ".#op.#" + attribute)
    return dict(Key={"doc_id": doc["doc_id"]}, UpdateExpression=update,
                ConditionExpression=condition, ExpressionAttributeNames=names, ExpressionAttributeValues=values)


def delete_page(service, doc, claim, operation, versions):
    if (not isinstance(versions, list) or not versions or len(versions) > MAX_PAGE
            or any(not isinstance(version, str) or not version for version in versions)):
        raise ValueError("Invalid output cleanup checkpoint")
    key = output_key(doc["doc_id"], operation)
    if doc["cleanup_lease_until"] <= int(time.time()):
        raise RuntimeError("Output cleanup lease expired")
    response = service.client("s3-reconcile").delete_objects(Bucket=service.bucket, Delete={
        "Objects": [{"Key": key, "VersionId": version} for version in versions], "Quiet": True,
    })
    if response.get("Errors"):
        raise RuntimeError("Some output versions could not be deleted")
    # Restart from the head after a destructive page; the saved S3 marker could be gone.
    service.docs.update_item(**claimed_state(
        doc, claim, operation, update="REMOVE output_intents.#op.page",
    ))


def sweep_operation(service, doc, claim, operation, intent):
    """Process one page. Save positive write evidence before any version can disappear."""
    key = output_key(doc["doc_id"], operation)
    if not isinstance(intent.get("generation"), str):
        raise ValueError("Invalid output operation generation")
    if intent.get("phase") == "reserved":
        # Deletion fenced the source worker before it could arm a send.
        service.docs.update_item(**claimed_state(doc, claim, operation, update="REMOVE output_intents.#op"))
        return True
    client = service.client("s3-reconcile")
    if checkpoint := intent.get("page"):
        delete_page(service, doc, claim, operation, checkpoint)
        return True

    # S3 sorts version listings by key. The exact key sorts before any suffix.
    # Consume the head durably instead of advancing a marker that deletion invalidates.
    page = client.list_object_versions(Bucket=service.bucket, Prefix=key, MaxKeys=MAX_PAGE)
    entries = [item for field in ("Versions", "DeleteMarkers") for item in page.get(field, [])]
    versions = [item["VersionId"] for item in entries if item["Key"] == key]
    observed = any(item["Key"] == key and item["VersionId"] != "null" for item in page.get("Versions", []))
    if versions:
        update = "SET output_intents.#op.page=:page"
        values = {":page": versions}
        if observed and not operation.startswith("legacy_"):
            update += ", output_intents.#op.seen=:yes"
            values[":yes"] = True
        service.docs.update_item(**claimed_state(doc, claim, operation, update=update, values=values))
        delete_page(service, doc, claim, operation, versions)
        return True
    if page.get("IsTruncated") and not any(entry["Key"].startswith(key) and entry["Key"] > key for entry in entries):
        raise RuntimeError("Output listing does not establish the end of the exact key")
    if intent.get("seen"):
        service.docs.update_item(**claimed_state(doc, claim, operation, update="REMOVE output_intents.#op"))
        return True
    return False


def reconcile(service, doc, dispatch_id):
    # Any delayed cleanup wakeup can claim pending work for the same tombstone.
    if not dispatch_id or not doc.get("dispatch_id") or doc.get("record_type") != STATE:
        return
    if doc.get("owner_id") or not re.fullmatch(r"doc-[a-f0-9]{32}", doc["doc_id"]):
        raise ValueError("Invalid output cleanup tombstone")
    claim = uuid4().hex
    now = int(time.time())
    try:
        current = service.docs.update_item(
            Key={"doc_id": doc["doc_id"]}, UpdateExpression="SET cleanup_claim=:claim, cleanup_lease_until=:lease",
            ConditionExpression=("#s=:cleanup AND record_type=:cleanup AND dispatch_id=:generation "
                                 "AND attribute_not_exists(owner_id) "
                                 "AND (attribute_not_exists(cleanup_lease_until) OR cleanup_lease_until<=:now)"),
            ExpressionAttributeNames={"#s": "status"}, ExpressionAttributeValues={
                ":cleanup": STATE, ":generation": doc["dispatch_id"], ":claim": claim,
                ":lease": now + LEASE_SECONDS, ":now": now,
            }, ReturnValues="ALL_NEW",
        )["Attributes"]
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        return
    intents = current.get("output_intents", {})
    if len(intents) > MAX_OPERATIONS:
        raise RuntimeError("Output metadata exceeded the per-document operation bound")
    order = sorted(intents)
    cursor = current.get("cleanup_cursor", "")
    tail = [op for op in order if op > cursor]
    continuing = bool(cursor and tail)
    remaining_in_round = tail if continuing else order
    batch = remaining_in_round[:PAGE_OPERATIONS_PER_RUN]
    progressed = bool(continuing and current.get("cleanup_round_progress"))
    for operation in batch:
        progressed |= sweep_operation(service, current, claim, operation, intents[operation])
    remaining = service.docs.get_item(Key={"doc_id": doc["doc_id"]}, ConsistentRead=True).get("Item", {})
    if not remaining.get("output_intents"):
        args = claimed_state(
            current, claim, update=("SET #s=:deleted, updated_at=:at, expires_at=:ttl "
                                     "REMOVE cleanup_claim, cleanup_lease_until, cleanup_backoff, cleanup_cursor, cleanup_round_progress, "
                                     "dispatch_id, output_intents, record_type, storage_cleanup_group"),
            values={":deleted": "deleted", ":at": stamp(), ":ttl": int(time.time()) + 30 * 86400},
        )
        args["ConditionExpression"] += " AND (attribute_not_exists(output_intents) OR size(output_intents)=:empty)"
        args["ExpressionAttributeValues"][":empty"] = 0
    else:
        complete_round = len(remaining_in_round) == len(batch)
        backoff = int(current.get("cleanup_backoff", 60))
        if complete_round:
            backoff = 60 if progressed else min(MAX_BACKOFF, 2 * backoff)
        delay = backoff if complete_round else 60
        args = claimed_state(
            current, claim, update=("SET updated_at=:at, cleanup_backoff=:backoff, cleanup_cursor=:cursor, "
                                     "cleanup_round_progress=:progress REMOVE cleanup_claim, cleanup_lease_until, dispatch_id"),
            values={":at": stamp(delay), ":backoff": backoff, ":cursor": "" if complete_round else batch[-1],
                    ":progress": False if complete_round else progressed},
        )
    service.docs.update_item(**args)


def recover(service):
    """Schedule due tombstones through the existing DynamoDB stream outbox."""
    now = int(time.time())
    result = service.docs.query(
        IndexName="StatusUpdatedAt", KeyConditionExpression=Key("status").eq(STATE) & Key("updated_at").lte(stamp()),
        Limit=25,
    )
    issued = 0
    for doc in result.get("Items", []):
        try:
            service.docs.update_item(
                Key={"doc_id": doc["doc_id"]}, UpdateExpression="SET dispatch_id=:next, updated_at=:wait",
                ConditionExpression=("#s=:state AND record_type=:state AND updated_at=:old "
                                     "AND (attribute_not_exists(cleanup_lease_until) OR cleanup_lease_until<=:clock)"),
                ExpressionAttributeNames={"#s": "status"}, ExpressionAttributeValues={
                    ":state": STATE, ":next": uuid4().hex, ":old": doc["updated_at"],
                    ":wait": stamp(DISPATCH_WAIT), ":clock": now,
                },
            )
            issued += 1
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise
    return issued

