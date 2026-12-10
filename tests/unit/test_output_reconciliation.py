
"""Offline write-ahead and recovery tests for SS1 requirement 17."""
import json
import time
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from boto3.dynamodb.types import TypeSerializer
from botocore.exceptions import ClientError, ReadTimeoutError

from policy_assistant import app, output_reconciliation as outputs
from tests.unit.test_ingestion import (
    deliver_reconciliation, finish_reconciliation, pdf_bytes, request, row, services, submit, upload, work,
)


class HardStop(BaseException):
    pass


@pytest.fixture
def target(services, monkeypatch):
    service = app._service()
    s3 = services[1]
    for name in ("s3", "s3-output", "s3-reconcile"):
        service._clients[name] = s3
    monkeypatch.setattr(app, "_service", lambda: service)
    session = upload(services, pdf_bytes())
    assert submit(session)[0] == 200
    doc_id = session["doc_id"]
    return s3, doc_id, row(services, doc_id)["dispatch_id"]


def delete(services, doc_id, *, expire=False):
    if expire:
        services[0].update_item(Key={"doc_id": doc_id}, UpdateExpression="SET lease_until=:lease",
                                ExpressionAttributeValues={":lease": int(time.time()) - 1})
    assert request(f"/documents/{doc_id}", "DELETE")[0] == 200
    assert work(doc_id, row(services, doc_id)["dispatch_id"], "delete-message") == {"batchItemFailures": []}
    assert request(f"/documents/{doc_id}/status", owner="alice")[0] == 404
    assert request(f"/documents/{doc_id}/status", owner="bob")[0] == 404


def attempt_one_put(services, target, *, remote_writes=False, hard_stop=False):
    s3, doc_id, generation = target
    original_put = s3.put_object
    captured = []

    def interrupt(**kwargs):
        operation, = row(services, doc_id)["output_intents"].items()
        key, intent = operation
        assert intent["generation"] == generation and not intent["seen"]
        assert outputs.output_key(doc_id, key) == kwargs["Key"]
        captured.append(kwargs.copy())
        if remote_writes:
            original_put(**kwargs)
        if hard_stop:
            raise HardStop()
        raise ReadTimeoutError(endpoint_url="https://storage.fixture.invalid")

    with patch.object(s3, "put_object", side_effect=interrupt):
        if hard_stop:
            with pytest.raises(HardStop):
                work(doc_id, generation)
        else:
            assert work(doc_id, generation)["batchItemFailures"]
    return captured[0]


@pytest.mark.parametrize("remote_writes", [False, True])
def test_hard_stop_preserves_pre_send_intent_and_only_evidence_can_retire_it(services, target, remote_writes):
    s3, doc_id, _ = target
    pending = attempt_one_put(services, target, remote_writes=remote_writes, hard_stop=True)
    delete(services, doc_id, expire=True)
    for _ in range(2):
        assert deliver_reconciliation(services, doc_id) == {"batchItemFailures": []}
        if row(services, doc_id)["status"] == "deleted":
            break
    if not remote_writes:
        durable = row(services, doc_id)
        assert durable["status"] == outputs.STATE and "expires_at" not in durable
        assert not any(intent["seen"] for intent in durable["output_intents"].values())
        s3.put_object(**pending)
    finish_reconciliation(services, doc_id)
    assert not s3.list_object_versions(Bucket="test-policy-documents", Prefix=pending["Key"]).get("Versions")


def test_definitive_provider_rejection_leaves_no_unresolved_intent(services, target):
    s3, doc_id, generation = target
    rejected = ClientError({"Error": {"Code": "AccessDenied"}, "ResponseMetadata": {"HTTPStatusCode": 403}}, "PutObject")
    with patch.object(s3, "put_object", side_effect=rejected):
        assert work(doc_id, generation)["batchItemFailures"]
    assert row(services, doc_id)["output_intents"] == {}
    delete(services, doc_id)
    assert row(services, doc_id)["status"] == "deleted"


def test_unacknowledged_version_deletion_replays_independent_of_empty_scan(services, target):
    s3, doc_id, _ = target
    pending = attempt_one_put(services, target)
    delete(services, doc_id)
    s3.put_object(**pending)
    original_delete = s3.delete_objects

    def commit_then_interrupt(**kwargs):
        original_delete(**kwargs)
        raise HardStop()

    with patch.object(s3, "delete_objects", side_effect=commit_then_interrupt), pytest.raises(HardStop):
        deliver_reconciliation(services, doc_id)
    staged = row(services, doc_id)
    assert any(intent.get("page") and intent["seen"] for intent in staged["output_intents"].values())
    assert deliver_reconciliation(services, doc_id, expire_lease=True) == {"batchItemFailures": []}
    finish_reconciliation(services, doc_id)


def test_pages_drain_versions_and_never_delete_sibling_or_other_tenant(services, target, monkeypatch):
    s3, doc_id, _ = target
    pending = attempt_one_put(services, target)
    delete(services, doc_id)
    monkeypatch.setattr(outputs, "MAX_PAGE", 2)
    for _ in range(5):
        s3.put_object(**{k: v for k, v in pending.items() if k != "IfNoneMatch"})
    s3.delete_object(Bucket=pending["Bucket"], Key=pending["Key"])
    sibling = pending["Key"] + "-unrelated"
    for suffix in ("", "-2", "-3"):
        s3.put_object(Bucket=pending["Bucket"], Key=sibling + suffix, Body=b"keep")
    active = upload(services, pdf_bytes("Other tenant body"), owner="bob")
    assert submit(active, "bob")[0] == 200
    active_id = active["doc_id"]
    assert work(active_id, row(services, active_id)["dispatch_id"]) == {"batchItemFailures": []}
    active_row = row(services, active_id)
    generation = row(services, doc_id).get("dispatch_id")
    assert work(active_id, generation, "stale-message") == {"batchItemFailures": []}
    finish_reconciliation(services, doc_id, max_calls=10)
    versions = s3.list_object_versions(Bucket=pending["Bucket"], Prefix=pending["Key"])
    assert not any(item["Key"] == pending["Key"] for field in ("Versions", "DeleteMarkers") for item in versions.get(field, []))
    assert s3.get_object(Bucket=pending["Bucket"], Key=sibling)["Body"].read() == b"keep"
    assert s3.get_object(Bucket=pending["Bucket"], Key=active_row["source_key"],
                         VersionId=active_row["source_version"])["Body"].read() == pdf_bytes("Other tenant body")


def test_duplicate_stream_delivery_and_old_generation_do_not_repeat_reconciliation(services, target):
    s3, doc_id, _ = target
    pending = attempt_one_put(services, target)
    delete(services, doc_id)
    expired = (datetime.now(timezone.utc) - timedelta(days=3)).isoformat()
    services[0].update_item(Key={"doc_id": doc_id}, UpdateExpression="SET updated_at=:at",
                            ExpressionAttributeValues={":at": expired})
    old = row(services, doc_id)
    assert app.maintenance_handler({}, None) == {"recovered": 1}
    current = row(services, doc_id)
    assert app.maintenance_handler({}, None) == {"recovered": 0}
    serialize = TypeSerializer().serialize
    def image(item):
        return {key: serialize(value) for key, value in item.items()}
    event = {"Records": [{"eventName": "MODIFY", "dynamodb": {
        "SequenceNumber": "recover-1", "OldImage": image(old), "NewImage": image(current),
    }}]}
    for _ in range(2):
        assert app.dispatch_handler(event, None) == {"batchItemFailures": []}
    first, duplicate = services[2].receive_message(QueueUrl=services[3], MaxNumberOfMessages=10)["Messages"]
    assert json.loads(first["Body"]) == {"doc_id": doc_id, "dispatch_id": current["dispatch_id"], "cleanup": True}
    # Queue latency can outlast the watchdog. The older cleanup delivery still services the current work.
    services[0].update_item(Key={"doc_id": doc_id}, UpdateExpression="SET updated_at=:at",
                            ExpressionAttributeValues={":at": expired})
    assert app.maintenance_handler({}, None) == {"recovered": 1}
    assert row(services, doc_id)["dispatch_id"] != current["dispatch_id"]
    s3.put_object(**pending)
    for message in (first, duplicate):
        body = json.loads(message["Body"])
        assert work(body["doc_id"], body["dispatch_id"], message["MessageId"], cleanup=body["cleanup"]) == {"batchItemFailures": []}
    assert "dispatch_id" not in row(services, doc_id)
    finish_reconciliation(services, doc_id)



def test_account_erasure_waits_for_preexisting_owner_free_tombstone(services, target, monkeypatch):
    s3, doc_id, _ = target
    pending = attempt_one_put(services, target)
    delete(services, doc_id)
    tombstone = row(services, doc_id)
    assert "owner_id" not in tombstone and "expires_at" not in tombstone
    assert tombstone["storage_cleanup_group"] == outputs.cleanup_group("alice")

    cognito = app._service().client("cognito-idp")
    pool = cognito.create_user_pool(PoolName="SyntheticCleanup")["UserPool"]["Id"]
    cognito.admin_create_user(UserPoolId=pool, Username="alice", MessageAction="SUPPRESS")
    monkeypatch.setenv("USER_POOL_ID", pool)
    action = {"confirmation": "DELETE"}
    claims = {"cognito:username": "alice"}
    assert request("/account/delete", "POST", data=action, claims=claims)[0] == 200
    job_id = "account-alice"
    assert work(job_id) == {"batchItemFailures": []}
    job = row(services, job_id)
    assert job["status"] == "deleting" and job["identity_deleted"] is True
    assert "username" not in job and "expires_at" not in job
    with pytest.raises(cognito.exceptions.UserNotFoundException):
        cognito.admin_get_user(UserPoolId=pool, Username="alice")
    assert request("/me")[0] == 410
    guard = app._service().table("USAGE_TABLE_NAME").get_item(Key={"pk": "account#alice"})["Item"]
    assert guard == {"pk": "account#alice", "state": "deleting"}
    assert request("/account/delete", "POST", data=action, claims=claims)[1]["status"] == "deleting"

    s3.put_object(**pending)
    finish_reconciliation(services, doc_id)
    assert work(job_id) == {"batchItemFailures": []}
    assert row(services, job_id)["status"] == "deleted"
    assert "storage_cleanup_group" not in row(services, doc_id)


def test_account_scan_checkpoints_instead_of_restarting_at_other_tenants(services, target, monkeypatch):
    _, doc_id, _ = target
    table = services[0]
    for index in range(27):
        table.put_item(Item={"doc_id": f"bystander-{index:02d}", "owner_id": "bob", "status": "processed"})
    cognito = app._service().client("cognito-idp")
    pool = cognito.create_user_pool(PoolName="SyntheticScan")["UserPool"]["Id"]
    cognito.admin_create_user(UserPoolId=pool, Username="alice", MessageAction="SUPPRESS")
    monkeypatch.setenv("USER_POOL_ID", pool)
    assert request("/account/delete", "POST", data={"confirmation": "DELETE"}, claims={"cognito:username": "alice"})[0] == 200
    job_id = "account-alice"
    delayed = row(services, job_id)["dispatch_id"]
    services[0].update_item(Key={"doc_id": job_id}, UpdateExpression="SET updated_at=:at",
                            ExpressionAttributeValues={":at": outputs.stamp(-1800)})
    assert app.maintenance_handler({}, None) == {"recovered": 1}
    assert row(services, job_id)["dispatch_id"] != delayed
    assert work(job_id, delayed)["batchItemFailures"] == []
    staged = row(services, job_id)
    assert staged["account_delete_cursor"] and staged["status"] == "deleting"
    assert work(job_id, staged["dispatch_id"])["batchItemFailures"] == []
    assert row(services, job_id)["status"] == "deleted"
    assert row(services, doc_id)["status"] == "deleted"
    assert all(row(services, f"bystander-{index:02d}")["status"] == "processed" for index in range(27))


def test_legacy_marker_retains_unresolved_evidence_after_sweeping(services, target):
    s3, doc_id, _ = target
    services[0].update_item(Key={"doc_id": doc_id}, UpdateExpression="SET ambiguous_cleanup_message_id=:id",
                            ExpressionAttributeValues={":id": "legacy-message"})
    delete(services, doc_id)
    legacy_key = f"documents/{doc_id}/source.pdf"
    s3.put_object(Bucket="test-policy-documents", Key=legacy_key, Body=b"legacy output")
    assert deliver_reconciliation(services, doc_id) == {"batchItemFailures": []}
    assert not s3.list_object_versions(Bucket="test-policy-documents", Prefix=legacy_key).get("Versions")
    assert deliver_reconciliation(services, doc_id) == {"batchItemFailures": []}
    tombstone = row(services, doc_id)
    assert set(tombstone["output_intents"]) == {"legacy_source", "legacy_extraction"}
    assert tombstone["status"] == outputs.STATE and "expires_at" not in tombstone


def test_each_ambiguous_generation_needs_its_own_positive_evidence(services, target):
    s3, doc_id, generation = target
    delayed = []

    def timeout(**kwargs):
        delayed.append(kwargs.copy())
        raise ReadTimeoutError(endpoint_url="https://storage.fixture.invalid")

    with patch.object(s3, "put_object", side_effect=timeout):
        assert work(doc_id, generation)["batchItemFailures"]
        assert work(doc_id, generation)["batchItemFailures"]
    assert len({request["Key"] for request in delayed}) == 2
    delete(services, doc_id)
    s3.put_object(**delayed[0])
    assert deliver_reconciliation(services, doc_id) == {"batchItemFailures": []}
    assert deliver_reconciliation(services, doc_id) == {"batchItemFailures": []}
    outstanding = row(services, doc_id)
    remaining, = outstanding["output_intents"]
    assert outputs.output_key(doc_id, remaining) == delayed[1]["Key"]
    assert outstanding["output_intents"][remaining]["seen"] is False
    s3.put_object(**delayed[1])
    finish_reconciliation(services, doc_id)


def test_second_sdk_send_for_one_output_is_blocked_without_retiring_intent(services, target):
    s3, doc_id, generation = target
    event = "before-send.s3.PutObject"

    def redirect(**kwargs):
        s3.meta.events.emit(event)
        s3.meta.events.emit(event)
        pytest.fail("redirected write must not be submitted")

    with patch.object(s3, "put_object", side_effect=redirect):
        assert work(doc_id, generation)["batchItemFailures"]
    pending, = row(services, doc_id)["output_intents"].values()
    assert pending["seen"] is False


def test_delete_marker_does_not_prove_an_ambiguous_put_finished(services, target):
    s3, doc_id, _ = target
    pending = attempt_one_put(services, target)
    delete(services, doc_id)
    s3.delete_object(Bucket=pending["Bucket"], Key=pending["Key"])
    assert deliver_reconciliation(services, doc_id) == {"batchItemFailures": []}
    assert deliver_reconciliation(services, doc_id) == {"batchItemFailures": []}
    unresolved = row(services, doc_id)
    assert unresolved["status"] == outputs.STATE and "expires_at" not in unresolved
    assert not any(intent["seen"] for intent in unresolved["output_intents"].values())
    s3.put_object(**pending)
    finish_reconciliation(services, doc_id)


def test_expired_cleanup_lease_cannot_checkpoint_or_remove_versions(services, target, monkeypatch):
    s3, doc_id, _ = target
    pending = attempt_one_put(services, target)
    delete(services, doc_id)
    s3.put_object(**pending)
    list_versions = s3.list_object_versions
    clock = [int(time.time())]
    monkeypatch.setattr("time.time", lambda: clock[0])

    def read_after_lease_expiry(**kwargs):
        response = list_versions(**kwargs)
        clock[0] += outputs.LEASE_SECONDS + 1
        return response

    with patch.object(s3, "list_object_versions", side_effect=read_after_lease_expiry):
        assert deliver_reconciliation(services, doc_id)["batchItemFailures"]
    assert list_versions(Bucket=pending["Bucket"], Prefix=pending["Key"]).get("Versions")
    assert not any(intent["seen"] for intent in row(services, doc_id)["output_intents"].values())
    assert deliver_reconciliation(services, doc_id, expire_lease=True) == {"batchItemFailures": []}
    finish_reconciliation(services, doc_id)


def test_unresolved_multi_operation_round_is_bounded_and_backs_off(services, target):
    s3, doc_id, generation = target
    with patch.object(s3, "put_object", side_effect=ReadTimeoutError(endpoint_url="https://storage.fixture.invalid")):
        for _ in range(3):
            assert work(doc_id, generation)["batchItemFailures"]
    delete(services, doc_id)
    with patch.object(s3, "list_object_versions", wraps=s3.list_object_versions) as lists:
        assert deliver_reconciliation(services, doc_id) == {"batchItemFailures": []}
        assert lists.call_count == outputs.PAGE_OPERATIONS_PER_RUN
        assert row(services, doc_id)["cleanup_cursor"]
        assert deliver_reconciliation(services, doc_id) == {"batchItemFailures": []}
        assert lists.call_count == 3
    remaining = row(services, doc_id)
    assert remaining["cleanup_cursor"] == "" and remaining["cleanup_backoff"] == 120
    assert len(remaining["output_intents"]) == 3 and "expires_at" not in remaining


def test_stop_before_arming_is_provably_not_submitted(services, target):
    s3, doc_id, generation = target
    service = app._service()
    client = service.client

    def stop_before_arming(name):
        if name == "s3-output":
            raise HardStop()
        return client(name)

    with patch.object(service, "client", side_effect=stop_before_arming), patch.object(s3, "put_object") as writes:
        with pytest.raises(HardStop):
            work(doc_id, generation)
        writes.assert_not_called()
    reserved, = row(services, doc_id)["output_intents"].values()
    assert reserved["phase"] == "reserved"
    delete(services, doc_id, expire=True)
    finish_reconciliation(services, doc_id)


def test_unmarked_legacy_attempt_becomes_durable_after_a_new_worker_retry(services, target):
    s3, doc_id, generation = target
    services[0].update_item(Key={"doc_id": doc_id}, UpdateExpression="SET attempts=:prior",
                            ExpressionAttributeValues={":prior": 1})
    assert work(doc_id, generation) == {"batchItemFailures": []}
    assert set(row(services, doc_id)["output_intents"]) == {"legacy_source", "legacy_extraction"}
    delete(services, doc_id)
    legacy_key = f"documents/{doc_id}/source.pdf"
    s3.put_object(Bucket="test-policy-documents", Key=legacy_key, Body=b"very late legacy")
    assert deliver_reconciliation(services, doc_id) == {"batchItemFailures": []}
    assert not s3.list_object_versions(Bucket="test-policy-documents", Prefix=legacy_key).get("Versions")
    assert row(services, doc_id)["status"] == outputs.STATE


def test_account_guard_and_deletion_job_commit_together(services, target):
    client = app._service().client("dynamodb")
    fail = ClientError({"Error": {"Code": "ProvisionedThroughputExceededException"}}, "TransactWriteItems")
    args = {"data": {"confirmation": "DELETE"}, "claims": {"cognito:username": "alice"}}
    with patch.object(client, "transact_write_items", side_effect=fail):
        assert request("/account/delete", "POST", **args)[0] == 503
    assert request("/me")[0] == 200
    assert not row(services, "account-alice")
    assert request("/account/delete", "POST", **args)[0] == 200
    first = row(services, "account-alice")
    assert request("/account/delete", "POST", **args)[0] == 200
    assert row(services, "account-alice")["dispatch_id"] == first["dispatch_id"]
    assert request("/me")[0] == 410


def test_legacy_attempt_between_snapshot_and_claim_forces_fresh_seeding(services, target):
    s3, doc_id, generation = target
    service = app._service()
    update = service.docs.update_item
    inserted = False

    def legacy_attempt(**kwargs):
        nonlocal inserted
        if not inserted and kwargs.get("ReturnValues") == "ALL_NEW":
            inserted = True
            update(Key={"doc_id": doc_id}, UpdateExpression="ADD attempts :one",
                   ExpressionAttributeValues={":one": 1})
        return update(**kwargs)

    with patch.object(service.docs, "update_item", side_effect=legacy_attempt):
        assert work(doc_id, generation)["batchItemFailures"]
    assert "output_intents" not in row(services, doc_id)
    assert work(doc_id, generation) == {"batchItemFailures": []}
    assert set(row(services, doc_id)["output_intents"]) == {"legacy_source", "legacy_extraction"}
    delete(services, doc_id)
    legacy_key = f"documents/{doc_id}/source.pdf"
    s3.put_object(Bucket="test-policy-documents", Key=legacy_key, Body=b"late")
    assert deliver_reconciliation(services, doc_id) == {"batchItemFailures": []}
    assert not s3.list_object_versions(Bucket="test-policy-documents", Prefix=legacy_key).get("Versions")


def test_pre_send_signing_failure_has_definitive_no_write_outcome(services, target):
    s3, doc_id, generation = target
    from botocore.exceptions import NoCredentialsError
    with patch.object(s3, "put_object", side_effect=NoCredentialsError):
        assert work(doc_id, generation)["batchItemFailures"]
    assert row(services, doc_id)["output_intents"] == {}
    delete(services, doc_id)
    assert row(services, doc_id)["status"] == "deleted"
