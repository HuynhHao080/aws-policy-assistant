import hashlib
import io
import json
import os
import sys
from pathlib import Path

import pytest
from pypdf import PdfReader, PdfWriter

from policy_assistant import assistant
from tests.unit.pdf_fixture import pdf_bytes
from tests.unit.test_coverage_grounding import ask_documents, ready_pdf
from tests.unit.test_public_app import ai, request, services
from tests.unit.test_structured_answer import response

QUESTION = (
    "Điện thoại Samsung của tôi mới được khởi động hợp lệ lần đầu cách đây 10 ngày, "
    "nhưng bị rơi và nứt màn hình. Vì vẫn còn trong thời hạn 14 ngày nên tôi được đổi máy mới, đúng không? "
    "Hãy giải thích dựa trên chính sách trong tài liệu."
)
RULE = "14 ngày kể từ ngày khởi động hợp lệ đầu tiên"
EXCLUSION = "do rơi, va đập hoặc áp lực"


def approved_pdf(filename):
    directory = os.getenv("POLICYOS_PUBLIC_WARRANTY_PDFS")
    if not directory:
        pytest.skip("Set POLICYOS_PUBLIC_WARRANTY_PDFS to the approved original public PDFs")
    return Path(directory) / filename


def test_baseline_trace(ai, services, monkeypatch):
    path = approved_pdf("Warranty_policy_before_Nov20.2026.pdf")
    doc_id = ready_pdf(services, path.read_bytes())
    matches = {}
    for page, marker in ((2, EXCLUSION), (3, RULE)):
        code, result = request(f"/documents/{doc_id}/text", params={"page": str(page)})
        entries = [" ".join(chunk.split()) for chunk in result["chunks"]]
        matches[page] = [entry for entry in entries if marker in entry]
        print("extraction", page, code, len(entries), [len(entry) for entry in entries], len(matches[page]))
        print([(entry.index(marker), entry[max(0, entry.index(marker)-150):entry.index(marker)+180]) for entry in matches[page]])
        assert code == 200 and matches[page]

    monkeypatch.setattr(assistant, 'replacement_exclusion_evidence', lambda *args: [])
    original = assistant.rank_evidence

    def trace_rank(candidates, question, previous):
        def hook(frame, event, value):
            if event == "return" and frame.f_code is original.__code__:
                scores = frame.f_locals["ranked"]
                print("ranking", [(round(score, 3), idx, candidates[idx]["page"],
                       EXCLUSION in " ".join(candidates[idx]["excerpt"].split()),
                       RULE in " ".join(candidates[idx]["excerpt"].split()),
                       candidates[idx]["_complete_section"]) for score, idx in
                       sorted(scores, reverse=True)[:18]])
        sys.setprofile(hook)
        try:
            return original(candidates, question, previous)
        finally:
            sys.setprofile(None)

    def model(**options):
        prompt = json.loads(options["messages"][0]["content"][0]["text"])
        supplied = prompt["source_data"]
        print("context", [(source["source_id"], source["page"], len(source["excerpt"]),
                           EXCLUSION in " ".join(source["excerpt"].split()),
                           RULE in " ".join(source["excerpt"].split())) for source in supplied])
        assert any(s["page"] == 2 and EXCLUSION in " ".join(s["excerpt"].split()) for s in supplied)
        assert any(s["page"] == 3 and RULE in " ".join(s["excerpt"].split()) for s in supplied)
        ids = [source["source_id"] for source in supplied if source["page"] in (2, 3)]
        return response({"answer": "Không thể kết luận được đổi mới chỉ vì còn hạn.", "sources": ids, "parts": [
            {"text": "Thời hạn là 14 ngày kể từ ngày khởi động hợp lệ đầu tiên và chỉ áp dụng khi hư hỏng thuộc phạm vi bảo hành.",
             "status": "supported", "sources": [source["source_id"] for source in supplied if source["page"] == 3][:1]},
            {"text": "Hư hỏng do rơi, va đập thuộc điều khoản loại trừ.",
             "status": "supported", "sources": [source["source_id"] for source in supplied if source["page"] == 2][:1]},
        ]})

    monkeypatch.setattr(assistant, "rank_evidence", trace_rank)
    monkeypatch.setattr(ai, "converse", model)
    code, result = ask_documents(QUESTION, [doc_id])
    print("validation", code, result["grounded"], result["answer"], result["model_id"] is not None)
    assert code == 200 and not result["grounded"] and result["answer"] == assistant.INSUFFICIENT_EVIDENCE


WARRANTY = (
    "Doi voi thiet bi di dong, hu hong du dieu kien bao hanh, duoc doi moi "
    "trong vong 25 ngay lam viec ke tu ngay khoi dong hop le dau tien."
)
DROPS = "Hu hong do roi hoac va dap khong thuoc pham vi bao hanh."
GENERIC_QUESTION = (
    "Thiết bị di động được khởi động hợp lệ lần đầu cách đây 25 ngày, "
    "nhưng bị rơi. Còn hạn thì có được đổi mới không?"
)
REFUSAL = {"answer": "Không đủ căn cứ.", "sources": []}


def multipage(*passages):
    writer = PdfWriter()
    for passage in passages:
        writer.add_page(PdfReader(io.BytesIO(pdf_bytes(passage))).pages[0])
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


@pytest.mark.parametrize("file,digest,query,need_pages", [
    ("Warranty_policy_before_Nov20.2026.pdf",
     "e58663e5e16c63b2a8ebc2eb6e3aac44908c397a66e905ef035a2dbedca78c15",
     QUESTION, [3, 2]),
    ("261028_applecareplus_vn.pdf",
     "6a1281243b8e59558ae219968c58e6d1afd308f744eaab958c0d64db23a3fddf",
     "Theo đúng tài liệu AppleCare+ đang được chọn, Apple cam kết hoàn tất việc thay pin trong chính xác bao nhiêu ngày làm việc?",
     []),
])
def test_original_pdfs(ai, services, file, digest, query, need_pages):
    raw = approved_pdf(file).read_bytes()
    assert hashlib.sha256(raw).hexdigest() == digest
    doc_id = ready_pdf(services, raw)
    ai.answer = REFUSAL
    status, result = ask_documents(query, [doc_id])
    assert status == 200
    assert [c["page"] for c in result["citations"]] == need_pages
    assert result["grounded"] is bool(need_pages)
    if need_pages:
        assert result["model_id"] is None and ai.calls == []
        assert RULE in result["answer"]
        assert "chỉ áp dụng cho hư hỏng thuộc phạm vi bảo hành" in result["answer"]
        assert "Nếu hư hỏng phát sinh do rơi" in result["answer"]
        for cite in result["citations"]:
            assert cite["doc_id"] == doc_id and cite["source_checksum"] == digest
            assert cite["document_source_version"]
            status, text = request(f"/documents/{doc_id}/text", params={"page": str(cite["page"])})
            assert status == 200 and text["extraction_version"] == cite["document_extraction_version"]
            assert any(" ".join(cite["excerpt"].split()) in " ".join(chunk.split()) for chunk in text["chunks"])
    else:
        assert result["answer"] == assistant.INSUFFICIENT_EVIDENCE and len(ai.calls) == 1


@pytest.mark.parametrize("elapsed", [24, 25, 26])
def test_boundary_without_claiming_eligibility(ai, services, elapsed):
    doc = ready_pdf(services, multipage(DROPS, WARRANTY))
    status, reply = ask_documents(GENERIC_QUESTION.replace("25 ngày", f"{elapsed} ngày"), [doc])
    assert status == 200 and reply["grounded"]
    assert "25 ngày làm việc kể từ ngày khởi động hợp lệ đầu tiên" in reply["answer"]
    assert "Không thể kết luận được đổi mới chỉ vì còn hạn" in reply["answer"]
    assert [(cite["doc_id"], cite["page"]) for cite in reply["citations"]] == [(doc, 2), (doc, 1)]
    assert ai.calls == []


@pytest.mark.parametrize("pages", [
    (WARRANTY,),
    (DROPS,),
    (DROPS, WARRANTY, WARRANTY.replace("25", "35")),
    (DROPS, WARRANTY, "Hu hong do roi van duoc bao hanh."),
    ("Hu hong do roi hoac va dap khong thuoc pham vi bao hanh. Tru khi hu hong do roi da duoc chap thuan.", WARRANTY),
    (DROPS, WARRANTY.replace("ngay lam viec", "tuan")),
    (DROPS, WARRANTY.replace("du dieu kien bao hanh", "bat ky")),
])
def test_missing_conflicting_or_unqualified_rule_abstains(ai, services, pages):
    doc = ready_pdf(services, multipage(*pages))
    ai.answer = REFUSAL
    status, reply = ask_documents(GENERIC_QUESTION, [doc])
    assert status == 200 and reply["grounded"] is False and reply["citations"] == []


def test_never_combines_two_pdfs_or_crosses_tenants(ai, services):
    first = ready_pdf(services, multipage(DROPS))
    second = ready_pdf(services, multipage(WARRANTY))
    ai.answer = REFUSAL
    for docs in ([first], [second], [first, second]):
        status, reply = ask_documents(GENERIC_QUESTION, docs)
        assert status == 200 and reply["grounded"] is False and reply["citations"] == []
    sent = len(ai.calls)
    status, reply = ask_documents(GENERIC_QUESTION, [first, second], owner="bob")
    assert status == 404 and "citations" not in reply and len(ai.calls) == sent


@pytest.mark.parametrize("field", ["source_version", "extraction_version", "content_sha256"])
def test_stale_evidence_is_rejected_before_publication(ai, services, monkeypatch, field):
    doc = ready_pdf(services, multipage(DROPS, WARRANTY))
    original = assistant.retrieve

    def drift(*args, **kwargs):
        retrieved = original(*args, **kwargs)
        assert len(retrieved) == 2 and "_replacement_window" in retrieved[0]
        services[0].update_item(Key={"doc_id": doc}, UpdateExpression="SET #field=:v",
                                ExpressionAttributeNames={"#field": field},
                                ExpressionAttributeValues={":v": "changed"})
        return retrieved

    monkeypatch.setattr(assistant, "retrieve", drift)
    status, reply = ask_documents(GENERIC_QUESTION, [doc])
    assert status == 409 and "citations" not in reply and ai.calls == []
