import hashlib
import json
import os
from pathlib import Path

import pytest

from tests.unit.pdf_fixture import pdf_bytes
from tests.unit.test_public_app import ai, request, run_worker, services, session, submit  # noqa: F401
from tests.unit.test_structured_answer import response


def ready_pdf(services, raw):
    upload = session(services, upload=False)
    services[1].put_object(
        Bucket="test-policy-documents", Key=upload["s3_key"], Body=raw, ContentType="application/pdf",
    )
    assert submit(upload)[0] == 200
    assert run_worker(upload["doc_id"]) == {"batchItemFailures": []}
    return upload["doc_id"]


def ask_documents(question, doc_ids, owner="alice"):
    return request("/ask", "POST", owner=owner, data={
        "question": question, "source_scope": "documents", "document_ids": doc_ids,
    })


def test_e2_wrong_topic_document_abstains_before_generation(ai, services, monkeypatch):
    configured = os.getenv("POLICYOS_RUNTIME_FIXTURES")
    directory = Path(configured) if configured else Path(__file__).resolve().parents[3] / "policyos-runtime-fixtures"
    if not configured and not directory.is_dir():
        pytest.skip("Local runtime PDF fixtures are unavailable")
    raw = (directory / "policy-standard.pdf").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == (
        "8aea5fea3065c9a6bec1f5f4559e390ec72b91f201f25aeec2da4d86307ac0d7"
    )
    doc_id = ready_pdf(services, raw)
    calls = []

    def unsupported_answer(**options):
        calls.append(options)
        sources = json.loads(options["messages"][0]["content"][0]["text"])["source_data"]
        return response({
            "answer": "Chính sách bảo vệ thời trang.",
            "sources": [source["source_id"] for source in sources],
        })

    monkeypatch.setattr(ai, "converse", unsupported_answer)
    status, result = ask_documents("Chính sách có bảo vệ thời trang không?", [doc_id])
    assert status == 200
    assert result["grounded"] is False and result["citations"] == []
    assert result["model_id"] is None and calls == []
    saved, = request("/conversations")[1]["conversations"]
    assert saved["answer"] == result["answer"] and saved["grounded"] is False


def test_shared_words_without_a_coverage_clause_do_not_reach_model(ai, services):
    doc_id = ready_pdf(services, pdf_bytes(
        "The policy lists cameras in the store catalog. The policy covers batteries."
    ))
    ai.answer = {"answer": "Cameras are covered.", "sources": ["S1"]}
    status, result = ask_documents("Does the policy cover cameras?", [doc_id])
    assert status == 200 and result["grounded"] is False
    assert result["citations"] == [] and ai.calls == []


@pytest.mark.parametrize(("question", "clause", "paraphrase"), [
    ("Thiết bị ghi âm có được bảo hành không?",
     "Chinh sach ap dung cho thiet bi ghi am. Yeu cau hoa don.",
     "Bạn có thể yêu cầu bảo hành máy thu âm nếu có hóa đơn."),
    ("Does the scanned policy cover electronics?",
     "Exception: electronics are not covered.",
     "Electronic items are excluded."),
])
def test_explicit_coverage_clause_keeps_supported_paraphrases(ai, services, monkeypatch, question, clause, paraphrase):
    relevant = ready_pdf(services, pdf_bytes(clause))
    unrelated = ready_pdf(services, pdf_bytes("Chinh sach doi tra. The policy covers packaging."))

    def supported_answer(**options):
        data = json.loads(options["messages"][0]["content"][0]["text"])
        source, = data["source_data"]
        assert source["doc_id"] == relevant
        return response({"answer": paraphrase, "sources": [source["source_id"]]})

    monkeypatch.setattr(ai, "converse", supported_answer)
    status, result = ask_documents(question, [unrelated, relevant])
    assert status == 200 and result["grounded"] is True
    assert result["answer"] == paraphrase
    assert [(c["doc_id"], c["page"]) for c in result["citations"]] == [(relevant, 1)]


def test_explicit_coverage_does_not_bypass_document_ownership(ai, services):
    doc_id = ready_pdf(services, pdf_bytes("The policy covers cameras."))
    status, result = ask_documents("Does the policy cover cameras?", [doc_id], owner="bob")
    assert status == 404 and "citations" not in result and ai.calls == []


def test_opposing_explicit_clauses_remain_available_for_conflict_answer(ai, services, monkeypatch):
    included = ready_pdf(services, pdf_bytes("The policy covers cameras for 30 days."))
    excluded = ready_pdf(services, pdf_bytes("Cameras are not covered."))

    def conflict_answer(**options):
        prompt = json.loads(options["messages"][0]["content"][0]["text"])
        candidates = {source["doc_id"]: source["source_id"] for source in prompt["source_data"]}
        assert set(candidates) == {included, excluded}
        return response({"answer": "Hai chính sách khác nhau.", "sources": [], "parts": [{
            "text": "Một chính sách bảo hành máy ảnh 30 ngày, chính sách kia loại trừ.",
            "status": "conflicting",
            "sources": [candidates[included], candidates[excluded]],
        }]})

    monkeypatch.setattr(ai, "converse", conflict_answer)
    status, result = ask_documents("Are cameras covered?", [included, excluded])
    assert status == 200 and result["grounded"] is True
    assert result["answer_parts"][0]["status"] == "conflicting"
    assert {source["doc_id"] for source in result["citations"]} == {included, excluded}
