"""Targeted offline checks for native-evidence gates and the browser answer contract."""
import json
import shutil
import subprocess
from datetime import datetime, timezone
from decimal import Decimal
from email.message import EmailMessage
from types import SimpleNamespace

import pytest

from policy_assistant.pipeline import batch, dispatch
from scripts import ss1_isolated_identity as identity
from scripts import ss1_isolated_operations as ops
from scripts import ss1_isolated_release as release


@pytest.fixture(autouse=True)
def forbid_aws(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("No AWS session is allowed in offline verification")
    monkeypatch.setattr(release.boto3, "Session", unexpected)


def test_stream_poison_fixture_is_reported_as_failed_by_the_frozen_dispatcher(monkeypatch):
    def unexpected(**kwargs):
        pytest.fail("A malformed stream item must fail before SendMessage")

    monkeypatch.setenv("DOCUMENT_QUEUE_URL", "synthetic")
    event = {"Records": [{"eventName": "INSERT", "dynamodb": {"SequenceNumber": "123",
             "NewImage": {"doc_id": {"S": "doc-probe"}, "status": {"S": "pending"},
                          "dispatch_id": {"N": str(Decimal(1))}}}}]}
    assert dispatch(SimpleNamespace(client=lambda _: SimpleNamespace(send_message=unexpected)), event) == {
        "batchItemFailures": [{"itemIdentifier": "123"}]}


def test_native_dispatch_requires_stream_sequence_with_exact_synthetic_key():
    context = {"functionArn": "function", "condition": "RetryAttemptsExhausted", "requestId": "request"}
    batch = {"streamArn": "stream", "batchSize": 1, "startSequenceNumber": "123", "endSequenceNumber": "123",
             "shardId": "shardId-probe"}
    sequence = {"SequenceNumber": "123", "Keys": {"doc_id": {"S": "doc-probe"}}, "NewImage": {"dispatch_id": {"N": "1"}}}
    api = SimpleNamespace(get_shard_iterator=lambda **kw: {"ShardIterator": "i"},
                          get_records=lambda **kw: {"Records": [{"dynamodb": sequence}]})
    payload = {"Body": json.dumps({"requestContext": context, "DDBStreamBatchInfo": batch})}
    assert ops.trace_dispatch(api, "stream", "function", payload, "doc-probe")["sequence"] == "123"
    assert ops.trace_dispatch(api, "stream", "function", payload, "foreign") is None
    assert ops.trace_dispatch(api, "other-stream", "function", payload, "doc-probe") is None


def test_document_dlq_rejects_direct_send_and_other_source():
    payload = ops.source_message("a" * 32)
    assert ops.native_document({"Body": payload, "Attributes": {"DeadLetterQueueSourceArn": "source"}}, "source", payload)
    assert not ops.native_document({"Body": payload, "Attributes": {"DeadLetterQueueSourceArn": "other"}}, "source", payload)
    assert not ops.native_document({"Body": payload}, "source", payload)


def test_native_document_fixture_preserves_worker_failure_signal():
    documents = SimpleNamespace(get_item=lambda **kwargs: {})
    service = SimpleNamespace(docs=documents)
    assert batch(service, {"Records": [{"body": ops.source_message("b" * 32), "messageId": "probe"}]}) == {
        "batchItemFailures": [{"itemIdentifier": "probe"}]}


def test_sns_receipt_requires_exact_topic_alarm_recipient_and_window():
    topic = f"arn:aws:sns:{release.REGION}:{release.ACCOUNT}:topic"
    arn = f"arn:aws:cloudwatch:{release.REGION}:{release.ACCOUNT}:alarm:test"
    message = EmailMessage()
    message["From"] = "AWS Notifications <no-reply@sns.amazonaws.com>"
    message["To"] = "synthetic@example.invalid"
    message["Message-ID"] = "<synthetic@example.invalid>"
    message["Date"] = "Thu, 10 Dec 2026 02:01:00 +0000"
    message.set_content(json.dumps({
        "AlarmName": "test", "AlarmArn": arn, "AWSAccountId": release.ACCOUNT,
        "NewStateValue": "ALARM", "AlarmActions": [topic],
    }))
    raw = message.as_bytes()
    time = datetime(2026, 12, 10, 2, 0, tzinfo=timezone.utc)
    recipient = release.digest(b"synthetic@example.invalid")
    assert ops.verify_notification(raw, "test", topic, recipient, time, time) == release.digest(raw)
    with pytest.raises(RuntimeError, match="scope mismatch"):
        ops.verify_notification(raw, "test", topic + "other", recipient, time, time)
    with pytest.raises(RuntimeError, match="recipient"):
        ops.verify_notification(raw, "test", topic, "other", time, time)


def test_public_signup_only_operates_on_run_tagged_alias():
    run = "a" * 32
    assert identity.signup_alias(run, f"owner+ss1-{run}@example.invalid")
    assert not identity.signup_alias(run, "owner@example.invalid")
    assert not identity.signup_alias(run, f"owner+ss1-{run[:-1]}b@example.invalid")


def test_browser_assertion_demands_evidence_and_correct_page():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is unavailable")
    source = """
    import assert from 'node:assert/strict';
    import {checkBrowserAnswer} from './scripts/ss1_isolated_browser.mjs';
    const citation = {doc_id:'synthetic', page:1, excerpt:'Điều khoản trong 30 ngày kể từ ngày mua.'};
    const payload = {grounded:true, answer:'30 ngày', citations:[citation]};
    assert.equal(checkBrowserAnswer(payload,0,'synthetic'), true);
    assert.equal(checkBrowserAnswer(payload,0,'foreign'), false);
    citation.page = 2;
    assert.equal(checkBrowserAnswer(payload,0,'synthetic'), false);
    assert.equal(checkBrowserAnswer({grounded:false, citations:[], answer:'Unrelated'},1,'synthetic'), false);
    """
    subprocess.run([node, "--input-type=module", "-e", source], check=True, timeout=10)
