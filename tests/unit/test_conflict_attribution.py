import hashlib
import json
import os
from pathlib import Path

import pytest

from tests.unit.pdf_fixture import pdf_bytes
from tests.unit.test_coverage_grounding import ai, ask_documents, ready_pdf, response, services  # noqa: F401


APPROVED = (
    ("policy-conflict-a.pdf", "94fd23a72cd8bc6f08d73af0b8996c9f5f244ebf39afd14c6ced0365071a90a6"),
    ("policy-conflict-b.pdf", "8a3235868831d67c051bf60e5d0e4495f6b6d588c538ff1004059bc5a5c72eed"),
)
QUESTION = "So sánh quy tắc hoàn tiền giữa chính sách A và B."
A = "Chính sách A: hoàn tiền 100% trong 14 ngày kể từ ngày mua."
B = "Chính sách B: hoàn tiền 50% trong 7 ngày kể từ ngày mua."


@pytest.fixture
def conflict_pdfs(services):
    root = Path(os.getenv("POLICYOS_RUNTIME_FIXTURES") or
                Path(__file__).resolve().parents[3] / "policyos-runtime-fixtures")
    if not root.is_dir():
        pytest.skip("Local runtime PDF fixtures are unavailable")
    ids = []
    for name, digest in APPROVED:
        raw = (root / name).read_bytes()
        assert hashlib.sha256(raw).hexdigest() == digest
        ids.append(ready_pdf(services, raw))
    return ids


def generate(monkeypatch, ai, ids, claims, references):
    def converse(**options):
        sources = json.loads(options["messages"][0]["content"][0]["text"])["source_data"]
        by_doc = {ids.index(s["doc_id"]): s["source_id"] for s in sources}
        if references is None:
            return response({"answer": " ".join(claims), "sources": list(by_doc.values())})
        parts = [{"text": claim, "status": "supported", "sources": [by_doc[index] for index in cited]}
                 for claim, cited in zip(claims, references)]
        return response({"answer": "Comparison", "sources": [], "parts": parts})

    monkeypatch.setattr(ai, "converse", converse)


@pytest.mark.parametrize(("claims", "references", "supported"), [
    ((A, B), ((0,), (1,)), True),
    ((A, B), None, False),
    ((A.replace("100%", "50%").replace("14 ngày", "7 ngày"),
      B.replace("50%", "100%").replace("7 ngày", "14 ngày")), ((0,), (1,)), False),
    ((A, B), ((1,), (0,)), False),
    ((A.replace("14 ngày", "7 ngày"), B.replace("7 ngày", "14 ngày")), ((0,), (1,)), False),
    ((A,), ((0,),), False),
    ((A, B.replace("50%", "một phần")), ((0,), (1,)), False),
    ((A, B.replace("7 ngày", "7 ngày làm việc")), ((0,), (1,)), False),
    ((A, B.replace("kể từ ngày mua", "kể từ ngày giao")), ((0,), (1,)), False),
    ((A, B.replace(" kể từ ngày mua", "")), ((0,), (1,)), False),
    ((A, B.replace("hoàn tiền", "không hoàn tiền")), ((0,), (1,)), False),
    ((A, B + " Chỉ áp dụng nếu có hóa đơn."), ((0,), (1,)), False),
    ((A, B), ((0,), (0, 1)), False),
    ((B.replace("sách B", "sách A"), A.replace("sách A", "sách B")), ((1,), (0,)), False),
    (("Policy A offers a refund of 100 percent within 14 days of purchase.",
      "Policy B: get 50% back within 7 days from the date of purchase."), ((0,), (1,)), True),
    (("Theo chính sách A, được hoàn lại 100 phần trăm trong vòng 14 ngày từ ngày mua.",
      "Chính sách B áp dụng mức hoàn tiền 50% trong 7 ngày tính từ ngày mua."), ((0,), (1,)), True),
])
def test_x2_claims_bind_to_distinct_page_one_sources(ai, conflict_pdfs, monkeypatch, claims, references, supported):
    generate(monkeypatch, ai, conflict_pdfs, claims, references)
    status, result = ask_documents(QUESTION, conflict_pdfs)
    assert status == 200 and result["grounded"] is supported
    if supported:
        assert [part["text"] for part in result["answer_parts"]] == list(claims)
        assert [(c["doc_id"], c["page"]) for c in result["citations"]] == [(doc, 1) for doc in conflict_pdfs]
        assert [part["source_ids"] for part in result["answer_parts"]] == [
            [c["source_id"]] for c in result["citations"]]
    else:
        assert result["citations"] == []
        assert "không có đủ bằng chứng" in result["answer"]


@pytest.mark.parametrize("other", [
    "Policy B: See separate refund conditions. Shipping takes 7 days from purchase. Members receive 50% off shipping.",
    "Policy B: No refund of 50% within 7 days from purchase.",
    "Policy B: Refund 50% within 7 days from purchase only if the item is unopened.",
    "Policy B: Refund 50% within 7 days from purchase. Items must be unopened.",
    "Policy B: Refund 50% within 7 days from purchase. Original receipt required.",
    "Policy B: Refund 50% within 7 days from purchase. The original receipt is necessary.",
    "Online refund rules. In-store customers should see Policy B. Refund 50% within 7 days from purchase.",
])
def test_authorized_but_unrelated_or_conditional_clause_does_not_support_claim(ai, services, monkeypatch, other):
    ids = [ready_pdf(services, pdf_bytes("Policy A: Refund 100% within 14 days from purchase.")),
           ready_pdf(services, pdf_bytes(other))]
    generate(monkeypatch, ai, ids, (A, B), ((0,), (1,)))
    status, result = ask_documents("Compare the two refund policies.", ids)
    assert status == 200 and result["grounded"] is False and result["citations"] == []


def test_x2_owner_boundary_remains_before_generation(ai, conflict_pdfs):
    status, result = ask_documents(QUESTION, conflict_pdfs, owner="bob")
    assert status == 404 and "citations" not in result and ai.calls == []


def test_single_document_x1_still_accepts_flat_answer(ai, conflict_pdfs, monkeypatch):
    ids = conflict_pdfs[:1]
    generate(monkeypatch, ai, ids, (A,), None)
    status, result = ask_documents("Quy tắc hoàn tiền của chính sách A là gì?", ids)
    assert status == 200 and result["grounded"] is True and result["answer"] == A


@pytest.mark.parametrize("question", ["Which policy offers the higher refund?", "Which policy has the longer refund deadline?"])
def test_quantitative_refund_question_checks_source_links(ai, conflict_pdfs, monkeypatch, question):
    generate(monkeypatch, ai, conflict_pdfs, (A, B), ((1,), (0,)))
    status, result = ask_documents(question, conflict_pdfs)
    assert status == 200 and result["grounded"] is False and result["citations"] == []


@pytest.mark.parametrize("subject", ["eligibility", "requirements"])
def test_eligibility_only_comparison_keeps_existing_answer_path(ai, services, monkeypatch, subject):
    ids = [ready_pdf(services, pdf_bytes("Policy A: Refund eligibility requires the original receipt.")),
           ready_pdf(services, pdf_bytes("Policy B: Refund eligibility requires unopened items."))]
    generate(monkeypatch, ai, ids, ("Policy A requires the original receipt.", "Policy B requires unopened items."), ((0,), (1,)))
    status, result = ask_documents(f"Compare refund {subject} under the two policies.", ids)
    assert status == 200 and result["grounded"] is True and len(result["answer_parts"]) == 2
