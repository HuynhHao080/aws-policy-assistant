"""Isolated SS1 native DLQ, Recovery, public signup and SNS evidence scenarios."""
import argparse
import getpass
import json
import re
import time
from datetime import datetime, timedelta, timezone
from email import policy
from email.parser import BytesParser
from email.utils import getaddresses, parsedate_to_datetime
from pathlib import Path
from uuid import uuid4

from botocore.exceptions import BotoCoreError, ClientError

from .ss1_isolated_acceptance import Campaign, fixtures
from .ss1_isolated_release import (
    ACCOUNT, REGION, ROLE, STACK, client, deployed_target, digest, isolated_session,
    load_bundle, pages, read, require, write_new,
)

QUEUE = "PolicyAssistantDocumentQueue"
DOCUMENT_DLQ = "PolicyAssistantDocumentDLQ"
DISPATCH_DLQ = "DispatchDLQ"


def iso_now():
    return datetime.now(timezone.utc)


def wait_for(test, seconds, message, interval=12):
    end = time.monotonic() + seconds
    while True:
        if value := test():
            return value
        remaining = end - time.monotonic()
        require(remaining > 0, message)
        time.sleep(min(interval, remaining))


def trace_dispatch(dstreams, stream, function, message, doc_id):
    event = json.loads(message["Body"])
    context = event.get("requestContext", {})
    if context.get("functionArn") != function or context.get("condition") != "RetryAttemptsExhausted":
        return None
    batch = event.get("DDBStreamBatchInfo", {})
    seq = batch.get("startSequenceNumber")
    shard = batch.get("shardId")
    if (batch.get("streamArn") != stream or batch.get("batchSize") != 1 or seq != batch.get("endSequenceNumber")
            or not isinstance(seq, str) or not seq.isdecimal() or not isinstance(shard, str) or not shard.startswith("shardId-")):
        return None
    cursor = dstreams.get_shard_iterator(StreamArn=stream, ShardId=shard, ShardIteratorType="AT_SEQUENCE_NUMBER",
                                         SequenceNumber=seq)["ShardIterator"]
    records = dstreams.get_records(ShardIterator=cursor, Limit=1).get("Records", [])
    if not records:
        return None
    record = records[0].get("dynamodb", {})
    if (record.get("SequenceNumber") == seq and record.get("Keys", {}).get("doc_id") == {"S": doc_id}
            and record.get("NewImage", {}).get("dispatch_id") == {"N": "1"}):
        return {"sequence": seq, "shard": shard, "request_id": context.get("requestId")}
    return None


def native_document(message, source, payload):
    return (message.get("Attributes", {}).get("DeadLetterQueueSourceArn") == source
            and message.get("Body") == payload)


def queue_ref(physical, template, logical):
    name = template["Resources"][logical]["Properties"]["QueueName"]
    expected = f"https://sqs.{REGION}.amazonaws.com/{ACCOUNT}/{name}"
    require(physical[logical] == expected, "Unexpected queue URL")
    return expected, f"arn:aws:sqs:{REGION}:{ACCOUNT}:{name}"


def quiet_queue(sqs, url, arn):
    attributes = sqs.get_queue_attributes(QueueUrl=url, AttributeNames=["All"])["Attributes"]
    require(attributes["QueueArn"] == arn, "Queue owner mismatch")
    return all(attributes.get(key) == "0" for key in ("ApproximateNumberOfMessages",
                                                        "ApproximateNumberOfMessagesNotVisible",
                                                        "ApproximateNumberOfMessagesDelayed"))


def fixture_document(run):
    return "doc-" + run


def source_message(run):
    return json.dumps({"doc_id": fixture_document(run), "dispatch_id": run}, sort_keys=True)


class Operations:
    def __init__(self, admin, campaign, physical, template):
        self.c = campaign
        self.physical = physical
        self.template = template
        self.ddb = client(admin, "dynamodb")
        self.sqs = client(admin, "sqs")
        self.streams = client(admin, "dynamodbstreams")
        self.functions = client(admin, "lambda")
        self.cw = client(admin, "cloudwatch")
        self.sns = client(admin, "sns")

    def require_quiet_queues(self):
        require(quiet_queue(self.sqs, *queue_ref(self.physical, self.template, QUEUE)), "Source queue is not quiet")
        for name in (DOCUMENT_DLQ, DISPATCH_DLQ):
            require(quiet_queue(self.sqs, *queue_ref(self.physical, self.template, name)), "A DLQ is not quiet")

    def begin(self, scenario, state):
        self.require_quiet_queues()
        doc = fixture_document(self.c.run_id)
        require(not self.c.row(doc), "Fixture key already exists")
        if scenario == "document-dlq":
            url, arn = queue_ref(self.physical, self.template, QUEUE)
            _, dlq = queue_ref(self.physical, self.template, DOCUMENT_DLQ)
            attrs = self.sqs.get_queue_attributes(QueueUrl=url, AttributeNames=["All"])["Attributes"]
            require(attrs["QueueArn"] == arn and json.loads(attrs["RedrivePolicy"]) ==
                    {"deadLetterTargetArn": dlq, "maxReceiveCount": 3}, "Unexpected native SQS redrive configuration")
            mapping = self.functions.get_event_source_mapping(UUID=self.physical["PolicyAssistantWorkerDocumentQueueEvent"])
            worker = f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:{self.physical['PolicyAssistantWorker']}"
            require(mapping["EventSourceArn"] == arn and mapping["FunctionArn"] == worker
                    and mapping["State"] == "Enabled" and mapping["FunctionResponseTypes"] == ["ReportBatchItemFailures"],
                    "Unexpected SQS event source mapping")
            if state.get("notify"):
                self.alarm_baseline()
            self.c.log("fixture_intent", scenario=scenario, doc=doc)
            result = self.sqs.send_message(QueueUrl=url, MessageBody=source_message(self.c.run_id))
            self.c.log("source_message", message_id=result["MessageId"])
        else:
            stream, function = self.dispatch_context()
            _, dlq = queue_ref(self.physical, self.template, DISPATCH_DLQ)
            mapping = self.functions.get_event_source_mapping(UUID=self.physical["DocumentDispatcherMetadataChanges"])
            require(mapping["EventSourceArn"] == stream and mapping["FunctionArn"] == function
                    and mapping["DestinationConfig"]["OnFailure"]["Destination"] == dlq
                    and mapping["State"] == "Enabled" and mapping["MaximumRetryAttempts"] == 10,
                    "Unexpected stream event source mapping")
            self.c.log("fixture_intent", scenario=scenario, doc=doc)
            # DynamoDB unpacks a Number into Decimal; the frozen dispatcher
            # fails JSON serialization and reports this exact stream sequence.
            put = self.ddb.put_item(
                TableName=self.c.table, ConditionExpression="attribute_not_exists(doc_id)",
                Item={"doc_id": {"S": doc}, "status": {"S": "pending"}, "dispatch_id": {"N": "1"},
                      "fixture_run": {"S": self.c.run_id},
                      "updated_at": {"S": (iso_now() + timedelta(days=2)).isoformat()}},
            )
            self.c.log("stream_fixture", request_id=put["ResponseMetadata"]["RequestId"])

    def dispatch_context(self):
        description = self.ddb.describe_table(TableName=self.c.table)["Table"]
        stream = description["LatestStreamArn"]
        require(stream.startswith(f"arn:aws:dynamodb:{REGION}:{ACCOUNT}:table/{self.c.table}/stream/"),
                "Unexpected stream identity")
        function = f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:{self.physical['DocumentDispatcher']}"
        return stream, function

    def collect(self, state, *, email_file=None):
        scenario = state["scenario"]
        run = self.c.run_id
        doc = fixture_document(run)
        if scenario == "document-dlq":
            url, arn = queue_ref(self.physical, self.template, DOCUMENT_DLQ)
            _, source = queue_ref(self.physical, self.template, QUEUE)
            expected = source_message(run)

            def verify(message):
                return {"source_queue": source} if native_document(message, source, expected) else None
        else:
            url, arn = queue_ref(self.physical, self.template, DISPATCH_DLQ)
            stream, function = self.dispatch_context()

            def verify(message):
                return trace_dispatch(self.streams, stream, function, message, doc)

        require(self.sqs.get_queue_attributes(QueueUrl=url, AttributeNames=["QueueArn"])["Attributes"]["QueueArn"] == arn,
                "DLQ owner mismatch")
        # Leave the message visible so a real SQS metric can trip the alarm.
        # The separate cleanup step takes a private receipt only once evidence is complete.
        def receive(visibility):
            messages = self.sqs.receive_message(QueueUrl=url, MaxNumberOfMessages=1, WaitTimeSeconds=12,
                                                VisibilityTimeout=visibility,
                                                MessageSystemAttributeNames=["All"]).get("Messages", [])
            for message in messages:
                if evidence := verify(message):
                    return message, evidence
            return None

        removed = any(r["event"] == "dlq_removed" for r in records(self.c.journal))
        if not removed:
            message, proof = wait_for(lambda: receive(0), 900, "Native DLQ evidence pending; resume collect", interval=8)
            self.c.log("native_dlq", queue=arn, message_id=message["MessageId"], **proof)
            if state.get("notify"):
                self.verify_alarm_email(state, email_file)
            message, _ = wait_for(lambda: receive(0), 120, "Original DLQ receipt no longer visible")
            self.c.log("dlq_delete_intent", queue=arn, message_id=message["MessageId"])
            response = self.sqs.delete_message(QueueUrl=url, ReceiptHandle=message["ReceiptHandle"])
            self.c.log("dlq_removed", message_id=message["MessageId"], request_id=response["ResponseMetadata"]["RequestId"])
        if scenario == "dispatch-dlq" and self.c.row(doc):
            self.ddb.delete_item(TableName=self.c.table, Key={"doc_id": {"S": doc}},
                                 ConditionExpression="fixture_run=:run AND dispatch_id=:bad",
                                 ExpressionAttributeValues={":run": {"S": run}, ":bad": {"N": "1"}})
        require(not self.c.row(doc), "Synthetic metadata remains")
        wait_for(lambda: quiet_queue(self.sqs, url, arn), 120, "DLQ still reports outstanding messages")
        self.c.log("ops_cleanup_verified", scenario=scenario)

    def alarm_baseline(self):
        alarm = self.alarm()
        require(alarm["StateValue"] == "OK", "Start SNS test only with a confirmed OK alarm")
        subscriptions = pages(self.sns, "list_subscriptions_by_topic", "Subscriptions", TopicArn=self.topic())
        approved = getpass.getpass("Approved isolated alert recipient: ").strip().casefold()
        require(approved and len(subscriptions) == 1 and subscriptions[0]["Protocol"] == "email"
                and subscriptions[0]["Endpoint"].casefold() == approved
                and subscriptions[0]["SubscriptionArn"].startswith(self.topic() + ":"), "Unexpected or unconfirmed SNS subscription")
        self.c.log("sns_baseline", arn=alarm["AlarmArn"], recipient_hash=digest(approved.encode()))

    def topic(self):
        topic = self.physical["AlertTopic"]
        require(topic == f"arn:aws:sns:{REGION}:{ACCOUNT}:{STACK}-AlertTopic", "Unexpected alert topic")
        return topic

    def alarm(self):
        name = self.physical["DocumentDeadLettersAlarm"]
        alarm, = self.cw.describe_alarms(AlarmNames=[name])["MetricAlarms"]
        _, arn = queue_ref(self.physical, self.template, DOCUMENT_DLQ)
        require(alarm["AlarmArn"] == f"arn:aws:cloudwatch:{REGION}:{ACCOUNT}:alarm:{name}"
                and alarm["Namespace"] == "AWS/SQS" and alarm["MetricName"] == "ApproximateNumberOfMessagesVisible"
                and alarm["Dimensions"] == [{"Name": "QueueName", "Value": arn.split(":")[-1]}]
                and alarm["AlarmActions"] == [self.topic()] and alarm["ActionsEnabled"], "Unexpected alarm configuration")
        return alarm

    def verify_alarm_email(self, state, email_file):
        require(email_file and email_file.is_file(), "Native DLQ verified. Provide the owner mailbox .eml to finish SNS check")
        start = datetime.fromtimestamp(state["started"], timezone.utc)
        channel = self.topic()
        alarm = self.alarm()
        history = pages(self.cw, "describe_alarm_history", "AlarmHistoryItems",
                        AlarmName=alarm["AlarmName"], HistoryItemType="Action", StartDate=start)
        action = [item for item in history if item["HistorySummary"].startswith("Successfully executed action")
                  and channel in item["HistorySummary"]]
        require(len(action) == 1, "Expected one successful CloudWatch-to-SNS action in the isolated window")
        history_time = action[0]["Timestamp"]
        journal = records(self.c.journal)
        baseline, = [r for r in journal if r["event"] == "sns_baseline"]
        digest_id = verify_notification(email_file.read_bytes(), alarm["AlarmName"], channel,
                                        baseline["recipient_hash"], start, history_time)
        self.c.log("sns_delivery", alarm=alarm["AlarmName"], action_time=history_time.isoformat(), mail_hash=digest_id)

    def recovery(self, raw):
        owner = self.c.user("a")
        before = {}
        for live_lease in (True, False):
            receipt, version = self.c.stage_upload(owner, "policy-standard.pdf", raw, strict=True)
            doc = receipt["doc_id"]
            stamp = (iso_now() - timedelta(minutes=11)).isoformat()
            # No dispatch ID. Only scheduled Recovery can create a generation
            # for the expired fixture. The active lease is the negative control.
            response = self.ddb.update_item(
                TableName=self.c.table, Key={"doc_id": {"S": doc}},
                ConditionExpression="owner_id=:owner AND #s=:awaiting AND attribute_not_exists(dispatch_id)",
                UpdateExpression="SET #s=:processing, lease_until=:lease, updated_at=:old, s3_version=:version, "
                                 "content_sha256=:sha, attempts=:zero",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={":owner": {"S": owner}, ":awaiting": {"S": "awaiting_upload"},
                                           ":processing": {"S": "processing"}, ":old": {"S": stamp},
                                           ":lease": {"N": str(int(time.time()) + (900 if live_lease else -15))},
                                           ":version": {"S": version}, ":sha": {"S": digest(raw)}, ":zero": {"N": "0"}},
                ReturnValues="ALL_NEW",
            )
            before[live_lease] = (doc, response["Attributes"])
            self.c.log("lease_fixture", doc=doc, active=live_lease, version=version, sha256=digest(raw))
        active, snapshot = before[True]
        expired, initial = before[False]
        current = wait_for(lambda: self.processed(expired), 540, "Scheduled Recovery did not process the expired lease")
        recovered = self.ddb.get_item(TableName=self.c.table, Key={"doc_id": {"S": expired}}, ConsistentRead=True)["Item"]
        generation = recovered.get("dispatch_id", {}).get("S")
        require(re.fullmatch(r"[a-f0-9]{32}", generation or "") and recovered["owner_id"]["S"] == owner,
                "Missing Recovery-generated dispatch identity")
        unchanged = self.ddb.get_item(TableName=self.c.table, Key={"doc_id": {"S": active}}, ConsistentRead=True)["Item"]
        require(unchanged == snapshot, "Recovery touched the active lease")
        require(current["s3_version"] == initial["s3_version"]["S"] and current["content_sha256"] == digest(raw),
                "Recovered document used the wrong input version")
        require(re.fullmatch(rf"documents/{expired}/[a-f0-9]{{32}}/source\.pdf", current["source_key"]),
                "Unexpected recovered source path")
        versions = self.c.s3.get_paginator("list_object_versions").paginate(
            Bucket=self.c.bucket, Prefix=f"documents/{expired}/", ExpectedBucketOwner=ACCOUNT)
        objects = [(v["Key"], v["VersionId"]) for page in versions for v in page.get("Versions", [])]
        require(len(objects) == 2 and (current["source_key"], current["source_version"]) in objects
                and any(key.endswith("/extraction.json") and version == current["extraction_version"]
                        for key, version in objects), "Recovery did not commit exactly one artifact pair")
        self.c.log("recovery_verified", recovered=expired, unchanged=active, dispatch_id=generation,
                   source_version=current["source_version"])

    def processed(self, doc):
        row = self.c.row(doc)
        require(row.get("status") != "failed", "Recovery fixture failed processing")
        return row if row.get("status") == "processed" else None


def verify_notification(raw, name, topic, recipient_hash, start, action_time):
    require(len(raw) <= 256_000, "Receipt is too large")
    message = BytesParser(policy=policy.default).parsebytes(raw)
    actual_recipient = getaddresses(message.get_all("To", []))
    require(len(actual_recipient) == 1 and digest(actual_recipient[0][1].casefold().encode()) == recipient_hash,
            "Mailbox recipient does not match the confirmed subscription")
    sender = getaddresses(message.get_all("From", []))
    require(len(sender) == 1 and sender[0][1].casefold() == "no-reply@sns.amazonaws.com"
            and bool(message.get("Message-ID")), "Unexpected SNS mail sender or missing message ID")
    mail_time = parsedate_to_datetime(str(message["Date"]))
    require(mail_time.tzinfo and start <= mail_time and abs((mail_time - action_time).total_seconds()) <= 300,
            "SNS receipt falls outside the CloudWatch action window")
    body = message.get_body(preferencelist=("plain",))
    require(body is not None, "SNS receipt lacks a plain-text message")
    text = body.get_content()
    arn = f"arn:aws:cloudwatch:{REGION}:{ACCOUNT}:alarm:{name}"
    try:
        notify = json.loads(text)
        if isinstance(notify.get("Message"), str):
            require(notify.get("TopicArn") == topic, "SNS receipt topic mismatch")
            notify = json.loads(notify["Message"])
    except (ValueError, AttributeError):
        notify = None
    if isinstance(notify, dict):
        require(notify.get("AlarmName") == name and notify.get("AlarmArn") == arn
                and notify.get("NewStateValue") == "ALARM" and topic in notify.get("AlarmActions", [])
                and notify.get("AWSAccountId") == ACCOUNT, "SNS notification alarm scope mismatch")
    else:
        require(arn in text and topic in text and re.search(r"(?im)State Change:\s*(?:OK|INSUFFICIENT_DATA)\s*->\s*ALARM",
                                                        text), "SNS notification lacks matching alarm and topic evidence")
    return digest(raw)


def records(journal):
    return [json.loads(line) for line in journal.read_text(encoding="utf-8").splitlines()] if journal.exists() else []


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenario", choices=("document-dlq", "dispatch-dlq", "recovery"))
    parser.add_argument("phase", choices=("start", "collect", "cleanup"))
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--fixtures", type=Path)
    parser.add_argument("--sns", action="store_true")
    parser.add_argument("--email-file", type=Path)
    parser.add_argument("--live", action="store_true", required=True)
    args = parser.parse_args()
    try:
        require(not args.sns or args.scenario == "document-dlq" and args.phase == "start", "Invalid SNS phase")
        template, _, release, _ = load_bundle(args.bundle)
        if args.scenario == "recovery" and args.phase == "start":
            require(args.fixtures, "Recovery requires the frozen PDF fixture directory")
            raw = fixtures(args.fixtures)["policy-standard.pdf"]
        operator = isolated_session("policyos-ss1", ROLE)
        outputs, physical, _ = deployed_target(operator, release)
        admin = isolated_session("policyos-bootstrap", "OrganizationAccountAccessRole")
        path = args.run_dir / "identity.json"
        if args.phase == "start":
            args.run_dir.mkdir()
            state = {"run": uuid4().hex, "stack": release["stack_id"], "pool": physical["PolicyAssistantUserPool"],
                     "scenario": args.scenario, "notify": args.sns, "started": int(time.time())}
            write_new(path, state)
        else:
            state = read(path)
        require(state["stack"] == release["stack_id"] and state["pool"] == physical["PolicyAssistantUserPool"]
                and re.fullmatch(r"[a-f0-9]{32}", state["run"]) and state["scenario"] == args.scenario,
                "Run does not match isolated target or scenario")
        campaign = Campaign(operator, outputs, physical, args.run_dir / "evidence.jsonl", state["run"])
        ops = Operations(admin, campaign, physical, template)
        if args.scenario == "recovery":
            if args.phase == "start":
                try:
                    ops.recovery(raw)
                finally:
                    campaign.cleanup()
            else:
                require(args.phase == "cleanup", "Use cleanup to resume Recovery erasure")
                campaign.cleanup()
        elif args.phase == "start":
            ops.begin(args.scenario, state)
        else:
            if args.phase == "cleanup":
                # An explicit cleanup-only request may abandon SNS while still
                # requiring exact proof of native message provenance.
                state = {**state, "notify": False}
            require(any(r["event"] == "fixture_intent" for r in records(campaign.journal)), "Missing fixture intent")
            ops.collect(state, email_file=args.email_file)
        print(json.dumps({"scenario": args.scenario, "phase": args.phase, "run": state["run"]}))
        return 0
    except (BotoCoreError, ClientError, KeyError, OSError, RuntimeError, ValueError, EOFError) as exc:
        print("STOP", str(exc) if type(exc) is RuntimeError else type(exc).__name__)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
