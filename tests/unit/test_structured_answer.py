"""Validate model output before private history is persisted."""
import pytest
from tests.unit.test_public_app import services, ai, ready, request  # noqa: F401


def response(value, name="emit_policy_answer", stop="tool_use", duplicate=False):
    block={"toolUse":{"toolUseId":"answer-1","name":name,"input":value}}
    return {"stopReason":stop,"output":{"message":{"content":[block,block] if duplicate else [block]}}}


def test_structured_output_only_allows_retrieved_sources_and_saves_valid_answer(services, ai, monkeypatch):
    monkeypatch.setenv("BEDROCK_MODEL_ID","global.anthropic.claude-haiku-5-5")
    data=ready(services)
    code,result=request("/ask","POST",data={"question":"Refund deadline?","document_ids":[data["doc_id"]]})
    assert code==200 and result["grounded"] and result["citations"][0]["doc_id"]==data["doc_id"]
    config=ai.calls[-1]["toolConfig"]
    assert len(config["tools"])==1 and "systemTool" not in config["tools"][0]
    assert config["toolChoice"]=={"tool":{"name":"emit_policy_answer"}}
    allowed=config["tools"][0]["toolSpec"]["inputSchema"]["json"]["properties"]["sources"]["items"]["enum"]
    assert allowed and all(source.startswith("S") for source in allowed)
    assert request("/conversations")[1]["conversations"][0]["answer"]==result["answer"]


@pytest.mark.parametrize("output",[
    pytest.param(None, id="non-mapping-envelope"),
    pytest.param(
        {"stopReason": "tool_use", "output": {"message": {"content": [{"toolUse": []}]}}},
        id="non-mapping-tool-use",
    ),
    pytest.param(
        {"stopReason": "tool_use", "output": {"message": {"content": {"text": "Unexpected object"}}}},
        id="non-array-content",
    ),
    response({"answer":"Claim","sources":["UNKNOWN"]}),
    response({"answer":"Claim","sources":["S1"]},name="delete_account"),
    response({"answer":"Claim","sources":["S1"]},duplicate=True),
    response({"answer":"Claim","sources":["S1"]},stop="max_tokens"),
    response({"answer":"Claim","sources":["S1"],"operation":"refund"}),
    response(["unexpected array"]),
    response({"sources":["S1"]}),
    response({"answer":"a"*1501,"sources":["S1"]}),
    {"stopReason":"end_turn","output":{"message":{"content":[{"text":'{"answer":"Claim","sources":["S1"]}'}]}}},
])
def test_invalid_or_unexpected_model_output_is_rejected_without_history(services, ai, monkeypatch, output):
    monkeypatch.setenv("BEDROCK_MODEL_ID","global.anthropic.claude-haiku-5-5")
    data=ready(services)
    monkeypatch.setattr(ai,"converse",lambda **kwargs:output)
    code,result=request("/ask","POST",data={"question":"Refund deadline?","document_ids":[data["doc_id"]]})
    assert code==502 and result["error"]=="Bad gateway"
    assert "invalid sourced answer" in result["message"]
    assert request("/conversations")[1]["conversations"]==[]


def test_multi_part_answer_preserves_only_verified_source_links(services, ai, monkeypatch):
    data = ready(services)
    output = response({
        "answer": "Model summary is not used.",
        "sources": ["S1"],
        "parts": [
            {"text": "Refunds must be requested within 30 days.", "status": "supported", "sources": ["S1"]},
            {"text": "The shipping fee is unspecified.", "status": "missing", "sources": []},
        ],
    })
    output["output"]["message"]["content"].insert(0, {"text": "Non-tool provider content."})
    monkeypatch.setattr(ai, "converse", lambda **_: output)
    code, result = request("/ask", "POST", data={"question": "Refund deadline and shipping fee?", "document_ids": [data["doc_id"]]})
    assert code == 200 and result["grounded"]
    assert [part["source_ids"] for part in result["answer_parts"]] == [["S1"], []]
    assert "Model summary" not in result["answer"]
    assert "shipping fee is unspecified" not in result["answer"]
    assert result["citations"][0]["source_id"] == "S1"
    assert request("/conversations")[1]["conversations"][0]["answer_parts"] == result["answer_parts"]


def test_all_missing_parts_use_server_fallback_in_answer_and_history(services, ai, monkeypatch):
    doc = ready(services)
    output = response({
        "answer": "A refund is guaranteed.",
        "sources": [],
        "parts": [
            {"text": "The shipping fee is waived.", "status": "missing", "sources": []},
            {"text": "The refund arrives tomorrow.", "status": "missing", "sources": []},
        ],
    })
    monkeypatch.setattr(ai, "converse", lambda **_: output)

    code, result = request("/ask", "POST", data={
        "question": "What are the refund deadline and shipping fee?",
        "document_ids": [doc["doc_id"]],
    })
    fallback = "Tôi không có đủ bằng chứng trong tài liệu để trả lời câu hỏi này."
    assert code == 200
    assert result["answer"] == fallback
    assert result["answer_parts"] == [{"text": fallback, "status": "missing", "source_ids": []}]
    assert result["grounded"] is False and result["citations"] == []
    history = request("/conversations")[1]["conversations"]
    assert len(history) == 1
    for field in ("answer", "answer_parts", "grounded", "citations"):
        assert history[0][field] == result[field]


@pytest.mark.parametrize(("status", "source_ids"), [
    ("supported", []),
    ("supported", ["UNKNOWN"]),
    ("missing", ["S1"]),
    ("conflicting", ["S1", "S1"]),
])
def test_invalid_part_evidence_is_rejected(services, ai, monkeypatch, status, source_ids):
    data = ready(services)
    monkeypatch.setattr(ai, "converse", lambda **_: response({
        "answer": "Short summary.", "sources": ["S1"],
        "parts": [{"text": "A policy claim.", "status": status, "sources": source_ids}],
    }))
    assert request("/ask", "POST", data={"question": "Refund deadline?", "document_ids": [data["doc_id"]]})[0] == 502
    assert request("/conversations")[1]["conversations"] == []

def test_verbatim_document_quote_prompt_does_not_supply_a_refund_trigger(services, ai, monkeypatch):
    doc = ready(services)
    observed = []

    def converse(**options):
        observed.append(options["system"][0]["text"])
        return response({"answer": "Refunds must be requested within 30 days.", "sources": ["S1"]})

    monkeypatch.setattr(ai, "converse", converse)
    code, result = request("/ask", "POST", data={
        "question": "Quote the exact clause about the refund deadline.",
        "source_scope": "documents",
        "document_ids": [doc["doc_id"]],
    })
    assert code == 200 and result["grounded"] is True
    prompt, = observed
    assert "verbatim from the supplied" in prompt and "without parts" in prompt
    assert "staff" not in prompt and "Example safe wording" not in prompt
