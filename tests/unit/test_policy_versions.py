import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Lock

import pytest

from policy_assistant import app, policy_admin, policy_versions
from scripts.migrate_policy_versions import backfill
from tests.unit.policy_workflow import approve_draft, publish_draft
from tests.unit.test_documents import services, session, submit  # noqa: F401
from tests.unit.test_public_app import ai, request, run_worker  # noqa: F401


PATH = "/admin/policies/VERSIONED"
PUBLIC = "/policies/VERSIONED"
EDITOR = {"cognito:groups": ["policy-editors"]}
APPROVER = {"cognito:groups": ["policy-approvers"]}
PUBLISHER = {"cognito:groups": ["policy-publishers"]}
FIELDS = {"title": "Refund policy", "category": "Support", "content": "1. Refund requests must be made within 30 days.", "keywords": ["refund"]}


def mutation(action, revision=None, fields=None, owner="alice", claims=EDITOR):
    data = {"action": action, "expected_revision": revision}
    if fields is not None:
        data["draft"] = fields
    return request(PATH, "PATCH", owner=owner, claims=claims, data=data)


def saved(fields=FIELDS, revision=None):
    status, record = mutation("save_draft", revision, fields)
    assert status == 200, record
    return record


def publish(fields=FIELDS, revision=None):
    status, result = publish_draft(PATH, saved(fields, revision)["revision"])
    assert status == 200, result
    return result


def test_approval_binds_exact_draft_and_rejects_self_approval(services):
    draft = saved()
    assert mutation("publish", draft["revision"], claims=PUBLISHER)[0] == 409
    status, review = mutation("submit_review", draft["revision"])
    assert status == 200
    assert mutation("approve", review["revision"], claims=APPROVER)[0] == 403
    assert mutation("approve", review["revision"], owner="reviewer", claims=PUBLISHER)[0] == 403
    status, approved = mutation("approve", review["revision"], owner="reviewer", claims=APPROVER)
    assert status == 200 and approved["draft_state"] == "approved"
    changed = saved(dict(FIELDS, content="Modified"), approved["revision"])
    assert changed["draft_version_id"] != approved["draft_version_id"]
    assert mutation("publish", approved["revision"], claims=PUBLISHER)[0] == 409
    assert mutation("publish", changed["revision"], claims=PUBLISHER)[0] == 409
    assert request(PATH, "PUT", claims={"cognito:groups": ["policy-editors", "policy-publishers"]}, data=FIELDS)[0] == 409


def test_concurrent_publication_creates_one_snapshot_and_one_head(services, monkeypatch):
    draft = saved()
    approval = approve_draft(PATH, draft["revision"])
    service = app._service()
    client = service.client("dynamodb")
    original = client.transact_write_items
    ready, transaction = Barrier(2), Lock()

    def concurrent(**kwargs):
        if any(op.get("Put", {}).get("TableName") == "TestPolicyVersions" for op in kwargs["TransactItems"]):
            ready.wait(timeout=10)
        with transaction:
            return original(**kwargs)

    monkeypatch.setattr(app, "_service", lambda: service)
    monkeypatch.setattr(client, "transact_write_items", concurrent)
    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = list(pool.map(lambda actor: mutation("publish", approval["revision"], owner=actor, claims=PUBLISHER)[0],
                                 ("publisher-one", "publisher-two")))
    assert sorted(statuses) == [200, 409]
    rows = policy_versions.versions_table(service).scan()["Items"]
    assert len(rows) == 1 and rows[0]["version_id"] == draft["draft_version_id"]
    assert rows[0]["approval"]["actor"] == "independent-approver"
    assert request(PATH, claims=EDITOR)[1]["current_version_id"] == rows[0]["version_id"]


def test_historical_lookup_pagination_retirement_and_data_integrity(services):
    first = publish()
    second = publish(dict(FIELDS, content="Refund within 20 days."), first["revision"])
    old_id = first["current_version_id"]
    new_id = second["current_version_id"]
    assert old_id != new_id
    status, old = request(PUBLIC, params={"version_id": old_id})
    assert status == 200 and old["content"] == FIELDS["content"] and old["publication_state"] == "superseded"
    assert "approval" not in old and "author" not in old
    assert request(PATH, params={"history": "true"})[0] == 403
    status, page = request(PATH, claims=EDITOR, params={"history": "true", "limit": "1"})
    assert status == 200 and page["versions"][0]["version_id"] == new_id
    assert "content" not in page["versions"][0]
    next_page = request(PATH, claims=EDITOR, params={"history": "true", "limit": "1", "next_token": page["next_token"]})[1]
    assert next_page["versions"][0]["version_id"] == old_id
    assert request("/policies/OTHER", params={"version_id": old_id})[0] == 404
    table = policy_versions.versions_table(app._service())
    before = table.get_item(Key={"policy_id": "VERSIONED", "version_id": old_id})["Item"]
    assert request(PATH, "DELETE", claims={"cognito:groups": ["policy-editors", "policy-publishers"]})[0] == 200
    assert request(PUBLIC, params={"version_id": old_id})[0] == 404
    assert request(PATH, claims=EDITOR, params={"version_id": old_id})[1]["content"] == FIELDS["content"]
    assert mutation("save_draft", fields=FIELDS)[0] == 409
    assert table.get_item(Key={"policy_id": "VERSIONED", "version_id": old_id})["Item"] == before
    table.update_item(Key={"policy_id": "VERSIONED", "version_id": old_id}, UpdateExpression="SET content_checksum=:bad",
                      ExpressionAttributeValues={":bad": "bad"})
    assert request(PATH, claims=EDITOR, params={"version_id": old_id})[0] == 404


def test_temporal_resolution_uses_business_dates_and_publication_day(services, monkeypatch):
    monkeypatch.setattr(policy_admin, "now", lambda: "2026-10-31T16:59:00+00:00")
    monkeypatch.setattr(policy_versions, "today", lambda: "2026-11-16")
    first = publish(dict(FIELDS, effective_from="2026-11-01", effective_until="2026-11-06"))
    monkeypatch.setattr(policy_admin, "now", lambda: "2026-11-03T17:05:00+00:00")
    second = publish(dict(FIELDS, content="Refund within 20 days.", effective_from="2026-11-04"), first["revision"])
    assert request(PUBLIC, params={"effective_on": "2026-10-31"})[0] == 404
    assert request(PUBLIC, params={"effective_on": "2026-11-03"})[1]["version_id"] == first["current_version_id"]
    assert request(PUBLIC, params={"effective_on": "2026-11-04"})[1]["version_id"] == second["current_version_id"]
    assert request(PUBLIC, params={"effective_on": "2026-02-30"})[0] == 400
    assert request(PUBLIC, params={"effective_on": "2100-01-01"})[0] == 400


def test_archive_gap_survives_republication_and_blocks_historical_ask(services, ai, monkeypatch):
    monkeypatch.setattr(policy_versions, "today", lambda: "2026-11-16")
    monkeypatch.setattr(policy_admin, "now", lambda: "2026-11-01T00:00:00+00:00")
    first = publish()
    monkeypatch.setattr(policy_admin, "now", lambda: "2026-11-06T17:30:00+00:00")
    status, archived = mutation("archive", first["revision"], claims=PUBLISHER)
    assert status == 200
    monkeypatch.setattr(policy_admin, "now", lambda: "2026-11-09T00:00:00+00:00")
    second = publish(dict(FIELDS, content="Refund within 20 days."), archived["revision"])
    assert request(PUBLIC, params={"effective_on": "2026-11-06"})[1]["version_id"] == first["current_version_id"]
    assert request(PUBLIC, params={"effective_on": "2026-11-07"})[0] == 404
    assert request(PUBLIC, params={"effective_on": "2026-11-09"})[1]["version_id"] == second["current_version_id"]
    body = {"question":"Refund deadline?", "source_scope":"policies", "policy_id":"VERSIONED"}
    assert request("/ask", "POST", data={**body, "effective_on":"2026-11-07"})[0] == 404
    assert ai.calls == []
    status, answer = request("/ask", "POST", data={**body, "effective_on":"2026-11-06"})
    assert status == 200 and answer["source_effective_on"] == "2026-11-06"
    assert answer["citations"][0]["policy_version_id"] == first["current_version_id"]


def test_legacy_backfill_is_idempotent_and_read_only_for_head(services):
    head = {"policy_id": "VERSIONED", "publication_state": "published", "published_at": "2026-10-01T00:00:00+00:00", **FIELDS}
    app.table.put_item(Item=head)
    service = app._service()
    legacy = policy_versions.legacy_snapshot(head)
    assert request(PUBLIC, params={"version_id": legacy["version_id"]})[1]["content"] == FIELDS["content"]
    assert backfill(service, "VERSIONED") == "ready"
    assert backfill(service, "VERSIONED", apply=True) == "written"
    assert backfill(service, "VERSIONED", apply=True) == "present"
    assert app.table.get_item(Key={"policy_id": "VERSIONED"})["Item"] == head
    new = publish(dict(FIELDS, content="New approved version."), "legacy")
    assert new["current_version_id"] != legacy["version_id"]
    assert request(PUBLIC, params={"version_id": legacy["version_id"]})[1]["content"] == FIELDS["content"]


def test_mocked_answer_keeps_original_policy_evidence_after_republication(services, ai, caplog, monkeypatch):
    monkeypatch.setenv("REQUIRE_PUBLISHED_POLICIES", "true")
    first = publish()
    status, answer = request("/ask", "POST", data={"question": "Refund deadline?", "source_scope": "policies"})
    assert status == 200, answer
    citation = answer["citations"][0]
    assert citation["policy_version_id"] == first["current_version_id"]
    assert citation["source_location"] == "chunk:1" and citation["section_id"] == "1" and citation["page"] is None
    assert citation["retrieved_at"] and citation["source_checksum"] not in json.dumps(ai.calls)
    publish(dict(FIELDS, content="Refund within 20 days."), first["revision"])
    history = request("/conversations")[1]["conversations"][0]
    assert history["citations"][0] == citation
    pinned = request(PUBLIC, params={"version_id": citation["policy_version_id"]})[1]
    assert pinned["content_checksum"] == citation["source_checksum"] and pinned["content"] == FIELDS["content"]
    assert citation["source_checksum"] not in caplog.text and FIELDS["content"] not in caplog.text


def test_pdf_evidence_is_version_pinned_and_stays_owner_scoped(services, ai):
    doc = session(services)
    submit(doc)
    run_worker(doc["doc_id"])
    status, answer = request("/ask", "POST", data={"question": "Refund deadline?", "source_scope": "documents",
                                                   "document_ids": [doc["doc_id"]]})
    assert status == 200
    citation = answer["citations"][0]
    assert citation["doc_id"] == doc["doc_id"] and "policy_version_id" not in citation
    assert citation["checksum_scope"] == "pdf" and citation["page"] == 1
    path = "/documents/" + doc["doc_id"] + "/text"
    params = {"page": "1", "extraction_version": citation["document_extraction_version"]}
    assert request(path, params=params)[1]["extraction_version"] == citation["document_extraction_version"]
    assert request(path, params=params, owner="bob")[0] == 404
    assert request(path, params={**params, "extraction_version": "different"})[0] == 404
    record = services[0].get_item(Key={"doc_id": doc["doc_id"]})["Item"]
    storage = services[1]
    storage.delete_object(Bucket="test-policy-documents", Key=record["extraction_key"], VersionId=record["extraction_version"])
    assert request(path, params=params)[0] == 404
    download = "/documents/" + doc["doc_id"] + "/download"
    query = {"source_version": citation["document_source_version"]}
    assert request(download, params=query)[0] == 200
    storage.delete_object(Bucket="test-policy-documents", Key=record["source_key"], VersionId=record["source_version"])
    assert request(download, params=query)[0] == 404


@pytest.mark.parametrize("version_field", ["source_version", "extraction_version"])
def test_pdf_version_change_during_generation_rejects_without_history(services, ai, monkeypatch, version_field):
    table, storage, _, _ = services
    doc = session(services)
    assert submit(doc)[0] == 200
    run_worker(doc["doc_id"])
    doc_key = {"doc_id": doc["doc_id"]}
    original = table.get_item(Key=doc_key)["Item"]
    assert original["status"] == "processed"

    converse = ai.converse

    def update_version_during_generation(**options):
        key = original[version_field.replace("_version", "_key")]
        bucket = "test-policy-documents"
        previous = storage.get_object(Bucket=bucket, Key=key, VersionId=original[version_field])
        with previous["Body"] as body:
            updated = storage.put_object(Bucket=bucket, Key=key, Body=body.read())
        assert updated["VersionId"] != original[version_field]
        table.update_item(
            Key=doc_key,
            UpdateExpression="SET #version = :version",
            ExpressionAttributeNames={"#version": version_field},
            ExpressionAttributeValues={":version": updated["VersionId"]},
        )
        return converse(**options)

    monkeypatch.setattr(ai, "converse", update_version_during_generation)
    status, _ = request("/ask", "POST", data={
        "question": "Refund deadline?",
        "source_scope": "documents",
        "document_ids": [doc["doc_id"]],
    })
    assert len(ai.calls) == 1
    assert status == 409
    assert request("/conversations")[1]["conversations"] == []
