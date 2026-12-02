from unittest.mock import Mock

from evaluation.orchestration import EDITOR, SCAN, fixture, start
from policy_assistant import app
from policy_assistant.service import HAIKU_MODEL_ID, MAX_BYTES, Service
from tests.unit.test_documents import services  # noqa: F401
from tests.unit.test_public_app import blank_pdf, request, run_worker, session, submit
from tests.unit.pdf_fixture import pdf_bytes


def test_global_inference_switch_overrides_all_application_routes(monkeypatch):
    with fixture() as (trace, draft):
        monkeypatch.setenv("BEDROCK_INFERENCE_ENABLED", "false")
        monkeypatch.setenv("BEDROCK_MODEL_ID", HAIKU_MODEL_ID)
        monkeypatch.setenv("CONFLICT_AI_ENABLED", "true")
        monkeypatch.setenv("ANALYSIS_AI_ENABLED", "true")
        client = Mock(side_effect=AssertionError("Paused inference attempted to create a provider"))
        monkeypatch.setattr(trace.service, "generation_client", client)
        assert trace.request("/me")[1]["ai_available"] is False
        assert trace.request("/ask", body={"question": "Refund deadline?"})[0] == 503
        assert trace.request(SCAN, method="POST", groups=EDITOR, body={"expected_revision": draft["revision"], "classify": True})[0] == 409
        assert start(trace, classify=True)[0] == 409
        assert start(trace)[0] == 200
        client.assert_not_called()


def test_configured_analysis_monthly_limit_is_atomic_and_keeps_idempotent_replay(monkeypatch):
    with fixture() as (trace, _):
        monkeypatch.setenv("ANALYSIS_PER_MONTH", "1")
        status, first = start(trace)
        assert status == 200
        assert start(trace)[1]["execution_id"] == first["execution_id"]
        assert start(trace, key="different-pilot-key", owner="different-owner")[0] == 429


def test_ocr_off_prevents_starting_a_chargeable_job(services, monkeypatch):
    monkeypatch.setenv("TEXTRACT_OCR_ENABLED", "false")
    data = session(services, upload=False)
    services[1].put_object(Bucket="test-policy-documents", Key=data["s3_key"], Body=blank_pdf(), ContentType="application/pdf")
    assert submit(data)[0] == 200
    service = Service(app.document_table, app.table)
    provider = Mock()
    service._clients["textract"] = provider
    monkeypatch.setattr(app, "_service", lambda: service)
    assert run_worker(data["doc_id"]) == {"batchItemFailures": []}
    assert request(f"/documents/{data['doc_id']}/status")[1]["error_code"] == "ocr_disabled"
    provider.start_document_text_detection.assert_not_called()


def test_supported_pdf_byte_limit_through_submit_and_worker(services):
    original = pdf_bytes("Synthetic PolicyOS pilot PDF")
    before, after = original.split(b"\nstartxref\n", 1)
    document = before + b"\n%" + b"x" * (MAX_BYTES - len(original) - 2) + b"\nstartxref\n" + after
    assert len(document) == MAX_BYTES
    for size, body in ((MAX_BYTES + 1, document + b" "), (MAX_BYTES, document)):
        data = session(services, upload=False)
        services[1].put_object(Bucket="test-policy-documents", Key=data["s3_key"], Body=body, ContentType="application/pdf")
        status, result = submit(data)
        if size > MAX_BYTES:
            assert status == 400, result
        else:
            assert status == 200, result
            assert run_worker(data["doc_id"]) == {"batchItemFailures": []}
            assert request(f"/documents/{data['doc_id']}/status")[1]["status"] == "processed"
