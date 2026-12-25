from __future__ import annotations

import json
import re
from typing import Any, Callable, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.orm import Session

from app.core.exceptions import AppError
from app.models.paper import Paper, PaperChunk, PaperElement
from app.services.llm_json import (
    LLMJSONError,
    classify_llm_exception,
    parse_json_object,
    repair_messages,
    response_content,
    safe_diagnostics,
)
from app.services.retrieval_service import search_chunks_hybrid


SINGLE_PAPER_EVIDENCE_LIMIT = 6


class _AnalysisSection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    heading: str = Field(min_length=1, max_length=300)
    content: str = Field(min_length=1, max_length=6000)
    citation_ids: list[str] = Field(default_factory=list, max_length=20)
    claim_kind: Literal[
        "paper_evidence",
        "agent_synthesis",
        "scope_explanation",
    ] = "paper_evidence"


class _AnalysisDirection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["explicit", "inferred"]
    text: str = Field(min_length=1, max_length=2000)
    citation_ids: list[str] = Field(default_factory=list, max_length=10)


class _AnalysisDocument(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=300)
    overview: str = Field(min_length=1, max_length=2500)
    sections: list[_AnalysisSection] = Field(min_length=1, max_length=10)
    limitations: str = Field(default="", max_length=4000)
    future_directions: list[_AnalysisDirection] = Field(
        default_factory=list,
        max_length=8,
    )


def _paper_labels(
    db: Session,
    chunks: list[PaperChunk],
) -> dict[int, str]:
    element_ids = [
        chunk.element_id
        for chunk in chunks
        if chunk.element_id is not None
    ]
    if not element_ids:
        return {}
    elements = (
        db.query(PaperElement)
        .filter(PaperElement.id.in_(element_ids))
        .all()
    )
    labels: dict[int, str] = {}
    for element in elements:
        label = "证据片段"
        if element.section_path:
            try:
                path = json.loads(element.section_path)
            except (TypeError, json.JSONDecodeError):
                path = None
            if isinstance(path, list):
                values = [
                    str(value).strip()
                    for value in path
                    if str(value).strip()
                ]
                if values:
                    label = values[-1][:160]
        labels[element.id] = label
    return labels


def _chunk_sources(
    db: Session,
    paper: Paper,
    *,
    topic: str,
    focus_query: str,
    evidence_chunk_ids: list[int],
) -> tuple[list[dict[str, Any]], list[PaperChunk]]:
    candidates: list[dict[str, Any]] = []
    if evidence_chunk_ids:
        chunks = (
            db.query(PaperChunk)
            .filter(
                PaperChunk.paper_id == paper.id,
                PaperChunk.id.in_(evidence_chunk_ids),
            )
            .all()
        )
        by_id = {chunk.id: chunk for chunk in chunks}
        ordered_chunks = [
            by_id[chunk_id]
            for chunk_id in evidence_chunk_ids
            if chunk_id in by_id and by_id[chunk_id].text.strip()
        ]
        for chunk in ordered_chunks:
            candidates.append(
                {
                    "paper_id": paper.id,
                    "page_number": chunk.page_number,
                    "chunk_id": chunk.id,
                    "paper_title": paper.title,
                    "text": chunk.text,
                    "relevance_status": "uncertain",
                    "relevance_reason": (
                        "该 Chunk 由上游节点定位；单篇分析仍保留其"
                        "语义相关性不确定状态。"
                    ),
                    "relevance_method": "upstream_chunk_reference",
                }
            )
    else:
        query = " ".join((focus_query or topic).split()) or paper.title
        for search_query in (query, paper.title):
            rows = search_chunks_hybrid(
                db=db,
                query=search_query,
                limit=SINGLE_PAPER_EVIDENCE_LIMIT * 2,
                paper_id=paper.id,
            )
            candidates = [
                {
                    **row,
                    "relevance_status": row.get("relevance_status") or "uncertain",
                    "relevance_reason": row.get("relevance_reason")
                    or "单篇检索候选尚未经过独立语义判断。",
                    "relevance_method": row.get("relevance_method")
                    or "single_paper_hybrid_retrieval",
                }
                for row in rows
                if int(row.get("paper_id", -1)) == paper.id
                and str(row.get("text") or "").strip()
            ]
            if candidates:
                break

    unique: list[dict[str, Any]] = []
    seen: set[int] = set()
    for item in candidates:
        chunk_id = int(item["chunk_id"])
        if chunk_id in seen:
            continue
        seen.add(chunk_id)
        unique.append(item)
        if len(unique) >= SINGLE_PAPER_EVIDENCE_LIMIT:
            break
    if unique:
        chunk_rows = (
            db.query(PaperChunk)
            .filter(
                PaperChunk.paper_id == paper.id,
                PaperChunk.id.in_(
                    [int(item["chunk_id"]) for item in unique]
                ),
            )
            .all()
        )
        chunk_by_id = {chunk.id: chunk for chunk in chunk_rows}
        ordered_chunks = [
            chunk_by_id[int(item["chunk_id"])]
            for item in unique
            if int(item["chunk_id"]) in chunk_by_id
        ]
    else:
        ordered_chunks = (
            db.query(PaperChunk)
            .filter(PaperChunk.paper_id == paper.id)
            .order_by(PaperChunk.chunk_index.asc(), PaperChunk.id.asc())
            .all()
        )
        ordered_chunks = [
            chunk for chunk in ordered_chunks if chunk.text.strip()
        ][:SINGLE_PAPER_EVIDENCE_LIMIT]
        unique = [
            {
                "paper_id": paper.id,
                "page_number": chunk.page_number,
                "chunk_id": chunk.id,
                "paper_title": paper.title,
                "text": chunk.text,
                "relevance_status": "uncertain",
                "relevance_reason": (
                    "检索未命中专用片段，当前仅保留该论文的真实正文"
                    "作为不确定候选。"
                ),
                "relevance_method": "paper_body_fallback",
            }
            for chunk in ordered_chunks
        ]

    sources: list[dict[str, Any]] = []
    for index, item in enumerate(unique[:SINGLE_PAPER_EVIDENCE_LIMIT], 1):
        status = item.get("relevance_status")
        if status not in {
            "direct",
            "partial",
            "uncertain",
            "irrelevant",
            "unassessed",
        }:
            status = "unassessed"
        sources.append(
            {
                "source_type": "local_full_text",
                "paper_id": paper.id,
                "page_number": int(item["page_number"]),
                "chunk_id": int(item["chunk_id"]),
                "title": paper.title,
                "excerpt": str(item.get("text") or "")[:4000],
                "relevance_status": status,
                "relevance_confidence": None,
                "relevance_reason": str(
                    item.get("relevance_reason") or ""
                )[:1000],
                "relevance_method": str(
                    item.get("relevance_method") or ""
                )[:80],
                "evidence_purpose": "claim_evidence",
                "report_eligible": False,
                "source_integrity": "unverified",
                "citation_label": f"C{index}",
            }
        )
    return sources, ordered_chunks[:SINGLE_PAPER_EVIDENCE_LIMIT]


def _deterministic_analysis(
    paper: Paper,
    sources: list[dict[str, Any]],
    labels: dict[int, str],
    include_future_work: bool,
) -> dict[str, Any]:
    sections: list[dict[str, Any]] = []
    for index, source in enumerate(sources, 1):
        chunk_id = int(source["chunk_id"])
        section_label = labels.get(chunk_id)
        # Resolve through the chunk's element below; the caller may replace
        # this generic label when an explicit section path is available.
        heading = section_label or f"证据片段 {index}"
        status = (
            "verified"
            if source.get("relevance_status") == "direct"
            else "partial"
        )
        sections.append(
            {
                "heading": heading,
                "content": (
                    "原文证据（未改写）：\n\n"
                    f"{source['excerpt']}\n\n"
                    f"定位：page={source['page_number']}, "
                    f"chunk_id={chunk_id}"
                ),
                "citation_ids": [f"C{index}"],
                "claim_kind": "paper_evidence",
                "evidence_status": status,
            }
        )
    if not sections:
        sections.append(
            {
                "heading": "缺失证据",
                "content": (
                    "该论文没有可用于分析的本地正文 Chunk。系统未生成"
                    "研究结论，也未使用标题或常识补写论文内容。"
                ),
                "citation_ids": [],
                "claim_kind": "scope_explanation",
                "evidence_status": "missing",
            }
        )
    result = {
        "title": f"{paper.title}：单篇证据分析",
        "overview": (
            "当前采用可追溯证据摘录模式。以下内容只展示经过本地"
            "Chunk 定位的原文；未获得可用模型时，系统不替作者归纳"
            "未在原文直接出现的方法、结论或研究空白。"
        ),
        "sections": sections,
        "limitations": (
            "当前没有使用生成模型进行跨段综合，因此报告主要提供"
            "原文证据与定位。仍需回到论文全文核验完整论点、样本、"
            "实验条件和作者局限说明。"
        ),
        "future_directions": [],
    }
    if include_future_work:
        result["future_directions"] = [
            {
                "kind": "inferred",
                "text": (
                    "优先补读直接回答研究问题的原文段落；若当前片段"
                    "只涉及背景，请扩展该论文的方法与结果章节证据。"
                ),
                "citation_ids": [],
            }
        ]
    return result


def _citation_checked_analysis(
    document: _AnalysisDocument,
    sources: list[dict[str, Any]],
) -> dict[str, Any]:
    status_by_id = {
        f"C{index}": (
            "verified"
            if source.get("relevance_status") == "direct"
            else "partial"
        )
        for index, source in enumerate(sources, 1)
    }
    allowed = set(status_by_id)
    cited: set[str] = set()
    sections: list[dict[str, Any]] = []
    for section in document.sections:
        invalid = [
            citation
            for citation in section.citation_ids
            if citation not in allowed
        ]
        if invalid:
            raise ValueError(
                f"单篇分析引用了不存在的证据编号：{invalid}"
            )
        if section.claim_kind == "scope_explanation":
            status = "missing"
        else:
            if not section.citation_ids:
                raise ValueError("事实性或综合性章节缺少证据引用。")
            cited.update(section.citation_ids)
            status = (
                "verified"
                if all(
                    status_by_id[item] == "verified"
                    for item in section.citation_ids
                )
                else "partial"
            )
        sections.append(
            {
                "heading": section.heading,
                "content": section.content,
                "citation_ids": section.citation_ids,
                "claim_kind": section.claim_kind,
                "evidence_status": status,
            }
        )
    if not cited:
        raise ValueError("单篇分析没有任何可追溯的证据引用。")

    directions = []
    for item in document.future_directions:
        invalid = [
            citation
            for citation in item.citation_ids
            if citation not in allowed
        ]
        if invalid:
            raise ValueError(
                f"后续方向引用了不存在的证据编号：{invalid}"
            )
        if item.kind == "explicit" and not item.citation_ids:
            raise ValueError("论文明确提出的方向必须引用原文证据。")
        directions.append(
            {
                "kind": item.kind,
                "text": item.text,
                "citation_ids": item.citation_ids,
            }
        )
    return {
        "title": document.title,
        "overview": document.overview,
        "sections": sections,
        "limitations": document.limitations,
        "future_directions": directions,
    }


def generate_single_paper_analysis(
    db: Session,
    *,
    paper_id: int,
    topic: str,
    focus_query: str = "",
    research_question: str = "",
    include_future_work: bool = True,
    evidence_chunk_ids: list[int] | None = None,
    client: Any = None,
    model_name: str | None = None,
    consume_llm_call: Callable[[], None] | None = None,
    max_attempts: int = 2,
) -> dict[str, Any]:
    paper = db.query(Paper).filter(Paper.id == paper_id).first()
    if paper is None:
        raise AppError(
            "论文不存在。",
            code="PAPER_NOT_FOUND",
            status_code=404,
            details={"paper_id": paper_id},
        )
    normalized_topic = " ".join((topic or paper.title).split())[:200]
    if len(normalized_topic) < 3:
        normalized_topic = paper.title[:200]

    sources, chunks = _chunk_sources(
        db,
        paper,
        topic=normalized_topic,
        focus_query=focus_query,
        evidence_chunk_ids=evidence_chunk_ids or [],
    )
    element_labels = _paper_labels(db, chunks)
    labels_by_chunk = {
        chunk.id: element_labels.get(chunk.element_id, f"证据片段 {index}")
        for index, chunk in enumerate(chunks, 1)
    }
    diagnostics: list[dict[str, Any]] = []
    if not sources or client is None or consume_llm_call is None:
        analysis = _deterministic_analysis(
            paper,
            sources,
            labels_by_chunk,
            include_future_work,
        )
        diagnostics.append(
            {
                "stage": "single_paper_analysis",
                "failure_kind": "llm_unavailable",
            }
        )
        return {
            "topic": normalized_topic,
            "paper_id": paper.id,
            "selected_paper_ids": [paper.id],
            "analysis": analysis,
            "source": "traceable_single_paper_analysis",
            "sources": sources,
            "result_count": len(sources),
            "analysis_mode": "deterministic",
            "llm_diagnostics": diagnostics,
        }

    evidence_text = "\n\n".join(
        (
            f"[C{index}] page={source['page_number']} "
            f"chunk_id={source['chunk_id']} "
            f"relevance={source.get('relevance_status')}\n"
            f"{source['excerpt']}"
        )
        for index, source in enumerate(sources, 1)
    )
    prompt = f"""
Create a beginner-friendly, evidence-grounded analysis of one paper.

Topic: {normalized_topic}
Research question: {research_question or normalized_topic}
Paper title: {paper.title}

Use only the supplied local full-text Chunks. Explain key concepts before
discussing methods and findings, but never introduce a definition, result or
causal claim absent from the Chunks. Clearly label:
- paper_evidence: directly stated or supported by cited Chunks;
- agent_synthesis: your organization or comparison, citing the Chunks that
  constrain it and adding no unsupported facts;
- scope_explanation: report scope or missing evidence, with no citations.

Every paper_evidence and agent_synthesis section must cite at least one C-id.
Only use C-ids shown below. Do not invent citations, pages or results.
Separate explicit future work from inferred directions when requested.

Return JSON:
{{"title":"...","overview":"...",
"sections":[{{"heading":"...","content":"...",
"citation_ids":["C1"],"claim_kind":"paper_evidence"}}],
"limitations":"...",
"future_directions":[{{"kind":"explicit|inferred",
"text":"...","citation_ids":["C1"]}}]}}

Evidence:
{evidence_text}
"""
    if not include_future_work:
        prompt += "\nReturn future_directions as an empty array.\n"
    schema_text = json.dumps(
        _AnalysisDocument.model_json_schema(),
        ensure_ascii=False,
    )
    messages: list[dict[str, str]] = [
        {
            "role": "system",
            "content": (
                "You analyze one paper strictly from supplied evidence. "
                "Return one JSON object and never invent content."
            ),
        },
        {"role": "user", "content": prompt},
    ]
    max_attempts = min(2, max(1, max_attempts))
    for attempt in range(1, max_attempts + 1):
        content: str | None = None
        try:
            consume_llm_call()
            response = client.chat.completions.create(
                model=model_name or "deepseek-chat",
                messages=messages,
                temperature=0.1,
                response_format={"type": "json_object"},
                timeout=60,
            )
            content = response_content(response)
            document = _AnalysisDocument.model_validate(
                parse_json_object(content)
            )
            analysis = _citation_checked_analysis(document, sources)
            if not include_future_work:
                analysis["future_directions"] = []
            return {
                "topic": normalized_topic,
                "paper_id": paper.id,
                "selected_paper_ids": [paper.id],
                "analysis": analysis,
                "source": "traceable_single_paper_analysis",
                "sources": sources,
                "result_count": len(sources),
                "analysis_mode": "llm",
                "llm_diagnostics": diagnostics,
            }
        except Exception as exc:
            failure_kind = (
                exc.kind
                if isinstance(exc, LLMJSONError)
                else (
                    "schema_validation_error"
                    if isinstance(exc, ValidationError)
                    else (
                        "citation_validation_error"
                        if isinstance(exc, ValueError)
                        else classify_llm_exception(exc)
                    )
                )
            )
            diagnostics.append(
                safe_diagnostics(
                    stage="single_paper_analysis",
                    attempt=attempt,
                    content=content,
                    finish_reason=None,
                    failure_kind=failure_kind,
                    error=exc,
                )
            )
            if not isinstance(exc, (LLMJSONError, ValidationError, ValueError)):
                break
            if attempt < max_attempts:
                messages = repair_messages(
                    invalid_content=content or "",
                    schema_text=schema_text,
                    instruction=(
                        "Use only the supplied C-prefixed citation IDs. "
                        "Remove unsupported claims instead of inventing a "
                        "source or a result."
                    ),
                )

    analysis = _deterministic_analysis(
        paper,
        sources,
        labels_by_chunk,
        include_future_work,
    )
    return {
        "topic": normalized_topic,
        "paper_id": paper.id,
        "selected_paper_ids": [paper.id],
        "analysis": analysis,
        "source": "traceable_single_paper_analysis",
        "sources": sources,
        "result_count": len(sources),
        "analysis_mode": "deterministic",
        "llm_diagnostics": diagnostics,
    }
