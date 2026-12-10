"""Opt-in QA Lambda adapter. Package only as a temporary isolated test layer."""
import importlib
import json
import os
import re
import time
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from botocore.client import BaseClient
from botocore.exceptions import ReadTimeoutError

ACCOUNT = "308374654946"
REGION = "ap-southeast-1"
STACK = "policyos-ss1-acceptance"
BUCKET = f"{STACK}-documents-{ACCOUNT}"
ARN = f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:{STACK}-"
TARGET = {
    "PolicyAssistantFunction": ("app", "lambda_handler"),
    "DocumentDispatcher": ("app", "dispatch_handler"),
    "PolicyAssistantWorker": ("app", "worker_handler"),
    "PdfParser": ("pdf_parser", "handler"),
}


def json_dict(raw):
    try:
        value = raw if isinstance(raw, dict) else json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def ddb_value(image, key):
    value = image.get(key)
    if isinstance(value, dict):
        return value.get("S", value.get("N"))
    return value


def eligible(event, role, doc):
    if role == "PolicyAssistantFunction":
        return (event.get("routeKey") == "POST /documents/submit"
                and json_dict(event.get("body")).get("doc_id") == doc)
    if role == "PdfParser":
        return event.get("doc_id") == doc
    records = event.get("Records", [])
    if role == "DocumentDispatcher":
        return any(ddb_value(r.get("dynamodb", {}).get("NewImage", {}), "doc_id") == doc for r in records)
    return any(json_dict(r.get("body")).get("doc_id") == doc for r in records)


def trace(event, context, delegated, role, run, doc, mode):
    request = context.aws_request_id

    def emit(kind, **fields):
        record = {"run": run, "doc": doc, "function": context.invoked_function_arn,
                  "request": request, "event": kind, **fields}
        print("SS1TRACE " + json.dumps(record, sort_keys=True), flush=True)

    queue_dispatch = {}
    for record in event.get("Records", []):
        if role == "DocumentDispatcher":
            stream = record.get("dynamodb", {})
            image, old = stream.get("NewImage", {}), stream.get("OldImage", {})
            generation = ddb_value(image, "dispatch_id")
            if (ddb_value(image, "doc_id") == doc and generation
                    and generation != ddb_value(old, "dispatch_id")):
                emit("stream", stream=record.get("eventSourceARN"), sequence=stream.get("SequenceNumber"),
                     generation=generation)
        elif role == "PolicyAssistantWorker":
            body = json_dict(record.get("body"))
            if body.get("doc_id") == doc:
                attrs = record.get("attributes", {})
                queue_dispatch[body.get("dispatch_id")] = record.get("messageId")
                emit("receive", source=record.get("eventSourceARN"), generation=body.get("dispatch_id"),
                     message=record.get("messageId"), attempt=attrs.get("ApproximateReceiveCount"))

    api_call = BaseClient._make_api_call
    faulted_put = False

    def send(client, operation, params):
        nonlocal faulted_put
        service = client.meta.service_model.service_name
        key, version = params.get("Key"), params.get("VersionId")
        in_bucket = params.get("Bucket") == BUCKET
        lease_generation = next(iter(queue_dispatch), None) if len(queue_dispatch) == 1 else None

        if (role == "PolicyAssistantWorker" and service == "s3" and operation == "GetObject"
                and in_bucket and key == f"quarantine/{doc}/document" and version):
            result = api_call(client, operation, params)
            emit("input_read", version=version, generation=lease_generation)
            if mode == "hard-timeout" and lease_generation:
                emit("wait_for_runtime_timeout", generation=lease_generation)
                time.sleep(context.get_remaining_time_in_millis() / 1000 + 15)
                raise RuntimeError("Lambda runtime deadline did not terminate the fixture")
            return result

        if service == "s3" and operation == "PutObject" and in_bucket and isinstance(key, str) and re.fullmatch(
                rf"documents/{doc}/[a-f0-9]{{32}}/(?:source\.pdf|extraction\.json)", key):
            if mode == "lost-put" and key.endswith("/source.pdf") and faulted_put:
                raise RuntimeError("One selected output PUT per QA invocation")
            result = api_call(client, operation, params)
            meta = result["ResponseMetadata"]
            emit("output_put", key=key, version=result.get("VersionId"), request_id=meta.get("RequestId"),
                 generation=lease_generation, status=meta.get("HTTPStatusCode"))
            if mode == "lost-put" and key.endswith("/source.pdf") and result.get("VersionId") not in (None, "", "null"):
                faulted_put = True
                emit("receipt_withheld", key=key, version=result["VersionId"], request_id=meta["RequestId"])
                raise ReadTimeoutError(endpoint_url=f"https://{BUCKET}.s3.{REGION}.amazonaws.com")
            return result

        if role == "PolicyAssistantWorker" and service == "lambda" and operation == "Invoke":
            payload = json_dict(params.get("Payload"))
            if (payload.get("doc_id") == doc and params.get("InvocationType") == "RequestResponse"
                    and params.get("FunctionName") == os.environ.get("PDF_PARSER_FUNCTION_NAME")):
                call_id = uuid4().hex
                version = parse_qs(urlsplit(payload["source_url"]).query).get("versionId", [])
                result = api_call(client, operation, {**params, "Payload": json.dumps(
                    {**payload, "_ss1_qa_call": call_id}).encode()})
                emit("parser_call", call=call_id, target=params["FunctionName"], version=version[0] if len(version) == 1 else None,
                     sync=True, ok=result.get("StatusCode") == 200 and not result.get("FunctionError"))
                return result

        values = params.get("ExpressionAttributeValues", {})
        selected_update = (service == "dynamodb" and operation == "UpdateItem"
                           and params.get("TableName") == f"{STACK}-DocumentMetadata"
                           and ddb_value(params.get("Key", {}), "doc_id") == doc)
        transfer = (selected_update and mode == "lost-put" and ddb_value(values, ":cleanup") == "output_cleanup"
                    and "#s=:cleanup" in params.get("UpdateExpression", ""))
        if transfer:
            params = {**params, "ReturnValues": "ALL_NEW"}
        result = api_call(client, operation, params)
        if transfer:
            saved = result.get("Attributes", {})
            raw_intents = saved.get("output_intents", {})
            intents = raw_intents.get("M", raw_intents)
            for op, typed in intents.items():
                if re.fullmatch(r"[a-f0-9]{32}_source", op):
                    intent = typed.get("M", typed)
                    seen = intent.get("seen")
                    emit("tombstone_intent", operation=op, owner_absent="owner_id" not in saved,
                         status=ddb_value(saved, "status"), generation=ddb_value(intent, "generation"),
                         phase=ddb_value(intent, "phase"), seen=seen.get("BOOL") if isinstance(seen, dict) else seen)
        if service == "dynamodb" and operation == "TransactWriteItems" and role == "PolicyAssistantFunction":
            for action in params.get("TransactItems", []):
                update = action.get("Update", {})
                if (update.get("TableName") != f"{STACK}-DocumentMetadata"
                        or ddb_value(update.get("Key", {}), "doc_id") != doc):
                    continue
                values = update["ExpressionAttributeValues"]
                for match in re.finditer(r"(#f\d+)\s*=\s*(:v\d+)", update["UpdateExpression"]):
                    if update["ExpressionAttributeNames"].get(match[1]) == "dispatch_id":
                        emit("submit_commit", generation=ddb_value(values, match[2]),
                             request_id=result["ResponseMetadata"]["RequestId"])
        if service == "sqs" and operation == "SendMessage" and role == "DocumentDispatcher":
            body = json_dict(params.get("MessageBody"))
            queue = params.get("QueueUrl", "")
            if body.get("doc_id") == doc and queue == os.environ.get("DOCUMENT_QUEUE_URL"):
                emit("enqueue", generation=body.get("dispatch_id"), queue=queue, message=result.get("MessageId"))
        if service == "s3" and operation == "ListObjectVersions" and in_bucket:
            prefix = params.get("Prefix", "")
            if re.fullmatch(rf"documents/{doc}/[a-f0-9]{{32}}/source\.pdf", prefix):
                emit("output_list", key=prefix, versions=[v["VersionId"] for v in result.get("Versions", [])
                                                          if v["Key"] == prefix][:50],
                     truncated=bool(result.get("IsTruncated")))
        if service == "s3" and operation == "DeleteObjects" and in_bucket:
            for item in params.get("Delete", {}).get("Objects", []):
                if re.fullmatch(rf"documents/{doc}/[a-f0-9]{{32}}/source\.pdf", item["Key"]):
                    errors = result.get("Errors", [])
                    if not any(err.get("Key") == item["Key"] and err.get("VersionId") in
                               (None, item["VersionId"]) for err in errors):
                        emit("output_delete", key=item["Key"], version=item["VersionId"])
        if selected_update:
            if ddb_value(values, ":processed") == "processed" and ":sv" in values and ":ev" in values:
                emit("output_commit", source=ddb_value(values, ":sv"), extraction=ddb_value(values, ":ev"))
            if ":page" in values and ":yes" in values and "output_intents" in params.get("UpdateExpression", ""):
                op = params["ExpressionAttributeNames"].get("#op", "")
                if re.fullmatch(r"[a-f0-9]{32}_source", op):
                    emit("output_checkpoint", operation=op, generation=ddb_value(values, ":generation"))
        return result

    BaseClient._make_api_call = send
    try:
        result = delegated(event, context)
    finally:
        BaseClient._make_api_call = api_call
    if role == "PolicyAssistantFunction":
        body = json_dict(result.get("body"))
        emit("submit", api_request=event.get("requestContext", {}).get("requestId"),
             status=result.get("statusCode"), version=body.get("s3_version"))
    elif role == "PdfParser":
        correlation = event.get("_ss1_qa_call")
        if isinstance(correlation, str) and re.fullmatch(r"[a-f0-9]{32}", correlation):
            version = parse_qs(urlsplit(event["source_url"]).query).get("versionId", [])
            emit("parser_read", call=correlation, version=version[0] if len(version) == 1 else None,
                 ok=bool(result.get("chunks")) and type(result.get("pages")) is int)
    return result


def handler(event, context):
    role = os.environ.get("SS1_QA_ROLE", "")
    function = os.environ.get("SS1_QA_FUNCTION_ARN", "")
    run = os.environ.get("SS1_QA_RUN", "")
    doc = os.environ.get("SS1_QA_DOCUMENT", "")
    mode = os.environ.get("SS1_QA_MODE", "")
    if (role not in TARGET or not re.fullmatch(re.escape(ARN + role + "-") + r"[A-Za-z0-9]+", function)
            or context.invoked_function_arn != function or os.environ.get("AWS_REGION") != REGION
            or os.environ.get("DOCUMENTS_BUCKET_NAME") != BUCKET
            or not re.fullmatch(r"[a-f0-9]{32}", run) or not re.fullmatch(r"doc-[a-f0-9]{32}", doc)
            or mode not in ("trace", "hard-timeout", "lost-put") or role != "PolicyAssistantWorker" and mode != "trace"):
        raise RuntimeError("SS1 QA adapter target gate rejected")
    module, name = TARGET[role]
    delegated = getattr(importlib.import_module(module), name)
    if not eligible(event, role, doc):
        return delegated(event, context)
    return trace(event, context, delegated, role, run, doc, mode)
