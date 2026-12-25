from __future__ import annotations

import json
from types import SimpleNamespace

from app.services.research_agent.semantic_relevance import (
    assess_search_results,
    source_relevance_key,
)


def _candidate(paper_id: int, chunk_id: int) -> dict:
    return {
        "source_type": "local_full_text",
        "paper_id": paper_id,
        "page_number": 1,
        "chunk_id": chunk_id,
        "title": f"Paper {paper_id}",
        "excerpt": f"Evidence from paper {paper_id}, chunk {chunk_id}.",
        "relevance_status": None,
    }


def _result(count: int) -> dict:
    return {
        "sources": [
            _candidate(index, index * 10)
            for index in range(1, count + 1)
        ],
        "result_count": count,
    }


def _standard_result(count: int) -> dict:
    result = _result(count)
    result["data"] = json.loads(
        json.dumps(
            {
                "sources": result["sources"],
                "result_count": count,
                "relevant_paper_ids": [],
                "uncertain_paper_ids": [],
                "relevance_summary": {},
            }
        )
    )
    return result


def _response(payload: dict) -> SimpleNamespace:
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(
                    content=json.dumps(payload, ensure_ascii=False)
                ),
                finish_reason="stop",
            )
        ]
    )


class _Client:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.chat = SimpleNamespace(
            completions=SimpleNamespace(create=self.create)
        )

    def create(self, **_kwargs):
        if self.error is not None:
            raise self.error
        return self.response


def test_semantic_assessment_preserves_recall_and_marks_direct_candidates():
    original = _result(3)
    consumed = []
    client = _Client(
        _response(
            {
                "items": [
                    {
                        "index": 0,
                        "status": "direct",
                        "confidence": 0.91,
                        "reason": "Directly studies the research question.",
                    },
                    {
                        "index": 1,
                        "status": "irrelevant",
                        "confidence": 0.88,
                        "reason": "Shares a keyword but studies another topic.",
                    },
                    {
                        "index": 2,
                        "status": "uncertain",
                        "confidence": 0.25,
                        "reason": "The excerpt is too short to judge.",
                    },
                ]
            }
        )
    )

    enriched, audit = assess_search_results(
        original,
        query="student AI wellbeing",
        research_question="How does generative AI affect university students?",
        client=client,
        model_name="test-model",
        consume_llm_call=lambda: consumed.append(True),
    )

    assert len(enriched["sources"]) == 3
    assert [item["relevance_status"] for item in enriched["sources"]] == [
        "direct",
        "irrelevant",
        "uncertain",
    ]
    assert enriched["relevant_paper_ids"] == [1]
    assert enriched["uncertain_paper_ids"] == [3]
    assert audit["complete"] is True
    assert audit["usable"] is True
    assert consumed == [True]
    assert original["sources"][0]["relevance_status"] is None


def test_semantic_assessment_synchronizes_standard_data_fields():
    original = _standard_result(3)
    client = _Client(
        _response(
            {
                "items": [
                    {
                        "index": 0,
                        "status": "direct",
                        "confidence": 0.9,
                        "reason": "Directly relevant.",
                    },
                    {
                        "index": 1,
                        "status": "irrelevant",
                        "confidence": 0.9,
                        "reason": "Different topic.",
                    },
                    {
                        "index": 2,
                        "status": "uncertain",
                        "confidence": 0.4,
                        "reason": "Insufficient excerpt.",
                    },
                ]
            }
        )
    )

    enriched, _audit = assess_search_results(
        original,
        query="topic",
        research_question="question",
        client=client,
        model_name="test-model",
        consume_llm_call=lambda: None,
    )

    assert enriched["data"]["sources"] == enriched["sources"]
    assert enriched["data"]["relevant_paper_ids"] == [1]
    assert enriched["data"]["uncertain_paper_ids"] == [3]
    assert (
        enriched["data"]["relevance_summary"]
        == enriched["relevance_summary"]
    )
    assert original["data"]["sources"][0]["relevance_status"] is None
    assert original["data"]["relevant_paper_ids"] == []


def test_incomplete_semantic_response_keeps_missing_items_uncertain():
    consumed = []
    client = _Client(
        _response(
            {
                "items": [
                    {
                        "index": 0,
                        "status": "direct",
                        "confidence": 0.8,
                        "reason": "Relevant evidence.",
                    }
                ]
            }
        )
    )

    enriched, audit = assess_search_results(
        _result(2),
        query="topic",
        research_question="question",
        client=client,
        model_name="test-model",
        consume_llm_call=lambda: consumed.append(True),
    )

    assert enriched["sources"][0]["relevance_status"] == "direct"
    assert enriched["sources"][1]["relevance_status"] == "uncertain"
    assert audit["complete"] is False
    assert audit["usable"] is True
    assert audit["diagnostics"][0]["failure_kind"] == "incomplete_items"


def test_semantic_timeout_degrades_all_candidates_to_uncertain():
    result = _result(2)
    enriched, audit = assess_search_results(
        result,
        query="topic",
        research_question="question",
        client=_Client(error=TimeoutError("upstream timed out")),
        model_name="test-model",
        consume_llm_call=lambda: None,
    )

    assert [item["relevance_status"] for item in enriched["sources"]] == [
        "uncertain",
        "uncertain",
    ]
    assert audit["usable"] is False
    assert audit["diagnostics"][0]["failure_kind"] == "timeout"
    assert {
        item["source_key"] for item in audit["items"]
    } == {
        source_relevance_key(item) for item in result["sources"]
    }


def test_unavailable_judgment_budget_does_not_fail_research():
    def unavailable() -> None:
        raise RuntimeError("reserved for final report")

    enriched, audit = assess_search_results(
        _standard_result(1),
        query="topic",
        research_question="question",
        client=_Client(error=AssertionError("must not be called")),
        model_name="test-model",
        consume_llm_call=unavailable,
    )

    assert enriched["sources"][0]["relevance_status"] == "unassessed"
    assert enriched["data"]["sources"] == enriched["sources"]
    assert enriched["data"]["relevant_paper_ids"] == []
    assert enriched["data"]["uncertain_paper_ids"] == []
    assert (
        enriched["data"]["relevance_summary"]
        == enriched["relevance_summary"]
    )
    assert audit["attempted"] is False
    assert audit["diagnostics"][0]["failure_kind"] == "budget_unavailable"
