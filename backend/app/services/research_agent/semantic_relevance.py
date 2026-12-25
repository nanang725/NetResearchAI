from __future__ import annotations

import json
from typing import Any, Callable

from app.services.llm_json import (
    LLMJSONError,
    classify_llm_exception,
    parse_json_object,
    response_content,
    safe_diagnostics,
)


RELEVANCE_STATUSES = {
    "direct",
    "partial",
    "uncertain",
    "irrelevant",
    "unassessed",
}

_STATUS_PRIORITY = {
    "unassessed": 0,
    "irrelevant": 1,
    "uncertain": 2,
    "partial": 3,
    "direct": 4,
}

_JUDGED_RELEVANCE_STATUSES = {
    "direct",
    "partial",
    "uncertain",
    "irrelevant",
}


def source_relevance_key(source: dict[str, Any]) -> str:
    source_type = str(source.get("source_type") or "")
    if source_type == "local_full_text":
        return (
            f"local:{source.get('paper_id')}:"
            f"{source.get('chunk_id')}"
        )
    if source_type == "external_arxiv_abstract":
        return f"external:{source.get('arxiv_id')}"
    return (
        f"{source_type}:{source.get('paper_id')}:"
        f"{source.get('chunk_id')}:{source.get('arxiv_id')}"
    )


def merge_relevance_status(left: str | None, right: str | None) -> str | None:
    candidates = [
        value
        for value in (left, right)
        if value in RELEVANCE_STATUSES
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda value: _STATUS_PRIORITY[value])


def _source_indices(result: dict[str, Any]) -> list[int]:
    return [
        index
        for index, source in enumerate(result.get("sources", []))
        if isinstance(source, dict)
        and source.get("source_type") in {
            "local_full_text",
            "external_arxiv_abstract",
        }
        and str(source.get("excerpt") or "").strip()
    ]


def _summarize_sources(sources: list[dict[str, Any]]) -> dict[str, Any]:
    counts = {
        status: 0
        for status in (
            "direct",
            "partial",
            "uncertain",
            "irrelevant",
            "unassessed",
        )
    }
    relevant_paper_ids: list[int] = []
    uncertain_paper_ids: list[int] = []
    for source in sources:
        status = source.get("relevance_status")
        if status not in RELEVANCE_STATUSES:
            counts["unassessed"] += 1
            continue
        counts[status] += 1
        if source.get("source_type") != "local_full_text":
            continue
        paper_id = source.get("paper_id")
        if not isinstance(paper_id, int):
            continue
        if status == "direct" and paper_id not in relevant_paper_ids:
            relevant_paper_ids.append(paper_id)
        if status == "uncertain" and paper_id not in uncertain_paper_ids:
            uncertain_paper_ids.append(paper_id)
    return {
        "counts": counts,
        "relevant_paper_ids": relevant_paper_ids,
        "uncertain_paper_ids": uncertain_paper_ids,
    }


def _sync_standard_data_fields(result: dict[str, Any]) -> dict[str, Any]:
    """Keep the standard data envelope aligned with enrichment fields."""
    data = result.get("data")
    if not isinstance(data, dict):
        return result
    synchronized = dict(data)
    for key in (
        "sources",
        "relevant_paper_ids",
        "uncertain_paper_ids",
        "relevance_summary",
    ):
        if key in result:
            synchronized[key] = result[key]
    result["data"] = synchronized
    return result


def annotate_unassessed_search_results(
    result: dict[str, Any],
    *,
    method: str,
    reason: str,
    attempted: bool = False,
    diagnostics: list[dict[str, Any]] | None = None,
    relevance_status: str = "unassessed",
    evidence_purpose: str = "claim_evidence",
) -> tuple[dict[str, Any], dict[str, Any]]:
    if relevance_status not in {"unassessed", "uncertain"}:
        relevance_status = "uncertain"
    enriched = dict(result)
    sources = [
        dict(source) if isinstance(source, dict) else source
        for source in result.get("sources", [])
    ]
    items: list[dict[str, Any]] = []
    for index, source in enumerate(sources):
        if not isinstance(source, dict):
            continue
        if source.get("source_type") not in {
            "local_full_text",
            "external_arxiv_abstract",
        }:
            continue
        source.update(
            {
                "relevance_status": relevance_status,
                "relevance_confidence": None,
                "relevance_reason": reason,
                "relevance_method": method,
                "evidence_purpose": evidence_purpose,
                "report_eligible": (
                    evidence_purpose == "claim_evidence"
                    and relevance_status in {"direct", "partial"}
                ),
                "source_integrity": "unverified",
            }
        )
        items.append(
            {
                "source_index": index,
                "source_key": source_relevance_key(source),
                "paper_id": source.get("paper_id"),
                "chunk_id": source.get("chunk_id"),
                "status": relevance_status,
                "confidence": None,
                "reason": reason,
                "method": method,
            }
        )

    summary = _summarize_sources(sources)
    enriched["sources"] = sources
    enriched["relevant_paper_ids"] = summary["relevant_paper_ids"]
    enriched["uncertain_paper_ids"] = summary["uncertain_paper_ids"]
    enriched["relevance_summary"] = {
        "method": method,
        "attempted": attempted,
        "usable": False,
        **summary["counts"],
    }
    enriched = _sync_standard_data_fields(enriched)
    audit = {
        "stage": "candidate_relevance",
        "method": method,
        "attempted": attempted,
        "usable": False,
        "complete": False,
        "items": items,
        "summary": summary["counts"],
        "diagnostics": diagnostics or [],
    }
    return enriched, audit


def assess_search_results(
    result: dict[str, Any],
    *,
    query: str,
    research_question: str,
    client: Any,
    model_name: str,
    consume_llm_call: Callable[[], None],
    max_candidates: int = 10,
    evidence_purpose: str = "claim_evidence",
) -> tuple[dict[str, Any], dict[str, Any]]:
    """
    Semantically assess a broad candidate set without threshold filtering.

    The retrieval list is never shortened here. Missing, malformed or failed
    judgments are retained as ``uncertain`` so an API failure cannot discard
    evidence or terminate a research run.
    """
    local_indices = _source_indices(result)
    if not local_indices:
        enriched = dict(result)
        enriched.setdefault("relevant_paper_ids", [])
        enriched.setdefault("uncertain_paper_ids", [])
        enriched.setdefault("relevance_summary", {})
        enriched = _sync_standard_data_fields(enriched)
        return enriched, {
            "stage": "candidate_relevance",
            "method": "deepseek_batch",
            "attempted": False,
            "usable": True,
            "complete": True,
            "items": [],
            "summary": {},
            "diagnostics": [],
        }

    try:
        consume_llm_call()
    except Exception as exc:
        return annotate_unassessed_search_results(
            result,
            method="deepseek_batch",
            reason="语义判断预算不可用，保留为尚未判断候选。",
            attempted=False,
            evidence_purpose=evidence_purpose,
            diagnostics=[
                {
                    "stage": "candidate_relevance",
                    "failure_kind": "budget_unavailable",
                    "error_type": type(exc).__name__,
                }
            ],
        )

    candidates = []
    for index in local_indices[:max_candidates]:
        source = result["sources"][index]
        candidates.append(
            {
                "index": index,
                "paper_id": source.get("paper_id"),
                "page_number": source.get("page_number"),
                "chunk_id": source.get("chunk_id"),
                "title": str(source.get("title") or "")[:300],
                "content": str(source.get("excerpt") or "")[:1800],
                "retrieval_signal": {
                    "rrf_score": source.get("rrf_score"),
                    "bm25_score": source.get("bm25_score"),
                    "vector_score": source.get("vector_score"),
                },
            }
        )

    prompt = f"""
You are a conservative semantic relevance assessor for a research agent.

Research query:
{query}

Research question:
{research_question}

Assess every candidate below by checking whether its actual content can
support the research question. Do not infer relevance from title similarity,
keyword overlap, retrieval rank or SQLite integrity. Those only establish
that a real local Chunk exists.

Status definitions:
- direct: the Chunk directly addresses a core aspect and can support a
  paper-grounded finding about the question.
- partial: the Chunk offers useful, limited context for one aspect but cannot
  independently support a central finding.
- uncertain: the excerpt is ambiguous, truncated or insufficient for a safe
  judgment. Preserve this status rather than guessing.
- irrelevant: the Chunk is clearly about a different topic even if it shares
  terms with the query.

Return one JSON object only:
{{"items":[{{"index":0,"status":"direct","confidence":0.0,
"reason":"short content-based reason"}}]}}

Include every candidate index exactly once. Confidence is descriptive only;
do not use it as a cut-off.

Candidates:
{json.dumps(candidates, ensure_ascii=False)}
"""
    diagnostics: list[dict[str, Any]] = []
    content: str | None = None
    try:
        response = client.chat.completions.create(
            model=model_name,
            messages=[
                {
                    "role": "system",
                    "content": (
                        "Judge research evidence semantically. Return a "
                        "complete JSON object and never invent content."
                    ),
                },
                {"role": "user", "content": prompt},
            ],
            temperature=0,
            response_format={"type": "json_object"},
            timeout=30,
        )
        content = response_content(response)
        parsed = parse_json_object(content)
    except Exception as exc:
        failure_kind = (
            exc.kind
            if isinstance(exc, LLMJSONError)
            else classify_llm_exception(exc)
        )
        diagnostics.append(
            safe_diagnostics(
                stage="candidate_relevance",
                attempt=1,
                content=content,
                finish_reason=None,
                failure_kind=failure_kind,
                error=exc,
            )
        )
        return annotate_unassessed_search_results(
            result,
            method="deepseek_batch",
            reason="语义判断调用失败，保留为不确定候选。",
            attempted=True,
            diagnostics=diagnostics,
            relevance_status="uncertain",
            evidence_purpose=evidence_purpose,
        )

    raw_items = parsed.get("items")
    if not isinstance(raw_items, list):
        diagnostics.append(
            {
                "stage": "candidate_relevance",
                "failure_kind": "incomplete_structure",
                "reason": "The response did not contain an items array.",
            }
        )
        enriched, audit = annotate_unassessed_search_results(
            result,
            method="deepseek_batch",
            reason="语义判断结构不完整，保留为不确定候选。",
            attempted=True,
            diagnostics=diagnostics,
            relevance_status="uncertain",
            evidence_purpose=evidence_purpose,
        )
        audit["usable"] = False
        audit["complete"] = False
        return enriched, audit

    judgments: dict[int, dict[str, Any]] = {}
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        index = item.get("index")
        status = item.get("status")
        if (
            isinstance(index, bool)
            or not isinstance(index, int)
            or index not in local_indices
            or status not in _JUDGED_RELEVANCE_STATUSES
            or index in judgments
        ):
            continue
        confidence = item.get("confidence")
        if (
            isinstance(confidence, bool)
            or not isinstance(confidence, (int, float))
            or not 0 <= float(confidence) <= 1
        ):
            confidence = None
        judgments[index] = {
            "status": status,
            "confidence": (
                float(confidence) if confidence is not None else None
            ),
            "reason": str(item.get("reason") or "").strip()[:1000],
        }

    enriched = dict(result)
    sources = [
        dict(source) if isinstance(source, dict) else source
        for source in result.get("sources", [])
    ]
    audit_items: list[dict[str, Any]] = []
    reported_indices: set[int] = set()
    for index, source in enumerate(sources):
        if (
            not isinstance(source, dict)
            or source.get("source_type") not in {
                "local_full_text",
                "external_arxiv_abstract",
            }
        ):
            continue
        judgment = judgments.get(index)
        if judgment is None:
            judgment = {
                "status": "uncertain",
                "confidence": None,
                "reason": "模型未返回该候选的结构化判断。",
            }
        else:
            reported_indices.add(index)
        source.update(
            {
                "relevance_status": judgment["status"],
                "relevance_confidence": judgment["confidence"],
                "relevance_reason": judgment["reason"],
                "relevance_method": "deepseek_batch",
                "evidence_purpose": evidence_purpose,
                "report_eligible": (
                    evidence_purpose == "claim_evidence"
                    and judgment["status"] in {"direct", "partial"}
                ),
                "source_integrity": "unverified",
            }
        )
        audit_items.append(
            {
                "source_index": index,
                "source_key": source_relevance_key(source),
                "paper_id": source.get("paper_id"),
                "chunk_id": source.get("chunk_id"),
                **judgment,
                "method": "deepseek_batch",
            }
        )

    complete = (
        len(reported_indices) == min(len(local_indices), max_candidates)
    )
    usable = bool(reported_indices)
    if not complete:
        diagnostics.append(
            {
                "stage": "candidate_relevance",
                "failure_kind": "incomplete_items",
                "expected_count": min(len(local_indices), max_candidates),
                "returned_count": len(reported_indices),
            }
        )
    summary = _summarize_sources(sources)
    enriched["sources"] = sources
    enriched["relevant_paper_ids"] = summary["relevant_paper_ids"]
    enriched["uncertain_paper_ids"] = summary["uncertain_paper_ids"]
    enriched["relevance_summary"] = {
        "method": "deepseek_batch",
        "attempted": True,
        "usable": usable,
        **summary["counts"],
    }
    enriched = _sync_standard_data_fields(enriched)
    audit = {
        "stage": "candidate_relevance",
        "method": "deepseek_batch",
        "attempted": True,
        "usable": usable,
        "complete": complete,
        "items": audit_items,
        "summary": summary["counts"],
        "diagnostics": diagnostics,
    }
    return enriched, audit
