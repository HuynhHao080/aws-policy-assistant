import json
from types import SimpleNamespace

import pytest
from botocore.client import BaseClient
from botocore.exceptions import ReadTimeoutError

from scripts import ss1_advanced_evidence as ev, ss1_qa_probe as probe


DOC = "doc-" + "a" * 32
RUN = "b" * 32
GEN = "c" * 32
KEY = f"documents/{DOC}/" + "d" * 32 + "/source.pdf"
OP = "d" * 32 + "_source"
SHA = "e" * 64
FUNCTIONS = {role: probe.ARN + role + "-fixture" for role in probe.TARGET}
BOUND = {"doc": DOC, "run": RUN, "sha256": SHA, "version": "input",
         "dlq": "dlq-arn", "queue": "queue-arn", "stream": "stream-arn", "functions": FUNCTIONS}


def fake_context():
    return SimpleNamespace(invoked_function_arn=FUNCTIONS[ev.WORKER],
                           aws_request_id="a" * 8 + "-aaaa-aaaa-aaaa-" + "a" * 12,
                           get_remaining_time_in_millis=lambda: 110000)


def event():
    return {"Records": [{"body": json.dumps({"doc_id": DOC, "dispatch_id": GEN}), "messageId": "native",
                         "eventSourceARN": "queue-arn", "attributes": {"ApproximateReceiveCount": "1"}}]}


def test_hard_timeout_waits_past_real_lambda_deadline_only_after_pinned_read(monkeypatch, capsys):
    class SimulatedRuntimeStop(BaseException):
        pass

    calls = []

    def sdk(*args):
        calls.append(args[1])
        return {}

    def stop(seconds):
        assert seconds == 125
        raise SimulatedRuntimeStop()

    monkeypatch.setattr(BaseClient, "_make_api_call", sdk)
    monkeypatch.setattr(probe.time, "sleep", stop)
    client = SimpleNamespace(meta=SimpleNamespace(service_model=SimpleNamespace(service_name="s3")))

    def delegate(*args):
        BaseClient._make_api_call(client, "GetObject", {
            "Bucket": probe.BUCKET, "Key": f"quarantine/{DOC}/document", "VersionId": "input",
        })

    with pytest.raises(SimulatedRuntimeStop):
        probe.trace(event(), fake_context(), delegate, ev.WORKER, RUN, DOC, "hard-timeout")
    assert calls == ["GetObject"]
    assert BaseClient._make_api_call is sdk
    assert '"event": "wait_for_runtime_timeout"' in capsys.readouterr().out


def test_lost_put_withholds_an_actual_success_and_logs_no_bytes(monkeypatch, capsys):
    sends = []

    def sdk(client, operation, params):
        sends.append((operation, params["Key"]))
        return {"VersionId": "sealed", "ResponseMetadata": {"HTTPStatusCode": 200, "RequestId": "s3-id"}}

    monkeypatch.setattr(BaseClient, "_make_api_call", sdk)
    client = SimpleNamespace(meta=SimpleNamespace(service_model=SimpleNamespace(service_name="s3")))

    def delegate(*args):
        with pytest.raises(ReadTimeoutError):
            BaseClient._make_api_call(client, "PutObject", {"Bucket": probe.BUCKET, "Key": KEY, "Body": b"do-not-log"})

    probe.trace(event(), fake_context(), delegate, ev.WORKER, RUN, DOC, "lost-put")
    assert sends == [("PutObject", KEY)]
    log = capsys.readouterr().out
    assert "s3-id" in log and "sealed" in log and '"event": "receipt_withheld"' in log
    assert "do-not-log" not in log


def test_adapter_refuses_wrong_account_before_delegation(monkeypatch):
    monkeypatch.setenv("SS1_QA_ROLE", ev.WORKER)
    monkeypatch.setenv("SS1_QA_FUNCTION_ARN", FUNCTIONS[ev.WORKER])
    monkeypatch.setenv("SS1_QA_RUN", RUN)
    monkeypatch.setenv("SS1_QA_DOCUMENT", DOC)
    monkeypatch.setenv("SS1_QA_MODE", "hard-timeout")
    monkeypatch.setenv("AWS_REGION", probe.REGION)
    monkeypatch.setenv("DOCUMENTS_BUCKET_NAME", probe.BUCKET)
    context = fake_context()
    context.invoked_function_arn = FUNCTIONS[ev.WORKER].replace("308374654946", "629380420098")
    with pytest.raises(RuntimeError, match="target gate"):
        probe.handler(event(), context)


def test_timeout_requires_three_platform_reports_and_native_dlq():
    ids = {str(n) for n in range(1, 4)}
    rows = [{"event": kind, "request": n, "generation": GEN, "source": "queue-arn",
             "message": "native", "attempt": n, "version": "input"}
            for n in ids for kind in ("receive", "wait_for_runtime_timeout", "input_read")]
    result = {"status": "failed", "error_code": "processing_retry_limit", "attempts": 3,
              "dispatch_id": GEN, "s3_version": "input", "content_sha256": SHA}
    dlq = {"Attributes": {"DeadLetterQueueSourceArn": "queue-arn"},
           "Body": json.dumps({"doc_id": DOC, "dispatch_id": GEN})}
    assert ev.hard_timeout(BOUND, rows, ids, result, dlq)["timeouts"] == 3
    with pytest.raises(RuntimeError, match="runtime timeout"):
        ev.hard_timeout(BOUND, rows, {"1", "2"}, result, dlq)
    dlq["Attributes"]["DeadLetterQueueSourceArn"] = "other-queue"
    with pytest.raises(RuntimeError, match="native source"):
        ev.hard_timeout(BOUND, rows, ids, result, dlq)


def test_cloudwatch_platform_timeout_is_distinct_from_app_message(tmp_path):
    path = tmp_path / "worker.json"
    req = fake_context().aws_request_id
    path.write_text(json.dumps({"events": [
        {"message": "SS1TRACE " + json.dumps({"event": "wait_for_runtime_timeout", "run": RUN, "doc": DOC,
                                             "function": FUNCTIONS[ev.WORKER]}), "timestamp": 1},
        {"message": f"REPORT RequestId: {req} Duration: 120000.00 ms Status: timeout", "timestamp": 2},
        {"message": "Application error mentioned the word timeout", "timestamp": 3},
    ]}))
    traces, platform = ev.read_events(path, BOUND, ev.WORKER)
    assert len(traces) == 1 and platform == {req}


def test_lost_put_must_join_provider_receipt_tombstone_and_own_reconciliation_request():
    shared = {"key": KEY, "version": "sealed", "generation": GEN, "operation": OP}
    rows = [
        {"event": "output_put", "request": "worker", "status": 200, "request_id": "provider"},
        {"event": "receipt_withheld", "request": "worker", "request_id": "provider"},
        {"event": "tombstone_intent", "request": "deletion", "status": "output_cleanup",
         "owner_absent": True, "phase": "armed", "seen": False},
        {"event": "output_list", "request": "reconcile", "versions": ["sealed"]},
        {"event": "output_checkpoint", "request": "reconcile"},
        {"event": "output_delete", "request": "reconcile"},
    ]
    rows = [{**shared, **value, "ms": ms} for ms, value in enumerate(rows)]
    before = {"s3_version": "input", "content_sha256": SHA, "dispatch_id": GEN,
              "output_intents": {OP: {"phase": "armed", "seen": False, "generation": GEN}}}
    assert ev.lost_put(BOUND, rows, before, {"status": "deleted"})["version"] == "sealed"
    rows[-1]["request"] = "wrong-claim"
    with pytest.raises(RuntimeError, match="operation-level"):
        ev.lost_put(BOUND, rows, before, {"status": "deleted"})


def test_operational_edges_reject_equal_timing_with_a_different_parser_call():
    queue_url = f"https://sqs.{ev.REGION}.amazonaws.com/{ev.ACCOUNT}/queue-arn"
    rows = [
        {"role": ev.API, "event": "submit", "request": "api", "status": 200, "version": "input", "api_request": "gw"},
        {"role": ev.API, "event": "submit_commit", "request": "api", "request_id": "txn", "generation": GEN},
        {"role": ev.DISPATCH, "event": "stream", "request": "dispatch", "sequence": "0123",
         "stream": "stream-arn", "generation": GEN},
        {"role": ev.DISPATCH, "event": "enqueue", "request": "dispatch", "message": "sqs",
         "queue": queue_url, "generation": GEN},
        {"role": ev.WORKER, "event": "receive", "request": "worker", "message": "sqs",
         "source": "queue-arn", "generation": GEN},
        {"role": ev.WORKER, "event": "input_read", "request": "worker", "version": "input"},
        {"role": ev.WORKER, "event": "parser_call", "request": "worker", "call": "same", "version": "input",
         "sync": True, "ok": True, "target": FUNCTIONS[ev.PARSER].rsplit(":", 1)[-1]},
        {"role": ev.PARSER, "event": "parser_read", "request": "parser", "call": "same", "version": "input", "ok": True},
        {"role": ev.WORKER, "event": "output_commit", "request": "worker", "source": "first", "extraction": "second"},
        {"role": ev.WORKER, "event": "output_put", "request": "worker", "key": KEY, "version": "first", "status": 200},
        {"role": ev.WORKER, "event": "output_put", "request": "worker", "key": "extraction.json",
         "version": "second", "status": 200},
    ]
    result = {"dispatch_id": GEN, "status": "processed", "s3_version": "input", "content_sha256": SHA,
              "source_version": "first", "extraction_version": "second"}
    assert ev.correlate(BOUND, rows, result)["stream_sequence"] == "0123"
    rows[7]["call"] = "different"
    with pytest.raises(RuntimeError, match="Parser result"):
        ev.correlate(BOUND, rows, result)


def test_layer_zip_is_reproducible(tmp_path):
    first = ev.pack(tmp_path / "layer-a.zip")
    second = ev.pack(tmp_path / "layer-b.zip")
    assert first["sha256"] == second["sha256"]


def test_restore_requires_same_armed_baseline_and_uses_current_revision(tmp_path):
    previous = {"FunctionArn": FUNCTIONS[ev.WORKER], "CodeSha256": "same-pin", "Handler": "app.worker_handler",
                "Role": "same-role", "Runtime": "python3.12", "Timeout": 120, "Environment": {"Variables": {}},
                "State": "Active", "LastUpdateStatus": "Successful"}
    additions = {"Handler": "ss1_qa_probe.handler", "Environment": {"Variables": {"SS1_QA_RUN": RUN}}, "Layers": ["layer"]}
    armed = {**previous, **additions, "Layers": [{"Arn": "layer"}], "RevisionId": "armed"}
    for name, body in (("before", previous), ("apply", additions),
                       ("restore-base", {"FunctionName": FUNCTIONS[ev.WORKER], "Handler": previous["Handler"]}),
                       ("armed", armed)):
        (tmp_path / f"{ev.WORKER}.{name}.json").write_text(json.dumps(body))
    bound = {**BOUND, "case": "hard-timeout"}
    armed_path = tmp_path / f"{ev.WORKER}.armed.json"
    armed_path.write_text(json.dumps({**armed, "Timeout": 1}))
    with pytest.raises(RuntimeError, match="changed independently"):
        ev.restore_plan(tmp_path, bound)
    armed_path.write_text(json.dumps(armed))
    ev.restore_plan(tmp_path, bound)
    restore = json.loads((tmp_path / f"{ev.WORKER}.restore.json").read_text())
    assert restore == {"FunctionName": FUNCTIONS[ev.WORKER], "Handler": "app.worker_handler", "RevisionId": "armed"}
