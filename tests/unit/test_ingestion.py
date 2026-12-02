import hashlib
import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier, Lock
from unittest.mock import Mock, patch

import pytest
from botocore.exceptions import EndpointConnectionError

from policy_assistant import app, ingestion, pipeline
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


def work(doc_id, generation=None):
    body = {"doc_id": doc_id}
    if generation is not None:
        body["dispatch_id"] = generation
    return app.worker_handler({"Records": [{"messageId": "synthetic-message", "body": json.dumps(body)}]}, None)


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
        assert work(doc_id, generation) == work(doc_id, generation) == {"batchItemFailures": []}
        assert parse.call_count == 3
    record = row(services, doc_id)
    assert record["status"] == "failed" and record["error_code"] == "processing_retry_limit"
    assert submit(session)[1]["status"] == "failed"
    assert "private provider error" not in caplog.text and doc_id not in caplog.text
    retry = upload(services, pdf_bytes())
    assert submit(retry)[1]["doc_id"] == retry["doc_id"]
    assert work(retry["doc_id"]) == {"batchItemFailures": []}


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


def test_ocr_wait_consumes_dispatch_and_recovery_schedules_next_poll(services, monkeypatch):
    session = upload(services, pdf_bytes())
    submit(session)
    doc_id = session["doc_id"]
    generation = row(services, doc_id)["dispatch_id"]
    service = app._service()
    textract = Mock()
    textract.start_document_text_detection.return_value = {"JobId": "mocked-job"}
    textract.get_document_text_detection.return_value = {"JobStatus": "IN_PROGRESS"}
    service._clients["textract"] = textract
    monkeypatch.setattr(app, "_service", lambda: service)
    with patch.object(pipeline, "parse_document", return_value={"pages": 1, "chunks": []}):
        assert work(doc_id, generation) == work(doc_id, generation) == {"batchItemFailures": []}
    assert row(services, doc_id)["status"] == "ocr_pending"
    textract.start_document_text_detection.assert_called_once()
    textract.get_document_text_detection.assert_not_called()
    stale = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    services[0].update_item(Key={"doc_id": doc_id}, UpdateExpression="SET updated_at=:stamp",
                            ExpressionAttributeValues={":stamp": stale})
    assert app.maintenance_handler({}, None) == {"recovered": 1}
    next_dispatch = row(services, doc_id)["dispatch_id"]
    assert next_dispatch != generation
    assert work(doc_id, next_dispatch) == work(doc_id, next_dispatch) == {"batchItemFailures": []}
    textract.get_document_text_detection.assert_called_once()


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
