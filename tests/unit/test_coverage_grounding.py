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


@pytest.mark.parametrize(("claim", "supported"), [
    ("Refunds must be requested within thirty days.", True),
    ("Refunds must be requested within thirty business days.", False),
    ("Refunds must be requested within 30 days.", True),
    ("Refunds must be requested within 90 days.", False),
    ("Refunds must be requested within 30 business days.", False),
    ("Refunds must not be requested within 30 days.", False),
    ("Refunds must be requested within 30 days if approved.", False),
    ("Refunds must be requested within 30 days. Shipping is free.", False),
])
@pytest.mark.parametrize("scope", ["all", "documents"])
def test_refund_claims_require_substantive_support(ai, services, claim, supported, scope):
    doc_id = ready_pdf(services, pdf_bytes("Refund requests must be made within 30 days. Personal data must be protected."))
    ai.answer = {"answer": claim, "sources": ["S1"]}
    status, result = request("/ask", "POST", data={"question": "Refund deadline?", "source_scope": scope, "document_ids": [doc_id]})
    assert status == 200 and result["grounded"] is supported
    assert [(citation["doc_id"], citation["page"]) for citation in result["citations"]] == (
        [(doc_id, 1)] if supported else []
    )
    if not supported:
        assert claim not in result["answer"]


@pytest.mark.parametrize("clause", [
    "The refund deadline is described in the staff manual.",
    "Refund within 30 days.",
    "Refund requests must be made within 30 days. This applies only to unopened items.",
    "Refund requests must be made within 30 days. Returns in intact packaging qualify.",
])
def test_unrelated_or_qualified_rules_do_not_support_an_unconditional_deadline(ai, services, clause):
    doc_id = ready_pdf(services, pdf_bytes(clause))
    ai.answer = {"answer": "Refunds must be requested within 30 days.", "sources": ["S1"]}
    status, result = ask_documents("Refund deadline?", [doc_id])
    assert status == 200 and result["grounded"] is False and result["citations"] == []


@pytest.mark.parametrize(("question", "claim", "page"), [
    ("Khách hàng có bao nhiêu ngày để yêu cầu hoàn tiền theo chính sách chuẩn?",
     "Bạn cần có hóa đơn hợp lệ trong 30 ngày kể từ ngày mua.", 1),
    ("Trích dẫn chính xác điều khoản về thời hạn xử lý hoàn tiền.",
     "Yêu cầu hoàn tiền được giải quyết trong 7 ngày làm việc.", 2),
])
def test_verified_f1_and_c1_still_have_their_respective_page_evidence(ai, services, monkeypatch, question, claim, page):
    configured = os.getenv("POLICYOS_RUNTIME_FIXTURES")
    if not configured:
        pytest.skip("Historical fixture directory must be provided")
    raw = (Path(configured) / "policy-standard.pdf").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == "8aea5fea3065c9a6bec1f5f4559e390ec72b91f201f25aeec2da4d86307ac0d7"
    doc_id = ready_pdf(services, raw)

    def answer_page(**options):
        if page == 1:
            prompt = options["system"][0]["text"]
            assert "Never turn that condition into a deadline to submit" in prompt
            assert "Example safe wording" not in prompt
        sources = json.loads(options["messages"][0]["content"][0]["text"])["source_data"]
        selected = [source["source_id"] for source in sources if source["page"] == page]
        assert selected
        return response({"answer": claim, "sources": selected})

    monkeypatch.setattr(ai, "converse", answer_page)
    status, result = ask_documents(question, [doc_id])
    assert status == 200 and result["grounded"] is True
    assert result["answer"] == claim
    assert [(citation["doc_id"], citation["page"]) for citation in result["citations"]] == [(doc_id, page)]


def test_invoice_window_does_not_support_an_explicit_filing_deadline(ai, services):
    doc = ready_pdf(services, pdf_bytes("Khach hang phai co hoa don hop le trong vong 30 ngay ke tu ngay mua."))
    ai.answer = {"answer": "Yêu cầu hoàn tiền trong 30 ngày kể từ ngày mua.", "sources": ["S1"]}
    status, result = ask_documents("Thời hạn nộp yêu cầu hoàn tiền là bao lâu?", [doc])
    assert status == 200
    assert result["grounded"] is False and result["citations"] == []


@pytest.mark.parametrize(("question", "fabricated"), [
    ("Phí giao hàng quốc tế là bao nhiêu?", "Phí giao hàng quốc tế là 100.000 đồng."),
    ("Chính sách có bảo vệ thời trang không?", "Chính sách có bảo vệ thời trang."),
])
def test_unsupported_shipping_and_coverage_still_abstain(ai, services, question, fabricated):
    doc = ready_pdf(services, pdf_bytes("Domestic orders only. Refund requests are processed within 7 business days."))
    ai.answer = {"answer": fabricated, "sources": ["S1"]}
    status, result = ask_documents(question, [doc])
    assert status == 200
    assert result["grounded"] is False and result["citations"] == []
    assert fabricated not in result["answer"]


def test_adjacent_numbered_section_can_qualify_the_selected_claim(ai):
    from policy_assistant import app

    app.table.put_item(Item={
        "policy_id": "test-refund-context",
        "title": "Refund policy",
        "publication_state": "published",
        "content": (
            "1. Refund requests must be made within 30 days.\n"
            "2. The clause is confined to purchases on this website."
        ),
    })
    ai.answer = {"answer": "Refunds must be requested within 30 days.", "sources": ["S1"]}
    status, result = request("/ask", "POST", data={
        "question": "Refund deadline?", "source_scope": "policies", "policy_id": "test-refund-context",
    })
    assert status == 200 and result["grounded"] is False and result["citations"] == []


@pytest.mark.parametrize(("content", "question", "claim"), [
    ("Mã PIN gồm 6 chữ số.", "Xác nhận nhận hàng bằng mã PIN mấy chữ số?",
     "Khách xác nhận khi nhận hàng bằng mã PIN 6 chữ số."),
    ("Electronics are covered. An original receipt is required to claim coverage.",
     "Does the policy cover electronics?", "Yes, electronics are covered."),
    ("1. Giao hàng tiêu chuẩn mất 3 ngày làm việc kể từ khi xuất kho.\n"
     "2. Thời hạn này chỉ áp dụng cho đơn nội thành. Đơn ngoại thành mất 7 ngày.",
     "Đơn ngoại thành giao hàng tiêu chuẩn mất bao lâu?",
     "Giao tiêu chuẩn mất 3 ngày làm việc từ khi xuất kho."),
])
def test_independent_grounding_review_reproductions_abstain(ai, content, question, claim):
    from policy_assistant import app

    app.table.put_item(Item={"policy_id": "review-grounding", "title": "Policy", "content": content,
                             "publication_state": "published"})
    ai.answer = {"answer": claim, "sources": ["S1"]}
    status, result = request("/ask", "POST", data={
        "question": question, "source_scope": "policies", "policy_id": "review-grounding",
    })
    assert status == 200 and result["grounded"] is False and result["citations"] == []


def test_confirmed_pin_usage_with_matching_restatement_remains_supported(ai):
    from policy_assistant import app

    app.table.put_item(Item={"policy_id": "test-pin", "title": "Giao hàng", "publication_state": "published",
        "content": "Mã PIN gồm 6 chữ số. Khách xác nhận khi nhận hàng bằng mã PIN 6 chữ số."})
    claim = "Khách xác nhận khi nhận hàng bằng mã PIN 6 chữ số."
    ai.answer = {"answer": claim, "sources": ["S1"]}
    status, result = request("/ask", "POST", data={
        "question": "Xác nhận nhận hàng bằng mã PIN mấy chữ số?", "source_scope": "policies", "policy_id": "test-pin",
    })
    assert status == 200 and result["grounded"] is True and result["answer"] == claim


def test_conflicting_part_cannot_ignore_qualifier_in_cited_policy(ai, monkeypatch):
    from policy_assistant import app

    for key, content in (
        ("fee-left", "1. Phí giao ưu tiên là 30.000 đồng.\n2. Điều khoản này áp dụng riêng cho đơn ngoại thành."),
        ("fee-right", "1. Phí giao ưu tiên là 0 đồng."),
    ):
        app.table.put_item(Item={"policy_id": key, "title": "Phí giao ưu tiên", "publication_state": "published",
                                 "content": content})

    def conflicting(**options):
        data = json.loads(options["messages"][0]["content"][0]["text"])["source_data"]
        sources = [next(item["source_id"] for item in data
                        if item["policy_id"] == policy and "Phí giao ưu tiên là" in item["excerpt"])
                   for policy in ("fee-left", "fee-right")]
        return response({"answer": "So sánh", "sources": sources, "parts": [{
            "text": "Hai nguồn ghi lần lượt 30.000 đồng và 0 đồng. Cần xác minh kho áp dụng.",
            "sources": sources, "status": "conflicting",
        }]})

    monkeypatch.setattr(ai, "converse", conflicting)
    status, result = request("/ask", "POST", data={"question": "Phí giao ưu tiên cho đơn nội thành là bao nhiêu?",
                                                 "source_scope": "policies"})
    assert status == 200 and result["grounded"] is False and result["citations"] == []
