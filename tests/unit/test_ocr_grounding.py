import hashlib
import json
import os
from pathlib import Path
from unittest.mock import Mock

import pytest

from policy_assistant import app
from tests.unit.test_coverage_grounding import ai, ask_documents, response, services  # noqa: F401
from tests.unit.test_ingestion import put_pdf, submit_versioned, upload, version_payload
from tests.unit.test_public_app import request, run_worker

MAXIMUM = "According to the scanned policy, what is the maximum processing time?"
COVERAGE = "Does the scanned policy cover electronics?"
PROCESSING = "Maximum processing time is 5 business days."
EXCLUSION = "Exception: electronics are not covered."
OTHER = "Processing time inquiries go to customer support."
FIXTURE_PAGES = [
    ["SCANNED POLICY - PAGE 1", "Company: Dong Bang Fruit (fictional).",
     "Refund within 10 days if product is defective.", EXCLUSION],
    ["SCANNED POLICY - PAGE 2", PROCESSING, "Customer must provide the original invoice.",
     "Hotline 1900 0000 (fictional)."],
]


@pytest.fixture
def processed_scan(ai, services, monkeypatch):
    directory = Path(os.getenv("POLICYOS_RUNTIME_FIXTURES") or
                     Path(__file__).resolve().parents[3] / "policyos-runtime-fixtures")
    if not directory.is_dir():
        pytest.skip("Local runtime PDF fixtures are unavailable")
    raw = (directory / "policy-scanned-en-final.pdf").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == "996ea17821f5095bb1027a0c0e5a00639c518309df9ffae6e0a82bcc9bebe56d"
    monkeypatch.setenv("TEXTRACT_OCR_ENABLED", "true")
    textract = Mock()
    textract.start_document_text_detection.return_value = {"JobId": "synthetic-ocr"}
    app._service()._clients["textract"] = textract

    def process(pages):
        textract.get_document_text_detection.return_value = {"JobStatus": "SUCCEEDED",
            "DocumentMetadata": {"Pages": len(pages)}, "Blocks": [
                {"BlockType": "LINE", "Page": page, "Text": line}
                for page, lines in enumerate(pages, 1) for line in lines]}
        session = upload(services, raw, require_version=True)
        version = put_pdf(services, session, raw)
        assert submit_versioned(version_payload(session, version, raw))[0] == 200
        doc = session["doc_id"]
        assert run_worker(doc) == {"batchItemFailures": []}
        assert request(f"/documents/{doc}/status")[1]["status"] == "ocr_pending"
        assert run_worker(doc) == {"batchItemFailures": []}
        assert request(f"/documents/{doc}/status")[1]["status"] == "processed"
        for page, lines in enumerate(pages, 1):
            status, text = request(f"/documents/{doc}/text", params={"page": str(page)})
            expected = "\n".join(lines)
            assert status == 200 and text["chunks"] == [expected[n:n + 1400] for n in range(0, len(expected), 1200)]
        assert textract.start_document_text_detection.call_args.kwargs["DocumentLocation"]["S3Object"]["Version"] == version
        return doc

    return process


def generate(monkeypatch, ai, answer, pages, structured=False):
    def converse(**options):
        sources = json.loads(options["messages"][0]["content"][0]["text"])["source_data"]
        ids = {source["page"]: source["source_id"] for source in sources}
        requested = [ids.get(page, "S999") for page in pages]
        if structured:
            return response({"answer": "Summary", "sources": [], "parts": [
                {"text": answer, "status": "supported", "sources": requested}]})
        return response({"answer": answer, "sources": requested})

    monkeypatch.setattr(ai, "converse", converse)


@pytest.mark.parametrize(("answer", "pages", "expected"), [
    ("5 business days.", [2], True),
    ("The maximum processing time is five business days.", [2], True),
    ("Processing will take no more than five working days.", [2], True),
    ("Thời gian xử lý tối đa là năm ngày làm việc.", [2], True),
    ("Tối đa 5 ngày làm việc.", [2], True),
    ("No more than five business days.", [2], True),
    ("5 calendar days.", [2], False),
    ("5 days.", [2], False),
    ("At least 5 business days.", [2], False),
    ("The minimum processing time is 5 business days.", [2], False),
    ("The maximum processing time is not 5 business days.", [2], False),
    ("6 business days.", [2], False),
    ("5 business days if approved.", [2], False),
])
def test_pinned_ocr_duration_checks_value_unit_and_support(ai, processed_scan, monkeypatch, answer, pages, expected):
    doc = processed_scan([[EXCLUSION, OTHER], [PROCESSING]])
    generate(monkeypatch, ai, answer, pages, structured=len(pages) > 1)
    status, result = ask_documents(MAXIMUM, [doc])
    assert status == 200 and result["grounded"] is expected
    assert [citation["page"] for citation in result["citations"]] == ([2] if expected else [])
    if expected:
        assert result["answer"] == answer
    if len(pages) > 1:
        assert result["answer_parts"][0]["source_ids"] == [result["citations"][0]["source_id"]]


@pytest.mark.parametrize("pages", [[1], [1, 2]])
def test_processing_time_rejects_citations_to_unretrieved_pages(ai, processed_scan, monkeypatch, pages):
    doc = processed_scan([[EXCLUSION, OTHER], [PROCESSING]])
    generate(monkeypatch, ai, "5 business days.", pages, structured=len(pages) > 1)
    status, result = ask_documents(MAXIMUM, [doc])
    assert status == 502
    assert "citations" not in result


@pytest.mark.parametrize(("answer", "expected"), [
    ("No, electronics are not covered.", True),
    ("Electronic items are excluded from coverage.", True),
    ("Không áp dụng cho hàng điện tử.", True),
    ("Hàng điện tử không được bảo hành.", True),
    ("The policy does not cover electronics.", True),
    ("No, the policy excludes electronics.", True),
    ("Electronics are covered.", False),
    ("Electronics are not excluded.", False),
    ("Electronics aren’t covered.", True),
    ("Yes, electronics are not covered.", False),
    ("Electronics are excluded only for corporate buyers.", False),
])
def test_pinned_ocr_coverage_checks_polarity(ai, processed_scan, monkeypatch, answer, expected):
    doc = processed_scan(FIXTURE_PAGES)
    generate(monkeypatch, ai, answer, [1])
    status, result = ask_documents(COVERAGE, [doc])
    assert status == 200 and result["grounded"] is expected
    assert [citation["page"] for citation in result["citations"]] == ([1] if expected else [])


@pytest.mark.parametrize("claim", [OTHER, "Minimum processing time is 5 business days.",
                                    "Maximum processing time is 5 calendar days.",
                                    "Maximum processing time is 5 business days if approved.",
                                    "Maximum processing time is 5 business days; only after approval.",
                                    "Maximum processing time is 5 business days\nfor approved claims only."])
def test_actual_clause_must_support_ocr_answer(ai, processed_scan, monkeypatch, claim):
    doc = processed_scan([[EXCLUSION], [claim]])
    generate(monkeypatch, ai, "5 business days.", [2])
    status, result = ask_documents(MAXIMUM, [doc])
    assert status == 200 and result["grounded"] is False and result["citations"] == []


def test_ocr_ownership_and_unretrieved_page_rejected(ai, processed_scan, monkeypatch):
    doc = processed_scan([[EXCLUSION], [PROCESSING]])
    assert ask_documents(COVERAGE, [doc], owner="bob")[0] == 404 and not ai.calls
    generate(monkeypatch, ai, "Electronics are excluded.", [2])
    status, result = ask_documents(COVERAGE, [doc])
    assert status == 502 and "citations" not in result


def test_production_fixture_maximum_and_unrelated_conditions(ai, processed_scan, monkeypatch):
    doc = processed_scan(FIXTURE_PAGES)
    generate(monkeypatch, ai, "According to the policy, the maximum processing time is five business days.", [2])
    status, result = ask_documents(MAXIMUM + "\nReply in English with only the duration.", [doc])
    assert status == 200 and result["grounded"] is True
    citation, = result["citations"]
    assert citation["page"] == 2 and "_ocr" not in citation


@pytest.mark.parametrize(("question", "pages", "answer", "cited"), [
    (MAXIMUM, [["Maximum processing time is 6 business days."], [PROCESSING]], "5 business days.", [2]),
    (MAXIMUM, [["Maximum processing time is 6 business days." + " Background material." * 100],
               [PROCESSING]], "5 business days.", [2]),
    (COVERAGE, [["Electronics are covered."], ["Electronic items are excluded."]], "Electronics are covered.", [1]),
])
def test_conflicting_ocr_facts_abstain(ai, processed_scan, monkeypatch, question, pages, answer, cited):
    doc = processed_scan(pages)
    generate(monkeypatch, ai, answer, cited)
    status, result = ask_documents(question, [doc])
    assert status == 200 and result["grounded"] is False and result["citations"] == []


@pytest.mark.parametrize(("question", "source", "answer", "expected"), [
    (MAXIMUM, "Maximum processing time is 5\nbusiness days.", "Five working days.", True),
    (COVERAGE, "Electronics are covered\nfor commercial buyers only.", "Electronics are covered.", False),
    (COVERAGE, "The policy excludes electronic items.", "Electronics are excluded.", True),
    ("Does the scanned policy exclude electronics?", EXCLUSION, "Electronics are covered.", False),
    ("Does the scanned policy exclude electronics?", EXCLUSION, "Yes, electronics are excluded.", True),
])
def test_explicit_ocr_questions_handle_wrap_aliases_and_exclusion(ai, processed_scan, monkeypatch,
                                                                question, source, answer, expected):
    doc = processed_scan([[source], [OTHER]])
    generate(monkeypatch, ai, answer, [1])
    status, result = ask_documents(question, [doc])
    assert status == 200 and result["grounded"] is expected
    assert [citation["page"] for citation in result["citations"]] == ([1] if expected else [])


def test_document_specific_maximum_is_not_fixed_to_fixture_value_or_page(ai, processed_scan, monkeypatch):
    doc = processed_scan([["The maximum processing time is ten calendar days."], [EXCLUSION]])
    generate(monkeypatch, ai, "The maximum processing time is 10 calendar days.", [1])
    status, result = ask_documents(MAXIMUM, [doc])
    assert status == 200 and result["grounded"] is True
    assert [c["page"] for c in result["citations"]] == [1]


@pytest.mark.parametrize(("question", "source", "answer"), [
    (MAXIMUM, "Maximum processing time is 5 business days.", "5 business days."),
    (COVERAGE, "Electronics are covered.", "Electronics are covered."),
])
def test_ocr_overlap_cannot_strip_preceding_qualifier(ai, processed_scan, monkeypatch, question, source, answer):
    room = 1200 - len("For approved claims only, ") - 2
    page = "x" * room + ". For approved claims only, " + source + " " + "Notes. " * 30
    assert page[1200:].startswith(source)
    doc = processed_scan([[page], [OTHER]])
    generate(monkeypatch, ai, answer, [1])
    status, result = ask_documents(question, [doc])
    assert status == 200 and result["grounded"] is False and result["citations"] == []


def test_ocr_coverage_does_not_drop_explicit_receipt_qualification(ai, processed_scan, monkeypatch):
    doc = processed_scan([["Electronics are covered.", "An original receipt is required to claim coverage."], [OTHER]])
    generate(monkeypatch, ai, "Yes, electronics are covered.", [1])
    status, result = ask_documents(COVERAGE, [doc])
    assert status == 200 and result["grounded"] is False and result["citations"] == []

@pytest.mark.parametrize(("question", "page", "answer"), [
    (MAXIMUM, 2, "Thời gian xử lý tối đa là 5 ngày làm việc."),
    (COVERAGE, 1, "Chính sách không bao gồm thiết bị điện tử."),
])
def test_single_ocr_fact_prompt_excludes_unrelated_examples(ai, processed_scan, monkeypatch, question, page, answer):
    doc = processed_scan(FIXTURE_PAGES)

    def converse(**options):
        prompt = options["system"][0]["text"]
        assert "single fact asked about" in prompt and "without parts" in prompt
        assert "Example safe wording" not in prompt
        sources = json.loads(options["messages"][0]["content"][0]["text"])["source_data"]
        assert [item["page"] for item in sources] == [page]
        source, = [item for item in sources if item["page"] == page]
        return response({"answer": answer, "sources": [source["source_id"]]})

    monkeypatch.setattr(ai, "converse", converse)
    status, result = ask_documents(question, [doc])
    assert status == 200 and result["grounded"] is True
    assert result["answer"] == answer
    assert [source["page"] for source in result["citations"]] == [page]


@pytest.mark.parametrize(("answer", "expected"), [
    ('The maximum processing time is 5 business days. Quoted sentence: "Maximum processing time is 5 business days."', True),
    ('The maximum processing time is 5 business days. Supporting sentence (original language): "Maximum processing time is 5 business days."', True),
    ('Five working days. Source quote: “Maximum processing time is 5 business days.”', True),
    ('5 business days. Quoted sentence: "Maximum processing time is five working days."', False),
    ('6 business days. Quoted sentence: "Maximum processing time is 5 business days."', False),
    ('5 business days. Quoted sentence: "Maximum processing time is 5 business days." No approval needed.', False),
    ('5 calendar days. Quoted sentence: "Maximum processing time is 5 business days."', False),
    ('5 business days. Eligibility waived: "Maximum processing time is 5 business days."', False),
])
def test_redundant_ocr_quote_must_repeat_the_same_fact_and_be_verbatim(ai, processed_scan, monkeypatch, answer, expected):
    doc = processed_scan(FIXTURE_PAGES)
    generate(monkeypatch, ai, answer, [2], structured=True)
    status, result = ask_documents(MAXIMUM, [doc])
    assert status == 200 and result["grounded"] is expected
    if expected:
        assert result["answer"] == answer.split(". ", 1)[0] + "."
        assert result["answer_parts"][0]["text"] == result["answer"]
        assert [source["page"] for source in result["citations"]] == [2]
    else:
        assert result["citations"] == []


def test_redundant_quote_support_uses_the_source_duration_not_a_fixed_answer(ai, processed_scan, monkeypatch):
    clause = "Maximum processing time is 12 calendar days."
    doc = processed_scan([[EXCLUSION], [clause]])
    answer = f'12 calendar days. Source excerpt: "{clause}"'
    generate(monkeypatch, ai, answer, [2])
    status, result = ask_documents(MAXIMUM, [doc])
    assert status == 200 and result["grounded"] is True
    assert result["answer"] == "12 calendar days."
    assert [source["page"] for source in result["citations"]] == [2]
