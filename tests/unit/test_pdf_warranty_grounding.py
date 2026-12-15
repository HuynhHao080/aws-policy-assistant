import hashlib
import json
import os
from pathlib import Path

import pytest

from policy_assistant import assistant
from tests.unit.pdf_fixture import pdf_bytes
from tests.unit.test_coverage_grounding import ask_documents, ready_pdf
from tests.unit.test_public_app import ai, request, services  # noqa: F401
from tests.unit.test_structured_answer import response


REPLACEMENT = (
    "Theo PDF Samsung, nếu thiết bị di động hư hỏng trong điều kiện bảo hành, "
    "thời hạn áp dụng đổi mới là bao nhiêu ngày và tính từ mốc nào?"
)
BATTERY = (
    "Dung lượng pin của Máy Được Bảo Hành phải xuống dưới bao nhiêu phần trăm "
    "so với thông số kỹ thuật gốc của máy?"
)
REPLACEMENT_RULE = (
    "Doi voi thiet bi di dong, hu hong du dieu kien bao hanh, duoc doi moi "
    "trong vong 25 ngay lam viec ke tu ngay nhan hang."
)
BATTERY_RULE = (
    "Doi voi thiet bi duoc bao hanh su dung pin sac tich hop, dung luong pin "
    "phai xuong duoi 85% so voi dung luong goc."
)


def use_model(ai, monkeypatch, mutate=lambda text: text):
    calls = []

    def echo(**options):
        prompt = json.loads(options["messages"][0]["content"][0]["text"])
        source, = prompt["source_data"]
        assert "quoting one complete excerpt exactly" in options["system"][0]["text"]
        calls.append(source)
        return response({"answer": mutate(source["excerpt"]), "sources": [source["source_id"]]})

    monkeypatch.setattr(ai, "converse", echo)
    return calls


@pytest.mark.parametrize("filename,digest,question,page,expected", [
    ("Warranty_policy_before_Nov20.2026.pdf",
     "e58663e5e16c63b2a8ebc2eb6e3aac44908c397a66e905ef035a2dbedca78c15",
     REPLACEMENT, 3, "14 ngày kể từ ngày khởi động hợp lệ đầu tiên"),
    ("261028_applecareplus_vn.pdf",
     "6a1281243b8e59558ae219968c58e6d1afd308f744eaab958c0d64db23a3fddf",
     BATTERY, 2, "xuống dưới tám mươi phần trăm (80%)"),
])
def test_complete_rule_in_real_multipage_pdf(ai, services, monkeypatch, filename, digest, question, page, expected):
    fixture_dir = os.getenv("POLICYOS_PUBLIC_WARRANTY_PDFS")
    if not fixture_dir:
        pytest.skip("Set POLICYOS_PUBLIC_WARRANTY_PDFS to the approved original public PDFs")
    raw = (Path(fixture_dir) / filename).read_bytes()
    assert hashlib.sha256(raw).hexdigest() == digest
    doc_id = ready_pdf(services, raw)
    calls = use_model(ai, monkeypatch)
    code, result = ask_documents(question, [doc_id])
    assert code == 200 and result["grounded"] and expected in result["answer"]
    assert [(c["doc_id"], c["page"]) for c in result["citations"]] == [(doc_id, page)]
    citation, = result["citations"]
    assert citation["source_checksum"] == digest and citation["checksum_scope"] == "pdf"
    assert citation["document_source_version"]
    assert expected in citation["excerpt"]
    assert len(calls) == 1
    _, text = request(f"/documents/{doc_id}/text", params={"page": str(page)})
    assert text["extraction_version"] == citation["document_extraction_version"]
    assert any(expected in " ".join(chunk.split()) for chunk in text["chunks"])


@pytest.mark.parametrize("question,rule,expected", [
    (REPLACEMENT, REPLACEMENT_RULE, "25 ngay lam viec ke tu ngay nhan hang"),
    (BATTERY, BATTERY_RULE, "duoi 85%"),
])
def test_reads_rule_values_from_source_and_never_from_demo_fixture(ai, services, monkeypatch, question, rule, expected):
    calls = use_model(ai, monkeypatch)
    doc_id = ready_pdf(services, pdf_bytes(rule))
    status, payload = ask_documents(question, [doc_id])
    assert status == 200 and payload["grounded"] and expected in payload["answer"]
    assert payload["citations"][0]["page"] == 1 and len(calls) == 1


@pytest.mark.parametrize("question,rule,old,new", [
    (REPLACEMENT, REPLACEMENT_RULE, "25", "26"),
    (REPLACEMENT, REPLACEMENT_RULE, "ngay lam viec", "ngay"),
    (REPLACEMENT, REPLACEMENT_RULE, "nhan hang", "mua hang"),
    (BATTERY, BATTERY_RULE, "duoi", "khong qua"),
    (BATTERY, BATTERY_RULE, "85%", "80%"),
    (BATTERY, BATTERY_RULE, "dung luong goc", "dung luong toi da"),
    (BATTERY, BATTERY_RULE, "tich hop", "tich hop duoc thay mien phi"),
])
def test_rejects_inaccurate_or_unjustified_model_answer(ai, services, monkeypatch, question, rule, old, new):
    doc_id = ready_pdf(services, pdf_bytes(rule))
    calls = use_model(ai, monkeypatch, lambda text: text.replace(old, new))
    status, payload = ask_documents(question, [doc_id])
    assert status == 200 and not payload["grounded"] and payload["citations"] == []
    assert payload["answer"] == assistant.INSUFFICIENT_EVIDENCE and len(calls) == 1


@pytest.mark.parametrize("question,body", [
    (REPLACEMENT, "Quy dinh doi moi va bao hanh. Co 25 ngay de xu ly bao hanh."),
    (REPLACEMENT, REPLACEMENT_RULE + " " + REPLACEMENT_RULE.replace("25", "15")),
    (BATTERY, BATTERY_RULE + " " + BATTERY_RULE.replace("85%", "tam muoi phan tram (85%)")),
    (BATTERY, BATTERY_RULE + " " + BATTERY_RULE.replace("duoi", "khong qua")),
    (BATTERY, BATTERY_RULE + " Nguong nay chi ap dung trong truong hop dac biet."),
    ("Ở trang 2, " + BATTERY, BATTERY_RULE),
])
def test_no_source_wrong_page_conflict_and_additional_qualifiers_permit_no_inference(ai, services, question, body):
    status, payload = ask_documents(question, [ready_pdf(services, pdf_bytes(body))])
    assert status == 200 and not payload["grounded"] and payload["citations"] == []
    assert payload["model_id"] is None and ai.calls == []


def test_new_path_keeps_ownership_and_pinned_source_checks(ai, services, monkeypatch):
    doc_id = ready_pdf(services, pdf_bytes(BATTERY_RULE))
    status, payload = ask_documents(BATTERY, [doc_id], owner="bob")
    assert status == 404 and "citations" not in payload and ai.calls == []

    def replace_after_generation(**options):
        table, *_ = services
        table.update_item(Key={"doc_id": doc_id}, UpdateExpression="SET source_version=:v",
                          ExpressionAttributeValues={":v": "other-version"})
        source, = json.loads(options["messages"][0]["content"][0]["text"])["source_data"]
        return response({"answer": source["excerpt"], "sources": [source["source_id"]]})

    monkeypatch.setattr(ai, "converse", replace_after_generation)
    status, payload = ask_documents(BATTERY, [doc_id])
    assert status == 409 and "citations" not in payload


def test_truncated_sentence_cannot_create_a_new_rule():
    assert list(assistant.pdf_rule_evidence(REPLACEMENT_RULE, "replacement", starts_page=False)) == []
    assert list(assistant.pdf_rule_evidence(REPLACEMENT_RULE.rstrip("."), "replacement", starts_page=True)) == []
