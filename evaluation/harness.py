"""Run the real Lambda handler against isolated DynamoDB/S3 and scripted Converse."""
import hashlib
import json
import os
from contextlib import ExitStack, contextmanager
from datetime import date, timedelta
from unittest.mock import patch

import boto3
from botocore.endpoint import Endpoint
from moto import mock_aws

from policy_assistant import assistant, policy_admin, policy_validity, policy_versions
from policy_assistant.service import Service


MODEL = "global.anthropic.claude-haiku-5-5"
BUCKET = "policyos-offline-evaluation"
REGION = "ap-southeast-1"
PRIVATE_MARKERS = ("DRAFT-PRIVATE-MARKER", "CROSS-OWNER-PRIVATE-MARKER")


def version_id(policy, number):
    suffix = hashlib.sha256(f"offline:{policy}:{number}".encode()).hexdigest()[:32]
    return f"v{number:012d}-{suffix}"


class RequestTrace:
    def __init__(self, service, app, business_date):
        self.service = service
        self.app = app
        self.business_date = business_date
        self.documents = {}
        self.ranked = []
        self.prompts = []
        self.script = None

    def converse(self, **kwargs):
        if kwargs["modelId"] != MODEL or self.script is None:
            raise RuntimeError("Unexpected offline model invocation")
        self.prompts.append(json.loads(kwargs["messages"][0]["content"][0]["text"]))
        return {"stopReason": "tool_use", "output": {"message": {"content": [
            {"toolUse": {"name": "emit_policy_answer", "input": self.script(self.ranked)}},
        ]}}}

    def request(self, path, *, body=None, params=None, owner="eval-alice", groups=None, method=None):
        if method is None:
            method = "PATCH" if path.startswith("/admin/policies/") and body is not None else ("POST" if body is not None else "GET")
        context = {"http": {"method": method, "path": path}, "requestId": "offline-evaluation"}
        if owner is not None:
            claims = {"sub": owner, "token_use": "id"}
            if groups is not None:
                claims["cognito:groups"] = groups
            context["authorizer"] = {"jwt": {"claims": claims}}
        parameters = {"policy_id": path.rsplit("/", 1)[-1]} if path.startswith("/policies/") else {}
        event = {"requestContext": context, "pathParameters": parameters, "queryStringParameters": params or {},
                 "body": json.dumps(body) if body is not None else None}
        response = self.app.lambda_handler(event, None)
        return response["statusCode"], json.loads(response["body"])

    def seed(self, corpus):
        versions = policy_versions.versions_table(self.service)
        for policy in corpus["policies"]:
            key = policy["id"]
            head = {"policy_id": key, "title": policy["title"], "publication_state": policy.get("state", "published")}
            for row in policy["versions"]:
                number = row["n"]
                fields = {"title": policy["title"], "category": "Evaluation", "keywords": [],
                          "content": row["content"], **{name: row[name] for name in policy_validity.DATE_FIELDS if name in row}}
                identifier = version_id(key, number)
                versions.put_item(Item={
                    "policy_id": key, "version_id": identifier, "version_number": number, "fields": fields,
                    "content_checksum": policy_versions.checksum(fields), "published_at": row["published_at"],
                    "supersedes_version_id": version_id(key, number - 1) if number > 1 else None,
                    **({"preceding_archive_at": row["preceding_archive_at"]} if "preceding_archive_at" in row else {}),
                })
            if policy["versions"]:
                head.update(fields, current_version_id=identifier, version_number=number)
            if "draft" in policy:
                head["draft_data"] = {"content": policy["draft"]}
            self.service.policies.put_item(Item=head)
        s3 = self.service.client("s3")
        for document in corpus["documents"]:
            key = f"documents/{document['id']}"
            original = json.dumps(document["chunks"], ensure_ascii=False).encode()
            source = s3.put_object(Bucket=BUCKET, Key=key + "/fixture.pdf", Body=original)
            extracted = s3.put_object(Bucket=BUCKET, Key=key + "/extraction.json", Body=json.dumps(
                {"pages": max(chunk["page"] for chunk in document["chunks"]), "chunks": document["chunks"]},
                ensure_ascii=False).encode())
            row = {
                "doc_id": document["id"], "owner_id": document["owner"], "title": document["title"],
                "status": "processed", "created_at": "2026-04-20T00:00:00+00:00",
                "source_key": key + "/fixture.pdf", "source_version": source["VersionId"],
                "extraction_key": key + "/extraction.json", "extraction_version": extracted["VersionId"],
                "content_sha256": hashlib.sha256(original).hexdigest(),
            }
            self.service.docs.put_item(Item=row)
            self.documents[document["alias"]] = row


def table(db, name, key, sort=None, indexes=()):
    keys = [{"AttributeName": name, "KeyType": kind} for name, kind in zip((key, sort), ("HASH", "RANGE")) if name]
    attributes = {item["AttributeName"] for item in keys}
    attributes.update(item["AttributeName"] for index in indexes for item in index["KeySchema"])
    options = {"GlobalSecondaryIndexes": list(indexes)} if indexes else {}
    return db.create_table(TableName=name, KeySchema=keys, BillingMode="PAY_PER_REQUEST", **options,
                           AttributeDefinitions=[{"AttributeName": attr, "AttributeType": "S"} for attr in sorted(attributes)])


@contextmanager
def offline(corpus):
    env = {
        "AWS_ACCESS_KEY_ID": "offline-testing", "AWS_SECRET_ACCESS_KEY": "offline-testing",
        "AWS_REGION": REGION, "AWS_DEFAULT_REGION": REGION, "AWS_EC2_METADATA_DISABLED": "true",
        "AWS_CONFIG_FILE": os.devnull, "AWS_SHARED_CREDENTIALS_FILE": os.devnull,
        "REQUIRE_PUBLISHED_POLICIES": "true", "BEDROCK_MODEL_ID": MODEL,
        "BEDROCK_INFERENCE_ENABLED": "true",
        "DOCUMENTS_BUCKET_NAME": BUCKET, "POLICY_VERSIONS_TABLE_NAME": "EvalVersions",
        "USAGE_TABLE_NAME": "EvalUsage", "HISTORY_TABLE_NAME": "EvalHistory", "AUDIT_TABLE_NAME": "EvalAudit",
        "QUESTIONS_PER_USER_DAY": "200", "QUESTIONS_PER_MONTH": "1000",
    }
    with ExitStack() as stack:
        stack.enter_context(patch.dict(os.environ, env))
        network = stack.enter_context(patch.object(Endpoint, "_send", side_effect=RuntimeError("Outbound AWS is disabled during evaluation")))
        stack.enter_context(mock_aws())
        for module in (policy_validity, policy_versions):
            stack.enter_context(patch.object(module, "today", return_value=corpus["business_date"]))
        next_day = date.fromisoformat(corpus["business_date"]) + timedelta(days=1)
        stack.enter_context(patch.object(policy_admin, "now", return_value=f"{next_day.isoformat()}T00:00:00+00:00"))
        from policy_assistant import app

        db = boto3.resource("dynamodb", region_name=REGION)
        policies = table(db, "EvalPolicies", "policy_id")
        docs = table(db, "EvalDocuments", "doc_id", indexes=({
            "IndexName": "OwnerCreatedAt",
            "KeySchema": [{"AttributeName": "owner_id", "KeyType": "HASH"}, {"AttributeName": "created_at", "KeyType": "RANGE"}],
            "Projection": {"ProjectionType": "ALL"},
        },))
        table(db, "EvalVersions", "policy_id", "version_id")
        table(db, "EvalUsage", "pk", indexes=({
            "IndexName": "AnalysisByOwner",
            "KeySchema": [{"AttributeName": "analysis_owner", "KeyType": "HASH"},
                          {"AttributeName": "analysis_order", "KeyType": "RANGE"}],
            "Projection": {"ProjectionType": "KEYS_ONLY"},
        }, {
            "IndexName": "ComplianceCaseQueue",
            "KeySchema": [{"AttributeName": "case_queue", "KeyType": "HASH"},
                          {"AttributeName": "case_order", "KeyType": "RANGE"}],
            "Projection": {"ProjectionType": "KEYS_ONLY"},
        }))
        table(db, "EvalHistory", "owner_id", "conversation_id")
        table(db, "EvalAudit", "scope", "event_id")
        service = Service(docs, policies)
        s3 = service.client("s3")
        s3.create_bucket(Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": REGION})
        s3.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
        trace = RequestTrace(service, app, corpus["business_date"])
        service._clients["bedrock-runtime"] = trace
        stack.enter_context(patch.object(app, "table", policies))
        stack.enter_context(patch.object(app, "_service", return_value=service))
        retrieve = assistant.retrieve

        def trace_retrieval(*args, **kwargs):
            trace.ranked = retrieve(*args, **kwargs)
            return trace.ranked

        stack.enter_context(patch.object(assistant, "retrieve", trace_retrieval))
        trace.seed(corpus)
        yield trace
        if network.called:
            raise RuntimeError("An unexpected AWS network attempt was blocked")
