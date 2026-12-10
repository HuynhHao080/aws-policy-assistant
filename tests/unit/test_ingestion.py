import hashlib
import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier, Lock
from unittest.mock import Mock, patch

import pytest
from boto3.dynamodb.types import TypeSerializer
from botocore.exceptions import ClientError, EndpointConnectionError, ReadTimeoutError

from policy_assistant import app, ingestion, output_reconciliation as outputs, pipeline
from tests.unit.pdf_fixture import pdf_bytes
from tests.unit.test_documents import call, services, submit  # noqa: F401
from tests.unit.test_public_app import request


def upload(services, raw, filename="same.pdf", owner="alice", **options):
    status, session = request("/documents/upload-session", "POST", owner=owner, data={"filename": filename, **options})
    assert status == 200
    services[1].put_object(Bucket="test-policy-documents", Key=session["s3_key"], Body=raw, ContentType="application/pdf")
    return session


def row(services, doc_id):
    return services[0].get_item(Key={"doc_id": doc_id}, ConsistentRead=True).get("Item")


def work(doc_id, generation=None, message_id="synthetic-message", *, cleanup=False):
    body = {"doc_id": doc_id}
    if cleanup:
        body["cleanup"] = True
    if generation is not None:
        body["dispatch_id"] = generation
    return app.worker_handler({"Records": [{"messageId": message_id, "body": json.dumps(body)}]}, None)


@pytest.mark.parametrize("second_name", ["same.pdf", "renamed.pdf"])
def test_owner_reuses_identical_content_and_preserves_first_filename(services, second_name, caplog):
    raw = pdf_bytes("private test content")
    first = upload(services, raw)
    second = upload(services, raw, second_name)
    with patch.object(pipeline, "parse_document", wraps=pipeline.parse_document) as parse:
        assert submit(first) == (200, {"doc_id": first["doc_id"], "status": "pending"})
        before = row(services, first["doc_id"])
        assert submit(second) == (200, {"doc_id": first["doc_id"], "status": "pending", "deduplicated": True})
        assert submit(first)[0] == 200
        assert row(services, first["doc_id"]) == before
        assert work(second["doc_id"]) == work(first["doc_id"]) == work(first["doc_id"]) == {"batchItemFailures": []}
        assert parse.call_count == 1
    code, result = submit(second)
    assert code == 200 and result == {"doc_id": first["doc_id"], "status": "processed", "deduplicated": True}
    record = row(services, first["doc_id"])
    assert record["filename"] == "same.pdf"
    assert record["content_sha256"] == hashlib.sha256(raw).hexdigest()
    assert not row(services, second["doc_id"]).get("dispatch_id")
    status, payload = call("/documents")
    assert status == 200 and [doc["doc_id"] for doc in payload["documents"]] == [first["doc_id"]]
    for secret in (record["content_sha256"], record["ingestion_key"], "private test content", first["doc_id"]):
        assert secret not in caplog.text
    assert "ingestion_key" not in payload["documents"][0] and "content_sha256" not in payload["documents"][0]


def test_owner_scope_filename_and_explicit_separate_copy(services):
    raw = pdf_bytes()
    copies = [
        (upload(services, raw), "alice"),
        (upload(services, pdf_bytes("different content")), "alice"),
        (upload(services, raw, owner="bob"), "bob"),
        (upload(services, raw, keep_separate=True), "alice"),
    ]
    for session, owner in copies:
        assert submit(session, owner) == (200, {"doc_id": session["doc_id"], "status": "pending"})
    first, different, other, separate = [row(services, session["doc_id"]) for session, _ in copies]
    assert first["content_sha256"] == other["content_sha256"] == separate["content_sha256"]
    assert first["ingestion_key"] != other["ingestion_key"]
    assert first["content_sha256"] != different["content_sha256"]
    assert "ingestion_key" not in separate
    assert submit(copies[0][0], "bob")[0] == 404
    assert call(f"/documents/{first['doc_id']}/status", user="bob")[0] == 404
    assert request("/documents/upload-session", "POST", data={"keep_separate": "true"})[0] == 400


@pytest.mark.parametrize("same_session", [False, True])
def test_concurrent_submissions_have_one_outbox_record(services, same_session):
    raw = pdf_bytes()
    first = upload(services, raw)
    second = first if same_session else upload(services, raw)
    service = app._service()
    db = service.client("dynamodb")
    actual = db.transact_write_items
    ready, serial = Barrier(2), Lock()
    arrivals = set()

    def concurrent_transaction(**kwargs):
        marker_put = any(op.get("Put", {}).get("Item", {}).get("record_type") == {"S": "pdf_ingestion"}
                         for op in kwargs["TransactItems"])
        if marker_put:
            arrivals.add(kwargs["ClientRequestToken"])
            ready.wait(timeout=10)
        # Force the conditional-write race with a deterministic commit order in Moto.
        with serial:
            return actual(**kwargs)

    def send(session):
        return ingestion.submit(service, "alice", {"doc_id": session["doc_id"], "s3_key": session["s3_key"]})

    with patch.object(db, "transact_write_items", side_effect=concurrent_transaction):
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(send, (first, second)))
    assert len(arrivals) == 2
    assert results[0]["doc_id"] == results[1]["doc_id"]
    assert sum("dispatch_id" in row(services, doc) for doc in {first["doc_id"], second["doc_id"]}) == 1


def test_lost_commit_response_is_recovered_by_repeating_submit(services):
    session = upload(services, pdf_bytes())
    service = app._service()
    client = service.client("dynamodb")
    actual = client.transact_write_items

    def lose_response(**kwargs):
        actual(**kwargs)
        raise EndpointConnectionError(endpoint_url="https://synthetic.invalid")

    with patch.object(client, "transact_write_items", side_effect=lose_response):
        with pytest.raises(EndpointConnectionError):
            ingestion.submit(service, "alice", session)
    before = row(services, session["doc_id"])
    assert submit(session) == (200, {"doc_id": session["doc_id"], "status": "pending"})
    assert row(services, session["doc_id"]) == before


def test_deleted_document_releases_claim_without_deleting_replacement_objects(services):
    raw = pdf_bytes()
    first = upload(services, raw)
    second = upload(services, raw)
    submit(first)
    submit(second)
    old_id = first["doc_id"]
    marker = row(services, old_id)["ingestion_key"]
    assert call(f"/documents/{old_id}", "DELETE")[0] == 200
    replacement = upload(services, raw)
    assert submit(replacement)[1]["doc_id"] == replacement["doc_id"]
    assert work(old_id) == work(old_id) == {"batchItemFailures": []}
    assert row(services, marker)["target_id"] == replacement["doc_id"]
    assert "content_sha256" not in row(services, old_id)
    assert submit(second)[0] == 409
    assert work(replacement["doc_id"]) == {"batchItemFailures": []}
    assert row(services, replacement["doc_id"])["status"] == "processed"


def test_live_lease_stale_message_and_bounded_retry(services, caplog):
    session = upload(services, pdf_bytes())
    doc_id = session["doc_id"]
    submit(session)
    generation = row(services, doc_id)["dispatch_id"]
    with patch.object(pipeline, "parse_document", side_effect=RuntimeError("private provider error")) as parse:
        assert work(doc_id, "stale") == {"batchItemFailures": []}
        assert parse.call_count == 0
        expires = int(time.time()) + 1000
        stale_update = (datetime.now(timezone.utc) - timedelta(minutes=20)).isoformat()
        services[0].update_item(Key={"doc_id": doc_id}, UpdateExpression="SET #s=:state, lease_until=:lease, updated_at=:stamp",
                                ExpressionAttributeNames={"#s": "status"},
                                ExpressionAttributeValues={":state": "processing", ":lease": expires, ":stamp": stale_update})
        assert work(doc_id, generation) == {"batchItemFailures": []}
        assert app.maintenance_handler({}, None) == {"recovered": 0}
        services[0].update_item(Key={"doc_id": doc_id}, UpdateExpression="SET lease_until=:lease",
                                ExpressionAttributeValues={":lease": int(time.time()) - 1})
        assert app.maintenance_handler({}, None) == {"recovered": 1}
        generation = row(services, doc_id)["dispatch_id"]
        assert work(doc_id, generation)["batchItemFailures"]
        assert work(doc_id, generation)["batchItemFailures"]
        assert work(doc_id, generation) == work(doc_id, generation) == {
            "batchItemFailures": [{"itemIdentifier": "synthetic-message"}],
        }
        assert work(doc_id, "stale") == {"batchItemFailures": []}
        assert work(doc_id) == {"batchItemFailures": [{"itemIdentifier": "synthetic-message"}]}
        assert parse.call_count == 3
    record = row(services, doc_id)
    assert record["status"] == "failed" and record["error_code"] == "processing_retry_limit"
    assert submit(session)[1]["status"] == "failed"
    assert "private provider error" not in caplog.text and doc_id not in caplog.text
    retry = upload(services, pdf_bytes())
    assert submit(retry)[1]["doc_id"] == retry["doc_id"]
    assert work(retry["doc_id"]) == {"batchItemFailures": []}


@pytest.mark.parametrize("recover_before_last_receive", [True, False])
def test_hard_timeout_preserves_native_redrive_generation(services, recover_before_last_receive):
    class HardTimeout(BaseException):
        pass

    session = upload(services, pdf_bytes())
    assert submit(session)[0] == 200
    doc_id = session["doc_id"]
    generation = row(services, doc_id)["dispatch_id"]
    failed = {"batchItemFailures": [{"itemIdentifier": "synthetic-message"}]}
    for attempt in range(1, 4):
        with patch.object(pipeline, "parse_document", side_effect=HardTimeout), pytest.raises(HardTimeout):
            work(doc_id, generation)
        assert row(services, doc_id)["attempts"] == attempt
        assert work(doc_id, generation, "duplicate-message") == {"batchItemFailures": []}
        assert work(doc_id, generation) == failed
        services[0].update_item(
            Key={"doc_id": doc_id}, UpdateExpression="SET lease_until=:lease, updated_at=:stamp",
            ExpressionAttributeValues={":lease": int(time.time()) - 1,
                                       ":stamp": (datetime.now(timezone.utc) - timedelta(minutes=20)).isoformat()},
        )
        if attempt != 3 or recover_before_last_receive:
            assert app.maintenance_handler({}, None) == {"recovered": 1}
            assert row(services, doc_id)["dispatch_id"] == generation
        if attempt != 3:
            assert row(services, doc_id)["status"] == "pending"
    # This checks Lambda's failure response for a delivery, not broker delivery counts.
    assert work(doc_id, generation) == failed
    assert work(doc_id, generation, "duplicate-message") == {"batchItemFailures": []}
    assert work(doc_id, "different-generation") == {"batchItemFailures": []}
    assert row(services, doc_id)["status"] == "failed"
    assert row(services, doc_id)["error_code"] == "processing_retry_limit"


def test_recovery_stops_waiting_for_a_delivery_that_never_returns(services):
    session = upload(services, pdf_bytes())
    assert submit(session)[0] == 200
    doc_id = session["doc_id"]
    generation = row(services, doc_id)["dispatch_id"]
    with patch.object(pipeline, "parse_document", side_effect=RuntimeError("mock transient error")):
        assert work(doc_id, generation)["batchItemFailures"]
    services[0].update_item(
        Key={"doc_id": doc_id},
        UpdateExpression="SET updated_at=:stamp",
        ExpressionAttributeValues={":stamp": (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()},
    )
    assert app.maintenance_handler({}, None) == {"recovered": 1}
    current = row(services, doc_id)
    assert current["status"] == "failed" and current["dispatch_id"] == generation and current["attempts"] == 1
    assert work(doc_id, generation)["batchItemFailures"]
    assert work(doc_id, generation, "duplicate-message") == {"batchItemFailures": []}
    assert app.maintenance_handler({}, None) == {"recovered": 0}



def test_legacy_delivery_is_reissued_once_without_rotating_the_dispatch(services):
    session = upload(services, pdf_bytes())
    assert submit(session)[0] == 200
    doc_id = session["doc_id"]
    services[0].update_item(
        Key={"doc_id": doc_id}, UpdateExpression="SET attempts=:one, updated_at=:old",
        ExpressionAttributeValues={":one": 1, ":old": (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()},
    )
    old = row(services, doc_id)
    assert app.maintenance_handler({}, None) == {"recovered": 1}
    new = row(services, doc_id)
    assert new["dispatch_id"] == old["dispatch_id"]
    assert new["legacy_retry_reissued"] is True
    assert new["status"] == "pending" and new["attempts"] == 1

    serialize = TypeSerializer().serialize
    image = lambda item: {key: serialize(value) for key, value in item.items()}
    def dispatch(before, after):
        record = {"eventName": "MODIFY", "dynamodb": {
            "SequenceNumber": "legacy-recovery", "OldImage": image(before), "NewImage": image(after),
        }}
        assert app.dispatch_handler({"Records": [record]}, None) == {"batchItemFailures": []}

    dispatch(old, new)
    dispatch(new, new)
    messages = services[2].receive_message(QueueUrl=services[3], MaxNumberOfMessages=10)["Messages"]
    assert len(messages) == 1
    generation = new["dispatch_id"]
    assert json.loads(messages[0]["Body"]) == {"doc_id": doc_id, "dispatch_id": generation}
    assert work(doc_id, generation, messages[0]["MessageId"]) == {"batchItemFailures": []}
    assert row(services, doc_id)["status"] == "processed"


def test_worker_reclaims_processing_document_without_lease(services):
    session = upload(services, pdf_bytes())
    doc_id = session["doc_id"]
    submit(session)
    generation = row(services, doc_id)["dispatch_id"]
    services[0].update_item(
        Key={"doc_id": doc_id},
        UpdateExpression="SET #s=:processing REMOVE lease_until",
        ExpressionAttributeNames={"#s": "status"},
        ExpressionAttributeValues={":processing": "processing"},
    )

    assert work(doc_id, generation) == {"batchItemFailures": []}
    assert row(services, doc_id)["status"] == "processed"
    assert work(doc_id, generation) == {"batchItemFailures": []}
    assert row(services, doc_id)["attempts"] == 1


def test_permanent_pdf_failure_is_acknowledged_without_reprocessing(services):
    session = upload(services, pdf_bytes())
    doc_id = session["doc_id"]
    assert submit(session)[0] == 200
    generation = row(services, doc_id)["dispatch_id"]
    with patch.object(pipeline, "parse_document", side_effect=pipeline.Problem(422, "invalid_pdf")) as parse:
        assert work(doc_id, generation) == work(doc_id, generation) == {"batchItemFailures": []}
        parse.assert_called_once()
    assert row(services, doc_id)["error_code"] == "invalid_pdf"


@pytest.mark.parametrize("lease", ["missing", "active", "expires-now"])
def test_owner_deletion_uses_recovery_lease_boundary(services, monkeypatch, lease):
    session = upload(services, pdf_bytes())
    doc_id = session["doc_id"]
    assert submit(session)[0] == 200
    original = row(services, doc_id)
    clock = int(time.time())
    monkeypatch.setattr(time, "time", lambda: clock)
    changes = {**original, "status": "processing", "job_id": "stale-worker"}
    if lease != "missing":
        changes["lease_until"] = clock + (1 if lease == "active" else 0)
    services[0].put_item(Item=changes)
    assert request(f"/documents/{doc_id}", "DELETE", owner="bob")[0] == 404
    status, _ = request(f"/documents/{doc_id}", "DELETE")
    if lease == "active":
        assert status == 409 and row(services, doc_id)["status"] == "processing"
    else:
        assert status == 200 and row(services, doc_id)["status"] == "deleting"
        assert "job_id" not in row(services, doc_id)
        assert work(doc_id, original["dispatch_id"]) == {"batchItemFailures": []}
        assert row(services, doc_id)["status"] == "deleting"
        assert work(doc_id, row(services, doc_id)["dispatch_id"]) == {"batchItemFailures": []}
        assert row(services, doc_id)["status"] == "deleted"


def test_expired_worker_cannot_restore_pending_after_deletion_takes_ownership(services):
    session = upload(services, pdf_bytes())
    doc_id = session["doc_id"]
    assert submit(session)[0] == 200
    generation = row(services, doc_id)["dispatch_id"]

    def fail_after_deletion(*args):
        services[0].update_item(Key={"doc_id": doc_id}, UpdateExpression="REMOVE lease_until")
        assert request(f"/documents/{doc_id}", "DELETE")[0] == 200
        raise RuntimeError("simulated provider timeout after lease expiry")

    with patch.object(pipeline, "parse_document", side_effect=fail_after_deletion):
        assert work(doc_id, generation) == {"batchItemFailures": []}
    assert row(services, doc_id)["status"] == "deleting"
    assert row(services, doc_id)["dispatch_id"] != generation


def deliver_reconciliation(services, doc_id, *, expire_lease=False):
    assert row(services, doc_id)["status"] == outputs.STATE
    update = "SET updated_at=:at"
    values = {":at": (datetime.now(timezone.utc) - timedelta(days=3)).isoformat()}
    if expire_lease:
        update += ", cleanup_lease_until=:lease"
        values[":lease"] = int(time.time()) - 1
    services[0].update_item(Key={"doc_id": doc_id}, UpdateExpression=update, ExpressionAttributeValues=values)
    assert app.maintenance_handler({}, None) == {"recovered": 1}
    return work(doc_id, row(services, doc_id)["dispatch_id"], "reconciliation-message", cleanup=True)


def finish_reconciliation(services, doc_id, *, max_calls=5):
    for _ in range(max_calls):
        if row(services, doc_id)["status"] == "deleted":
            return
        assert deliver_reconciliation(services, doc_id) == {"batchItemFailures": []}
    pytest.fail("Reconciliation did not close after a proven terminal PUT result")


@pytest.mark.parametrize("delete_during", ["parsing", "output_writes", "cleanup_error", "ambiguous_put",
                                           "pending_delete", "account_delete"])
def test_worker_does_not_leave_output_versions_after_deletion(services, monkeypatch, delete_during):
    session = upload(services, pdf_bytes())
    doc_id = session["doc_id"]
    assert submit(session)[0] == 200
    generation = row(services, doc_id)["dispatch_id"]
    service = app._service()
    s3 = services[1]
    service._clients["s3"] = s3
    service._clients["s3-output"] = s3
    service._clients["s3-reconcile"] = s3
    monkeypatch.setattr(app, "_service", lambda: service)
    if delete_during == "account_delete":
        service._clients["cognito-idp"] = Mock()
        monkeypatch.setenv("USER_POOL_ID", "offline-test-pool")
    parse = pipeline.parse_document
    put = s3.put_object
    delete = s3.delete_objects
    fail_cleanup = False
    delayed_puts = []

    def complete_deletion():
        services[0].update_item(Key={"doc_id": doc_id}, UpdateExpression="REMOVE lease_until")
        if delete_during == "account_delete":
            assert request("/account/delete", "POST", data={"confirmation": "DELETE"}, claims={"cognito:username": "alice"})[0] == 200
            assert work("account-alice") == {"batchItemFailures": []}
        else:
            assert request(f"/documents/{doc_id}", "DELETE")[0] == 200
            if delete_during == "pending_delete":
                pipeline.purge_files(service, doc_id)
                return
            assert work(doc_id, row(services, doc_id)["dispatch_id"]) == {"batchItemFailures": []}
        expected = "deleted" if delete_during == "parsing" else outputs.STATE
        assert row(services, doc_id)["status"] == expected
        assert request(f"/documents/{doc_id}/status")[0] in (404, 410)

    def delete_then_return(*args):
        result = parse(*args)
        complete_deletion()
        return result

    def delete_before_put(**kwargs):
        nonlocal fail_cleanup
        if kwargs["Key"].endswith("/extraction.json"):
            complete_deletion()
            if delete_during == "cleanup_error":
                fail_cleanup = True
            if delete_during in {"cleanup_error", "ambiguous_put", "pending_delete", "account_delete"}:
                delayed_puts.append(kwargs.copy())
                raise ReadTimeoutError(endpoint_url="https://storage.fixture.invalid")
        return put(**kwargs)

    def fail_cleanup_once(**kwargs):
        nonlocal fail_cleanup
        if fail_cleanup:
            fail_cleanup = False
            return {"Errors": [{"Code": "ServiceUnavailable"}]}
        return delete(**kwargs)

    if delete_during == "parsing":
        monkeypatch.setattr(pipeline, "parse_document", delete_then_return)
    else:
        monkeypatch.setattr(s3, "put_object", delete_before_put)
        monkeypatch.setattr(s3, "delete_objects", fail_cleanup_once)
    if delete_during in {"cleanup_error", "ambiguous_put", "pending_delete", "account_delete"}:
        assert work(doc_id, generation)["batchItemFailures"]
        # Replay the exact request once. The original client timed out before S3 answered.
        payload, = delayed_puts
        if delete_during == "pending_delete":
            assert row(services, doc_id)["status"] == "deleting"
            assert work(doc_id, generation)["batchItemFailures"]
            assert work(doc_id, row(services, doc_id)["dispatch_id"]) == {"batchItemFailures": []}
        put(**payload)
        if delete_during == "cleanup_error":
            assert deliver_reconciliation(services, doc_id)["batchItemFailures"]
            tombstone = row(services, doc_id)
            assert any(intent.get("page") for intent in tombstone["output_intents"].values())
            assert deliver_reconciliation(services, doc_id, expire_lease=True) == {"batchItemFailures": []}
    else:
        assert work(doc_id, generation) == {"batchItemFailures": []}
    assert work(doc_id, generation) == {"batchItemFailures": []}
    finish_reconciliation(services, doc_id)
    assert row(services, doc_id)["status"] == "deleted"
    versions = s3.list_object_versions(Bucket="test-policy-documents", Prefix=f"documents/{doc_id}/")
    assert not versions.get("Versions") and not versions.get("DeleteMarkers")


def test_committed_outputs_survive_conditional_error_after_lost_confirmation(services, monkeypatch):
    raw = pdf_bytes()
    session = upload(services, raw)
    assert submit(session)[0] == 200
    doc_id = session["doc_id"]
    generation = row(services, doc_id)["dispatch_id"]
    update = app.document_table.update_item

    def lose_commit_reply(**kwargs):
        result = update(**kwargs)
        if kwargs["ExpressionAttributeValues"].get(":processed") == "processed":
            raise ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "UpdateItem")
        return result

    monkeypatch.setattr(app.document_table, "update_item", lose_commit_reply)
    assert work(doc_id, generation) == {"batchItemFailures": []}
    saved = row(services, doc_id)
    assert saved["status"] == "processed"
    pdf = services[1].get_object(Bucket="test-policy-documents", Key=saved["source_key"], VersionId=saved["source_version"])
    assert pdf["Body"].read() == raw
    assert request(f"/documents/{doc_id}/text")[0] == 200


def test_worker_reads_pinned_bytes_and_hashless_legacy_submissions_still_work(services):
    raw = pdf_bytes()
    first = upload(services, raw)
    submit(first)
    services[1].put_object(Bucket="test-policy-documents", Key=first["s3_key"],
                           Body=pdf_bytes("new object version"), ContentType="application/pdf")
    assert work(first["doc_id"]) == {"batchItemFailures": []}
    original = row(services, first["doc_id"])
    assert services[1].get_object(Bucket="test-policy-documents", Key=original["source_key"],
                                  VersionId=original["source_version"])["Body"].read() == raw
    second = upload(services, pdf_bytes("legacy owned file"))
    submit(second)
    services[0].update_item(Key={"doc_id": second["doc_id"]}, UpdateExpression="REMOVE content_sha256")
    assert work(second["doc_id"]) == {"batchItemFailures": []}
    assert row(services, second["doc_id"])["status"] == "processed"


@pytest.mark.parametrize("strict", [False, True])
def test_ocr_wait_consumes_dispatch_and_recovery_schedules_next_poll(services, monkeypatch, strict):
    raw = pdf_bytes()
    session = upload(services, raw, **({"require_version": True} if strict else {}))
    if strict:
        version = put_pdf(services, session, raw)
        put_pdf(services, session, pdf_bytes("later unapproved version"))
        assert submit_versioned(version_payload(session, version, raw))[0] == 200
    else:
        assert submit(session)[0] == 200
    doc_id = session["doc_id"]
    doc = row(services, doc_id)
    generation = doc["dispatch_id"]
    service = app._service()
    textract = Mock()
    textract.start_document_text_detection.return_value = {"JobId": "mocked-job"}
    textract.get_document_text_detection.return_value = {"JobStatus": "IN_PROGRESS"}
    service._clients["textract"] = textract
    monkeypatch.setattr(app, "_service", lambda: service)
    with patch.object(pipeline, "parse_document", return_value={"pages": 1, "chunks": []}):
        assert work(doc_id, generation) == work(doc_id, generation) == {"batchItemFailures": []}
    assert row(services, doc_id)["status"] == "ocr_pending"
    textract.start_document_text_detection.assert_called_once_with(
        DocumentLocation={"S3Object": {"Bucket": "test-policy-documents", "Name": doc["s3_key"],
                                       "Version": doc["s3_version"]}},
        ClientRequestToken=hashlib.sha256((doc_id + doc["s3_version"]).encode()).hexdigest(),
    )
    textract.get_document_text_detection.assert_not_called()
    stale = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    services[0].update_item(Key={"doc_id": doc_id}, UpdateExpression="SET updated_at=:stamp",
                            ExpressionAttributeValues={":stamp": stale})
    assert app.maintenance_handler({}, None) == {"recovered": 1}
    next_dispatch = row(services, doc_id)["dispatch_id"]
    assert next_dispatch != generation
    assert work(doc_id, next_dispatch) == work(doc_id, next_dispatch) == {"batchItemFailures": []}
    textract.get_document_text_detection.assert_called_once_with(JobId="mocked-job", MaxResults=1000)
    assert row(services, doc_id)["s3_version"] == doc["s3_version"]
    assert textract.start_document_text_detection.call_count == 1


def test_deletion_marker_blocks_ingestion_transaction_after_hashing(services, monkeypatch):
    session = upload(services, pdf_bytes())
    service = app._service()
    fingerprint = ingestion.pdf_fingerprint

    def start_delete(service, key):
        result = fingerprint(service, key)
        service.table("USAGE_TABLE_NAME").put_item(Item={"pk": "account#alice", "state": "deleting"})
        return result

    monkeypatch.setattr(ingestion, "pdf_fingerprint", start_delete)
    monkeypatch.setattr(app, "_service", lambda: service)
    assert submit(session)[0] == 410
    original = row(services, session["doc_id"])
    assert original["status"] == "awaiting_upload"
    assert "dispatch_id" not in original and "ingestion_key" not in original


def put_pdf(services, session, raw, content_type="application/pdf"):
    return services[1].put_object(Bucket="test-policy-documents", Key=session["s3_key"],
                                  Body=raw, ContentType=content_type)["VersionId"]


def version_payload(session, version, raw):
    return {"doc_id": session["doc_id"], "s3_key": session["s3_key"],
            "expected_version_id": version, "expected_sha256": hashlib.sha256(raw).hexdigest()}


def submit_versioned(payload, owner="alice"):
    return call("/documents/submit", "POST", owner, json.dumps(payload))


def test_strict_session_pins_exact_bytes_and_does_not_deduplicate(services):
    raw = pdf_bytes("first approved version")
    legacy = upload(services, raw)
    assert submit(legacy)[0] == 200
    strict = upload(services, raw, require_version=True)
    assert strict["require_version"] is True and strict["expires_in"] == 300
    assert 895 <= strict["submit_expires_at"] - time.time() <= 900
    doc_id = strict["doc_id"]
    stored = row(services, doc_id)
    assert stored["require_version"] is True and stored["submit_expires_at"] == strict["submit_expires_at"]
    approved = put_pdf(services, strict, raw)
    later_bytes = pdf_bytes("unapproved latest")
    latest = put_pdf(services, strict, later_bytes)
    assert submit(strict)[0] == 409
    assert submit_versioned({"doc_id": doc_id, "s3_key": strict["s3_key"], "require_version": False})[0] == 409
    assert submit_versioned(version_payload(legacy, approved, raw))[0] == 409

    payload = version_payload(strict, approved, raw)
    assert submit_versioned(payload) == (200, {"doc_id": doc_id, "status": "pending", "s3_version": approved})
    committed = row(services, doc_id)
    assert committed["s3_version"] == approved and committed["content_sha256"] == payload["expected_sha256"]
    assert committed["dispatch_id"] and "ingestion_key" not in committed
    assert submit_versioned(version_payload(strict, latest, later_bytes))[0] == 409
    assert submit_versioned({**payload, "expected_sha256": "0" * 64})[0] == 409
    assert row(services, doc_id) == committed
    assert work(doc_id, committed["dispatch_id"]) == {"batchItemFailures": []}
    processed = row(services, doc_id)
    assert processed["status"] == "processed" and processed["s3_version"] == approved
    source = services[1].get_object(Bucket="test-policy-documents", Key=processed["source_key"],
                                    VersionId=processed["source_version"])
    assert source["Body"].read() == raw
    assert submit_versioned(payload)[1] == {"doc_id": doc_id, "status": "processed", "s3_version": approved}
    assert row(services, doc_id) == processed


def test_strict_session_rejects_wrong_key_or_input_without_contacting_s3(services, monkeypatch):
    raw = pdf_bytes()
    session = upload(services, raw, require_version=True)
    doc_id = session["doc_id"]
    payload = version_payload(session, "opaque-id", raw)
    fingerprint = Mock(side_effect=AssertionError("validation must precede S3"))
    monkeypatch.setattr(ingestion, "pdf_fingerprint", fingerprint)
    assert request("/documents/upload-session", "POST", data={"require_version": "true"})[0] == 400
    assert submit_versioned({**payload, "s3_key": "quarantine/foreign/document"})[0] == 400
    for field in ("expected_version_id", "expected_sha256"):
        assert submit_versioned({k: v for k, v in payload.items() if k != field})[0] == 400
    for rejected_version in ("", "null", "\u00e9" * 513, 123, "\ud800"):
        assert submit_versioned({**payload, "expected_version_id": rejected_version})[0] == 400
    assert submit_versioned({**payload, "expected_sha256": "z" * 64})[0] == 400
    assert submit_versioned(payload, "bob")[0] == 404
    assert "dispatch_id" not in row(services, doc_id)
    fingerprint.assert_not_called()


@pytest.mark.parametrize(("content", "content_type", "wrong_hash", "status"), [
    ("pdf", "application/octet-stream", False, 400),
    ("not-pdf", "application/pdf", False, 400),
    ("empty", "application/pdf", False, 400),
    ("pdf", "application/pdf", True, 409),
])
def test_strict_session_rejects_bad_type_size_or_hash(services, content, content_type, wrong_hash, status):
    raw = {"pdf": pdf_bytes(), "not-pdf": b"invalid PDF", "empty": b""}[content]
    session = upload(services, pdf_bytes(), require_version=True)
    version = put_pdf(services, session, raw, content_type)
    payload = version_payload(session, version, b"wrong bytes" if wrong_hash else raw)
    assert submit_versioned(payload)[0] == status
    stored = row(services, session["doc_id"])
    assert stored["status"] == "awaiting_upload" and "dispatch_id" not in stored and "s3_version" not in stored


@pytest.mark.parametrize("delete_marker", [False, True])
def test_strict_submit_rejects_deleted_version_or_delete_marker_with_live_alternative(services, delete_marker):
    raw = pdf_bytes()
    session = upload(services, raw, require_version=True)
    version = put_pdf(services, session, raw)
    key = {"Bucket": "test-policy-documents", "Key": session["s3_key"]}
    if delete_marker:
        version = services[1].delete_object(**key)["VersionId"]
    else:
        services[1].delete_object(**key, VersionId=version)
    put_pdf(services, session, raw)
    assert submit_versioned(version_payload(session, version, raw))[0] == 409
    assert row(services, session["doc_id"])["status"] == "awaiting_upload"


def test_opaque_version_is_passed_to_both_reads_and_read_size_is_bounded():
    from io import BytesIO

    raw = b"%PDF-1.4"
    version = "3sL4kqt+relative/~%opaque=="
    s3 = Mock()
    s3.head_object.return_value = {"VersionId": version, "ContentType": "application/pdf", "ContentLength": len(raw)}
    service = Mock(bucket="test-policy-documents")
    service.client.return_value = s3

    stream = Mock(wraps=BytesIO(raw + b"x" * 65536))
    s3.get_object.return_value = {"VersionId": version, "Body": stream}
    with pytest.raises(ingestion.Problem, match="could not be verified"):
        ingestion.pdf_fingerprint(service, "quarantine/synthetic", version)
    params = {"Bucket": service.bucket, "Key": "quarantine/synthetic", "VersionId": version}
    s3.head_object.assert_called_once_with(**params)
    s3.get_object.assert_called_once_with(**params)
    stream.read.assert_called_once_with(len(raw) + 1)
    stream.close.assert_called_once()

    stream = Mock(wraps=BytesIO(raw))
    s3.get_object.return_value = {"VersionId": "changed", "Body": stream}
    with pytest.raises(ingestion.Problem, match="unavailable"):
        ingestion.pdf_fingerprint(service, "quarantine/synthetic", version)
    stream.read.assert_not_called()
    stream.close.assert_called_once()


@pytest.mark.parametrize("same_version", [False, True])
def test_versioned_concurrent_submits_commit_only_one_dispatch(services, same_version):
    raw = pdf_bytes()
    session = upload(services, raw, require_version=True)
    doc_id = session["doc_id"]
    other = pdf_bytes("different version")
    v1 = put_pdf(services, session, raw)
    v2 = v1 if same_version else put_pdf(services, session, other)
    payloads = (version_payload(session, v1, raw), version_payload(session, v2, raw if same_version else other))
    service = app._service()
    db = service.client("dynamodb")
    actual = db.transact_write_items
    at_commit, serial = Barrier(2), Lock()
    committed = []

    def commit(**kw):
        at_commit.wait(timeout=10)
        with serial:
            result = actual(**kw)
            committed.append(kw["ClientRequestToken"])
            return result

    def send(payload):
        try:
            return 200, ingestion.submit(service, "alice", payload)
        except ingestion.Problem as exc:
            return exc.status, {}

    with patch.object(db, "transact_write_items", side_effect=commit):
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(send, payloads))
    assert sorted(code for code, _ in results) == ([200, 200] if same_version else [200, 409])
    assert len(committed) == 1
    stored = row(services, doc_id)
    assert stored["dispatch_id"] and stored["attempts"] == 0 and "ingestion_key" not in stored
    for code, result in results:
        if code == 200:
            assert result["s3_version"] == stored["s3_version"]


@pytest.mark.parametrize("after_hash", [False, True])
def test_expired_uncommitted_strict_session_is_rejected_even_during_commit(services, monkeypatch, after_hash):
    raw = pdf_bytes()
    session = upload(services, raw, require_version=True)
    doc_id = session["doc_id"]
    version = put_pdf(services, session, raw)

    def expire():
        services[0].update_item(Key={"doc_id": doc_id}, UpdateExpression="SET submit_expires_at=:past",
                                ExpressionAttributeValues={":past": int(time.time()) - 1})

    actual = ingestion.pdf_fingerprint
    if after_hash:
        def hash_then_expire(*args):
            result = actual(*args)
            expire()
            return result
        monkeypatch.setattr(ingestion, "pdf_fingerprint", hash_then_expire)
    else:
        expire()
        monkeypatch.setattr(ingestion, "pdf_fingerprint", Mock(side_effect=AssertionError("expired session read S3")))
    code, body = submit_versioned(version_payload(session, version, raw))
    assert code == 409 and "expired" in body["message"]
    assert row(services, doc_id)["status"] == "awaiting_upload"
    assert "dispatch_id" not in row(services, doc_id)


def test_versioned_lost_commit_response_returns_same_version_after_expiry(services, monkeypatch):
    raw = pdf_bytes()
    session = upload(services, raw, require_version=True)
    doc_id = session["doc_id"]
    version = put_pdf(services, session, raw)
    payload = version_payload(session, version, raw)
    service = app._service()
    db = service.client("dynamodb")
    actual = db.transact_write_items

    def commit_then_lose_response(**kw):
        actual(**kw)
        raise EndpointConnectionError(endpoint_url="https://synthetic.invalid")

    with patch.object(db, "transact_write_items", side_effect=commit_then_lose_response):
        with pytest.raises(EndpointConnectionError):
            ingestion.submit(service, "alice", payload)
    services[0].update_item(Key={"doc_id": doc_id}, UpdateExpression="SET submit_expires_at=:past",
                            ExpressionAttributeValues={":past": int(time.time()) - 1})
    before = row(services, doc_id)
    fingerprint = Mock(side_effect=AssertionError("committed retry read S3"))
    monkeypatch.setattr(ingestion, "pdf_fingerprint", fingerprint)
    assert submit_versioned(payload) == (200, {"doc_id": doc_id, "status": "pending", "s3_version": version})
    assert row(services, doc_id) == before
    fingerprint.assert_not_called()


def test_strict_account_deletion_race_blocks_commit_after_hashing(services, monkeypatch):
    raw = pdf_bytes()
    session = upload(services, raw, require_version=True)
    doc_id = session["doc_id"]
    version = put_pdf(services, session, raw)
    actual = ingestion.pdf_fingerprint

    def hash_then_delete(service, key, expected_version):
        result = actual(service, key, expected_version)
        service.table("USAGE_TABLE_NAME").put_item(Item={"pk": "account#alice", "state": "deleting"})
        return result

    monkeypatch.setattr(ingestion, "pdf_fingerprint", hash_then_delete)
    assert submit_versioned(version_payload(session, version, raw))[0] == 410
    stored = row(services, doc_id)
    assert stored["status"] == "awaiting_upload" and "dispatch_id" not in stored


def test_delete_cannot_invalidate_a_concurrently_committed_duplicate_receipt(services, monkeypatch):
    raw = pdf_bytes()
    first = upload(services, raw)
    second = upload(services, raw)
    assert submit(first)[0] == 200
    replay = (200, {"doc_id": first["doc_id"], "status": "pending", "deduplicated": True})
    service = app._service()
    monkeypatch.setattr(app, "_service", lambda: service)
    owned = service.owned

    def submit_after_lookup(doc_id, owner):
        found = owned(doc_id, owner)
        assert found["status"] == "awaiting_upload"
        assert submit(second) == replay
        return found

    with patch.object(service, "owned", side_effect=submit_after_lookup):
        assert request("/documents/" + second["doc_id"], "DELETE")[0] == 409
    receipt = row(services, second["doc_id"])
    assert receipt["record_type"] == ingestion.RECEIPT and "dispatch_id" not in receipt
    assert receipt["duplicate_of"] == first["doc_id"]
    assert submit(second) == replay


def test_lease_loser_preserves_owner_failure_after_holder_sets_pending(services, monkeypatch):
    session = upload(services, pdf_bytes())
    assert submit(session)[0] == 200
    doc_id = session["doc_id"]
    generation = row(services, doc_id)["dispatch_id"]
    service = app._service()
    monkeypatch.setattr(app, "_service", lambda: service)
    update = service.docs.update_item
    update(
        Key={"doc_id": doc_id}, UpdateExpression="SET #s=:processing, delivery_message_id=:id, lease_until=:lease",
        ExpressionAttributeNames={"#s": "status"},
        ExpressionAttributeValues={":processing": "processing", ":id": "synthetic-message", ":lease": int(time.time()) + 90},
    )

    def fail_claim_after_worker_records_pending(**kwargs):
        try:
            return update(**kwargs)
        except ClientError:
            update(Key={"doc_id": doc_id}, UpdateExpression="SET #s=:pending REMOVE lease_until, job_id",
                   ExpressionAttributeNames={"#s": "status"}, ExpressionAttributeValues={":pending": "pending"})
            raise

    with patch.object(service.docs, "update_item", side_effect=fail_claim_after_worker_records_pending):
        assert work(doc_id, generation) == {"batchItemFailures": [{"itemIdentifier": "synthetic-message"}]}
    assert row(services, doc_id)["status"] == "pending"


def test_concurrent_delete_returns_existing_dispatch(services, monkeypatch):
    session = upload(services, pdf_bytes())
    assert submit(session)[0] == 200
    doc_id = session["doc_id"]
    path = "/documents/" + doc_id
    service = app._service()
    owned = service.owned
    monkeypatch.setattr(app, "_service", lambda: service)
    intermediate = []

    def delete_after_lookup(_doc_id, owner):
        snapshot = owned(_doc_id, owner)
        if not intermediate:
            intermediate.append(None)
            assert request(path, "DELETE") == (200, {"doc_id": doc_id, "status": "deleting"})
            intermediate[0] = row(services, doc_id)["dispatch_id"]
        return snapshot

    with patch.object(service, "owned", side_effect=delete_after_lookup):
        assert request(path, "DELETE") == (200, {"doc_id": doc_id, "status": "deleting"})
    assert row(services, doc_id)["dispatch_id"] == intermediate[0]


def test_ambiguous_put_recorded_before_deletion_retries_cleanup_after_tombstone(services, monkeypatch):
    session = upload(services, pdf_bytes())
    assert submit(session)[0] == 200
    doc_id = session["doc_id"]
    generation = row(services, doc_id)["dispatch_id"]
    service = app._service()
    s3 = services[1]
    original_put = s3.put_object
    service._clients["s3"] = s3
    service._clients["s3-output"] = s3
    service._clients["s3-reconcile"] = s3
    monkeypatch.setattr(app, "_service", lambda: service)

    delayed = []

    def timeout_second_put(**kwargs):
        if kwargs["Key"].endswith("/extraction.json"):
            delayed.append(kwargs.copy())
            raise ReadTimeoutError(endpoint_url="https://storage.fixture.invalid")
        return original_put(**kwargs)

    with patch.object(s3, "put_object", side_effect=timeout_second_put):
        assert work(doc_id, generation)["batchItemFailures"]
    pending = row(services, doc_id)
    assert pending["status"] == "pending" and pending["ambiguous_cleanup_message_id"] == "synthetic-message"

    assert request("/documents/" + doc_id, "DELETE")[0] == 200
    assert work(doc_id, generation)["batchItemFailures"]
    assert work(doc_id, row(services, doc_id)["dispatch_id"]) == {"batchItemFailures": []}
    assert row(services, doc_id)["status"] == outputs.STATE
    original_put(**delayed[0])
    assert work(doc_id, generation) == {"batchItemFailures": []}
    finish_reconciliation(services, doc_id)
    listing = s3.list_object_versions(Bucket="test-policy-documents", Prefix=f"documents/{doc_id}/")
    assert not listing.get("Versions") and not listing.get("DeleteMarkers")



def test_recovery_sweeps_put_that_completes_after_last_delivery(services, monkeypatch):
    session = upload(services, pdf_bytes())
    assert submit(session)[0] == 200
    doc_id = session["doc_id"]
    generation = row(services, doc_id)["dispatch_id"]
    service = app._service()
    s3 = services[1]
    original_put = s3.put_object
    service._clients["s3"] = s3
    service._clients["s3-output"] = s3
    service._clients["s3-reconcile"] = s3
    monkeypatch.setattr(app, "_service", lambda: service)
    delayed = []

    def timeout_output(**kwargs):
        if kwargs["Key"].endswith("/extraction.json"):
            delayed.append(kwargs)
            raise ReadTimeoutError(endpoint_url="https://storage.fixture.invalid")
        return original_put(**kwargs)

    with patch.object(s3, "put_object", side_effect=timeout_output):
        assert work(doc_id, generation)["batchItemFailures"]
    assert len(delayed) == 1
    assert request(f"/documents/{doc_id}", "DELETE")[0] == 200
    delete_generation = row(services, doc_id)["dispatch_id"]
    assert work(doc_id, delete_generation) == {"batchItemFailures": []}
    # The final old delivery has already reached its sweep. The remote write is still pending.
    work(doc_id, generation)
    assert not s3.list_object_versions(Bucket=service.bucket, Prefix=f"documents/{doc_id}/").get("Versions")

    assert deliver_reconciliation(services, doc_id) == {"batchItemFailures": []}
    unresolved = row(services, doc_id)
    assert unresolved["status"] == outputs.STATE and "expires_at" not in unresolved
    assert "owner_id" not in unresolved and "s3_key" not in unresolved and "size_bytes" not in unresolved
    assert any(not state["seen"] for state in unresolved["output_intents"].values())

    original_put(**delayed[0])
    finish_reconciliation(services, doc_id)
    assert not s3.list_object_versions(Bucket=service.bucket, Prefix=f"documents/{doc_id}/").get("Versions")
