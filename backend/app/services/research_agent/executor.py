from __future__ import annotations

import hashlib
import json
import re
import time
from datetime import datetime, timedelta
from typing import Any, Callable

from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.core.exceptions import AppError
from app.models.paper import Paper, PaperChunk
from app.models.research_agent import (
    ResearchAgentArtifact,
    ResearchAgentEvidence,
    ResearchAgentNode,
    ResearchAgentRun,
    ResearchAgentToolCall,
)
from app.schemas.research_agent import (
    AgentBudgetRequest,
    PlannedNode,
    ReportModelOutput,
    ReportSection,
    SourceCandidate,
    ValidatedPlan,
)
from app.services.arxiv_service import normalize_arxiv_id
from app.services.llm_json import (
    LLMJSONError,
    classify_llm_exception,
    finish_reason,
    parse_json_object,
    repair_messages,
    response_content,
    safe_diagnostics,
)
from app.services.llm_service import get_llm_client
from app.services.research_agent.planner import (
    PlanValidationError,
    ResearchPlanner,
)
from app.services.research_agent.tools import (
    TOOL_REGISTRY,
    ToolContext,
    ToolExecutionError,
    ToolRegistry,
)
from app.services.research_agent.bindings import (
    BindingResolutionError,
    resolve_node_input,
)
from app.services.research_agent.semantic_relevance import (
    annotate_unassessed_search_results,
    assess_search_results,
    merge_relevance_status,
    source_relevance_key,
)
from app.services.research_agent.worker import (
    LeaseHeartbeat,
    LeaseLostError,
    RunLease,
    assert_lease,
    reconcile_claimed_run,
)


NODE_INPUT_ARTIFACT = "node_input"
NODE_OUTPUT_ARTIFACT = "node_output"
NODE_ERROR_ARTIFACT = "node_error"
STRATEGY_DECISION_ARTIFACT = "strategy_decision"
EVIDENCE_RELEVANCE_ARTIFACT = "evidence_relevance"
LLM_REPORT_RESERVED_CALLS = 1

_SEMANTIC_ASSESSMENT_PURPOSES = {
    "search_local_papers": "claim_evidence",
    "search_arxiv": "claim_evidence",
    "compare_papers": "claim_evidence",
    "analyze_paper_evidence": "claim_evidence",
    "explore_knowledge_graph": "graph_structure",
    "compare_knowledge_methods": "graph_structure",
    "find_knowledge_path": "graph_structure",
    "explore_research_gaps": "graph_structure",
}

_PAPER_DEPENDENT_TOOLS = {
    "analyze_paper_evidence",
    "get_paper_structure",
    "generate_research_outline",
    "get_verifiable_references",
    "explore_knowledge_graph",
    "compare_knowledge_methods",
    "find_knowledge_path",
    "explore_research_gaps",
}


class ReportGenerationError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        code: str,
        diagnostics: list[dict[str, Any]] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.diagnostics = diagnostics or []


def _utcnow() -> datetime:
    return datetime.utcnow()


def _install_worker_fence(
    db: Session,
    lease: RunLease,
    heartbeat: LeaseHeartbeat,
) -> None:
    original_commit = db.commit

    def fenced_commit() -> None:
        heartbeat.assert_active()
        assert_lease(
            db,
            lease,
            allowed_statuses=(
                "running",
                "cancelling",
                "completed",
                "completed_with_warnings",
                "partial",
                "failed",
                "cancelled",
            ),
        )
        original_commit()

    db.commit = fenced_commit  # type: ignore[method-assign]


def _json_dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _json_load(value: str | None, default: Any) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return default


def _dynamic_llm_call_consumer(db: Session, run: ResearchAgentRun):
    def consume() -> None:
        db.refresh(run)
        if (
            run.llm_calls_used
            >= run.max_llm_calls - LLM_REPORT_RESERVED_CALLS
        ):
            raise ToolExecutionError(
                (
                    "LLM call budget cannot consume the final report "
                    f"reserve. Used: {run.llm_calls_used}, limit: "
                    f"{run.max_llm_calls}."
                ),
                code="AGENT_REPORT_LLM_RESERVE",
                retryable=False,
                category="validation_error",
            )
        run.llm_calls_used += 1
        db.commit()

    return consume


def _store_node_artifact(
    db: Session,
    *,
    run_id: str,
    artifact_type: str,
    payload: dict[str, Any],
    valid_source_count: int = 0,
) -> ResearchAgentArtifact:
    artifact = ResearchAgentArtifact(
        run_id=run_id,
        artifact_type=artifact_type,
        content_json=_json_dump(payload),
        valid_source_count=valid_source_count,
    )
    db.add(artifact)
    return artifact


def _store_strategy_decision(
    db: Session,
    *,
    run_id: str,
    node: ResearchAgentNode,
    strategy: str,
    outcome: str,
    reason: str,
    fallback_tool: str | None = None,
    error_category: str | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    _store_node_artifact(
        db,
        run_id=run_id,
        artifact_type=STRATEGY_DECISION_ARTIFACT,
        payload={
            "node_id": node.id,
            "node_key": node.node_key,
            "strategy": strategy,
            "outcome": outcome,
            "reason": reason,
            "fallback_tool": fallback_tool,
            "error_category": error_category,
            "details": details or {},
        },
    )


def _load_completed_node_outputs(
    db: Session,
    run_id: str,
) -> dict[str, dict[str, Any]]:
    rows = (
        db.query(ResearchAgentArtifact)
        .filter(
            ResearchAgentArtifact.run_id == run_id,
            ResearchAgentArtifact.artifact_type == NODE_OUTPUT_ARTIFACT,
        )
        .order_by(ResearchAgentArtifact.created_at.asc())
        .all()
    )
    outputs: dict[str, dict[str, Any]] = {}
    for row in rows:
        payload = _json_load(row.content_json, {})
        node_key = payload.get("node_key")
        output = payload.get("output")
        if isinstance(node_key, str) and isinstance(output, dict):
            outputs[node_key] = output
    return outputs


def _completed_analysis_context(
    completed_outputs: dict[str, dict[str, Any]],
    *,
    max_nodes: int = 6,
    max_chars: int = 6000,
) -> str | None:
    """Format completed node analyses without promoting them to source evidence."""
    entries: list[str] = []
    used_chars = 0
    for node_key, output in completed_outputs.items():
        if not isinstance(output, dict) or len(entries) >= max_nodes:
            continue
        tool_name: str | None = None
        analysis_payload: Any = None
        if isinstance(output.get("comparison"), dict):
            tool_name = "compare_papers"
            comparison = output["comparison"]
            analysis_payload = {
                "title": comparison.get("title"),
                "sections": comparison.get("sections", []),
                "dimension_comparison": comparison.get(
                    "dimension_comparison",
                    [],
                ),
            }
        elif isinstance(output.get("analysis"), dict):
            tool_name = "analyze_paper_evidence"
            analysis_payload = output["analysis"]
        elif isinstance(output.get("methods"), list):
            tool_name = "compare_knowledge_methods"
            analysis_payload = {
                "shared_methods": output.get("shared_methods", []),
                "unique_methods": output.get("unique_methods", []),
            }
        elif isinstance(output.get("gaps"), list):
            tool_name = "explore_research_gaps"
            analysis_payload = output["gaps"][:10]
        elif isinstance(output.get("outline"), dict):
            tool_name = "generate_research_outline"
            analysis_payload = output["outline"]
        if tool_name is None or analysis_payload is None:
            continue
        rendered = json.dumps(
            analysis_payload,
            ensure_ascii=False,
            separators=(",", ":"),
        )
        remaining = max_chars - used_chars
        if remaining <= 120:
            break
        rendered = rendered[: min(2400, remaining)]
        entry = (
            f"- node={node_key} tool={tool_name}\n"
            f"  result={rendered}"
        )
        entries.append(entry)
        used_chars += len(entry)
    return "\n".join(entries) or None


def _plan_node_for_run(
    run: ResearchAgentRun,
    node: ResearchAgentNode,
) -> Any:
    payload = _json_load(run.plan_json, {})
    try:
        plan = ValidatedPlan.model_validate(payload)
    except ValidationError:
        return None
    return next((item for item in plan.nodes if item.id == node.node_key), None)


def _content_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _summarize_tool_result(result: dict[str, Any]) -> dict[str, Any]:
    summary: dict[str, Any] = {
        "source": result.get("source"),
        "result_count": result.get("result_count", 0),
    }
    for key in (
        "paper_count",
        "total_results",
        "result_paper_ids",
        "query",
    ):
        if key in result:
            summary[key] = result[key]
    if "comparison" in result:
        comparison = result["comparison"]
        summary["comparison_section_count"] = len(
            comparison.get("sections", [])
        )
    if "graph" in result:
        graph = result["graph"]
        summary["graph_stats"] = graph.get("stats", {})
    if "references" in result:
        summary["verified_reference_count"] = result["references"].get(
            "verified_count",
            0,
        )
    if "outline" in result:
        summary["outline_section_count"] = len(
            result["outline"].get("sections", [])
        )
    relevance = result.get("relevance_summary")
    if isinstance(relevance, dict):
        summary["relevance"] = relevance
    return summary


def _llm_context_fields() -> dict[str, Any]:
    try:
        settings = get_settings()
        if not getattr(settings, "llm_api_key", ""):
            return {}
        return {
            "llm_client": get_llm_client(),
            "llm_model_name": getattr(
                settings,
                "llm_model_name",
                "deepseek-chat",
            ),
        }
    except Exception:
        return {}


def _assess_search_result(
    db: Session,
    run: ResearchAgentRun,
    node: ResearchAgentNode,
    arguments: dict[str, Any],
    result: dict[str, Any],
    *,
    evidence_purpose: str = "claim_evidence",
) -> dict[str, Any]:
    settings = get_settings()
    query = str(arguments.get("query") or result.get("query") or "")
    research_question = (
        run.research_question
        or run.topic
        or query
    )
    if getattr(settings, "llm_api_key", ""):
        try:
            client = get_llm_client()
            model_name = getattr(
                settings,
                "llm_model_name",
                "deepseek-chat",
            )
            enriched, audit = assess_search_results(
                result,
                query=query,
                research_question=research_question,
                client=client,
                model_name=model_name,
                consume_llm_call=_dynamic_llm_call_consumer(db, run),
                evidence_purpose=evidence_purpose,
            )
        except Exception as exc:
            enriched, audit = annotate_unassessed_search_results(
                result,
                method="deepseek_batch",
                reason="语义相关性服务不可用，候选保留为不确定状态。",
                attempted=True,
                relevance_status="uncertain",
                evidence_purpose=evidence_purpose,
                diagnostics=[
                    {
                        "stage": "candidate_relevance",
                        "failure_kind": classify_llm_exception(exc),
                        "error_type": type(exc).__name__,
                    }
                ],
            )
    else:
        enriched, audit = annotate_unassessed_search_results(
            result,
            method="not_configured",
            reason=(
                "当前未配置语义相关性模型；Chunk 已通过本地真实性校验，"
                "但尚未判断其研究相关性。"
            ),
            attempted=False,
            evidence_purpose=evidence_purpose,
        )
    audit = {
        "node_id": node.id,
        "node_key": node.node_key,
        **audit,
    }
    _store_node_artifact(
        db,
        run_id=run.id,
        artifact_type=EVIDENCE_RELEVANCE_ARTIFACT,
        payload=audit,
        valid_source_count=len(result.get("sources", [])),
    )
    return enriched


def _search_result_has_zero_effective_evidence(
    result: dict[str, Any] | None,
) -> bool:
    if not isinstance(result, dict):
        return False
    relevance_summary = result.get("relevance_summary")
    if (
        isinstance(relevance_summary, dict)
        and relevance_summary.get("method") == "deepseek_batch"
    ):
        counts = relevance_summary.get("counts")
        if not isinstance(counts, dict):
            counts = relevance_summary
        if "direct" in counts:
            direct = int(counts.get("direct") or 0)
            partial = int(counts.get("partial") or 0)
            return direct + partial == 0
    return int(result.get("result_count") or 0) == 0


def _load_relevance_audits(
    db: Session,
    run_id: str,
) -> list[dict[str, Any]]:
    rows = (
        db.query(ResearchAgentArtifact)
        .filter(
            ResearchAgentArtifact.run_id == run_id,
            ResearchAgentArtifact.artifact_type
            == EVIDENCE_RELEVANCE_ARTIFACT,
        )
        .order_by(ResearchAgentArtifact.created_at.asc())
        .all()
    )
    return [
        payload
        for row in rows
        if isinstance(
            payload := _json_load(row.content_json, {}),
            dict,
        )
    ]


def _load_relevance_index(
    db: Session,
    run_id: str,
) -> dict[str, dict[str, Any]]:
    index: dict[str, dict[str, Any]] = {}
    for audit in _load_relevance_audits(db, run_id):
        for item in audit.get("items", []):
            if not isinstance(item, dict):
                continue
            key = str(item.get("source_key") or "")
            status = item.get("status")
            if not key or status not in {
                "direct",
                "partial",
                "uncertain",
                "irrelevant",
                "unassessed",
            }:
                continue
            existing = index.get(key, {})
            merged_status = merge_relevance_status(
                existing.get("status"),
                status,
            )
            index[key] = {
                **existing,
                "status": merged_status,
                "reason": (
                    item.get("reason")
                    if status == merged_status
                    else existing.get("reason")
                ),
                "method": item.get("method") or existing.get("method"),
            }
    return index


def _direct_paper_ids(
    index: dict[str, dict[str, Any]],
    *,
    requested: list[int] | None = None,
) -> list[int]:
    requested_set = set(requested) if requested is not None else None
    result: list[int] = []
    for key, value in index.items():
        if value.get("status") != "direct" or not key.startswith("local:"):
            continue
        try:
            paper_id = int(key.split(":", 2)[1])
        except (IndexError, ValueError):
            continue
        if requested_set is not None and paper_id not in requested_set:
            continue
        if paper_id not in result:
            result.append(paper_id)
    return result


def _restrict_compare_arguments(
    db: Session,
    run_id: str,
    arguments: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    audits = [
        audit
        for audit in _load_relevance_audits(db, run_id)
        if audit.get("method") == "deepseek_batch"
    ]
    if not audits:
        return arguments, {
            "applied": False,
            "reason": "semantic_assessment_not_configured",
        }
    index = _load_relevance_index(db, run_id)
    known_papers: set[int] = set()
    for key in index:
        if not key.startswith("local:"):
            continue
        try:
            known_papers.add(int(key.split(":", 2)[1]))
        except (IndexError, ValueError):
            continue
    requested = [
        int(item)
        for item in arguments.get("paper_ids", [])
        if isinstance(item, int) and not isinstance(item, bool)
    ]
    if not known_papers.intersection(requested):
        return arguments, {
            "applied": False,
            "reason": "requested_papers_not_in_semantic_assessment",
        }
    direct = _direct_paper_ids(index, requested=requested)
    metadata = {
        "applied": True,
        "reason": "retain_only_directly_relevant_papers",
        "original_paper_ids": requested,
        "filtered_paper_ids": direct,
        "sufficient_for_comparison": len(direct) >= 2,
    }
    if len(direct) >= 2:
        filtered = dict(arguments)
        filtered["paper_ids"] = direct[:5]
        return filtered, metadata
    return arguments, metadata


def _evidence_error(
    *,
    source_type: str,
    paper_id: int | None,
    page_number: int | None,
    chunk_id: int | None,
    arxiv_id: str | None,
    content_hash: str,
    excerpt: str,
    source_url: str | None,
    message: str,
) -> ResearchAgentEvidence:
    return ResearchAgentEvidence(
        run_id="",
        node_id="",
        tool_call_id="",
        source_type=source_type,
        paper_id=paper_id,
        page_number=page_number,
        chunk_id=chunk_id,
        arxiv_id=arxiv_id,
        title=None,
        content_hash=content_hash,
        excerpt=excerpt[:4000],
        source_url=source_url,
        is_valid=False,
        validation_error=message,
    )


def validate_evidence(
    db: Session,
    source: SourceCandidate,
) -> tuple[ResearchAgentEvidence, bool]:
    """Validate identifiers against SQLite or external-abstract invariants."""
    if source.source_type == "local_full_text":
        if not all((source.paper_id, source.page_number, source.chunk_id)):
            return (
                _evidence_error(
                    source_type=source.source_type,
                    paper_id=source.paper_id,
                    page_number=source.page_number,
                    chunk_id=source.chunk_id,
                    arxiv_id=source.arxiv_id,
                    content_hash=source.content_hash or _content_hash(source.excerpt),
                    excerpt=source.excerpt,
                    source_url=source.source_url,
                    message="本地全文证据必须同时具有 paper_id、page_number 和 chunk_id。",
                ),
                False,
            )
        row = (
            db.query(PaperChunk, Paper)
            .join(Paper, Paper.id == PaperChunk.paper_id)
            .filter(
                PaperChunk.id == source.chunk_id,
                PaperChunk.paper_id == source.paper_id,
                PaperChunk.page_number == source.page_number,
            )
            .first()
        )
        if row is None:
            return (
                _evidence_error(
                    source_type=source.source_type,
                    paper_id=source.paper_id,
                    page_number=source.page_number,
                    chunk_id=source.chunk_id,
                    arxiv_id=None,
                    content_hash=source.content_hash or _content_hash(source.excerpt),
                    excerpt=source.excerpt,
                    source_url=None,
                    message="paper_id、page_number 或 chunk_id 与真实 SQLite 记录不一致。",
                ),
                False,
            )
        chunk, paper = row
        actual_hash = _content_hash(chunk.text)
        if source.content_hash and source.content_hash != actual_hash:
            return (
                _evidence_error(
                    source_type=source.source_type,
                    paper_id=source.paper_id,
                    page_number=source.page_number,
                    chunk_id=source.chunk_id,
                    arxiv_id=None,
                    content_hash=source.content_hash,
                    excerpt=source.excerpt,
                    source_url=None,
                    message="证据内容哈希与真实 Chunk 不一致。",
                ),
                False,
            )
        if not chunk.text.strip():
            return (
                _evidence_error(
                    source_type=source.source_type,
                    paper_id=source.paper_id,
                    page_number=source.page_number,
                    chunk_id=source.chunk_id,
                    arxiv_id=None,
                    content_hash=actual_hash,
                    excerpt=source.excerpt,
                    source_url=None,
                    message="真实 Chunk 没有可引用正文。",
                ),
                False,
            )
        return (
            ResearchAgentEvidence(
                run_id="",
                node_id="",
                tool_call_id="",
                source_type=source.source_type,
                paper_id=paper.id,
                page_number=chunk.page_number,
                chunk_id=chunk.id,
                arxiv_id=None,
                title=paper.title,
                content_hash=actual_hash,
                excerpt=chunk.text[:4000],
                source_url=None,
                is_valid=True,
            ),
            True,
        )

    if source.source_type == "external_arxiv_abstract":
        normalized_id = normalize_arxiv_id(source.arxiv_id)
        if (
            not normalized_id
            or source.paper_id is not None
            or source.page_number is not None
            or source.chunk_id is not None
        ):
            return (
                _evidence_error(
                    source_type=source.source_type,
                    paper_id=source.paper_id,
                    page_number=source.page_number,
                    chunk_id=source.chunk_id,
                    arxiv_id=source.arxiv_id,
                    content_hash=source.content_hash or _content_hash(source.excerpt),
                    excerpt=source.excerpt,
                    source_url=source.source_url,
                    message=(
                        "外部 arXiv 摘要必须有合法 arXiv ID，且不得伪造论文 ID、"
                        "页码或 Chunk ID。"
                    ),
                ),
                False,
            )
        return (
            ResearchAgentEvidence(
                run_id="",
                node_id="",
                tool_call_id="",
                source_type=source.source_type,
                paper_id=None,
                page_number=None,
                chunk_id=None,
                arxiv_id=normalized_id,
                title=source.title,
                content_hash=_content_hash(source.excerpt),
                excerpt=source.excerpt[:4000],
                source_url=source.source_url,
                is_valid=True,
            ),
            True,
        )

    return (
        _evidence_error(
            source_type=source.source_type,
            paper_id=source.paper_id,
            page_number=source.page_number,
            chunk_id=source.chunk_id,
            arxiv_id=source.arxiv_id,
            content_hash=source.content_hash or _content_hash(source.excerpt),
            excerpt=source.excerpt,
            source_url=source.source_url,
            message="不支持的证据来源类型。",
        ),
        False,
    )


def _store_evidence(
    db: Session,
    *,
    run_id: str,
    node_id: str,
    tool_call_id: str,
    source: SourceCandidate,
) -> bool:
    candidate, is_valid = validate_evidence(db, source)
    existing = (
        db.query(ResearchAgentEvidence)
        .filter(
            ResearchAgentEvidence.run_id == run_id,
            ResearchAgentEvidence.source_type == candidate.source_type,
            ResearchAgentEvidence.paper_id == candidate.paper_id,
            ResearchAgentEvidence.page_number == candidate.page_number,
            ResearchAgentEvidence.chunk_id == candidate.chunk_id,
            ResearchAgentEvidence.arxiv_id == candidate.arxiv_id,
            ResearchAgentEvidence.content_hash == candidate.content_hash,
        )
        .first()
    )
    if existing is not None:
        return existing.is_valid
    candidate.run_id = run_id
    candidate.node_id = node_id
    candidate.tool_call_id = tool_call_id
    db.add(candidate)
    return is_valid


def _budget_from_run(run: ResearchAgentRun) -> AgentBudgetRequest:
    return AgentBudgetRequest(
        max_nodes=run.max_nodes,
        max_tool_calls=run.max_tool_calls,
        max_llm_calls=run.max_llm_calls,
        max_arxiv_requests=run.max_arxiv_requests,
        max_replans=run.max_replans,
        max_execution_seconds=run.max_execution_seconds,
    )


def _apply_planner_llm_usage(
    run: ResearchAgentRun,
    planner: Any,
    llm_calls_before: int,
) -> None:
    reported_calls = getattr(planner, "last_llm_calls_used", None)
    if reported_calls is None:
        # Test or custom planners that do not own an LLM must not be charged
        # as if they made a model request.
        actual_calls = 0
    else:
        actual_calls = max(0, int(reported_calls))
    run.llm_calls_used = min(
        run.max_llm_calls,
        llm_calls_before + actual_calls,
    )


def _plan_payload(plan: ValidatedPlan) -> dict[str, Any]:
    return plan.model_dump(mode="json")


def persist_plan_nodes(
    db: Session,
    run: ResearchAgentRun,
    plan: ValidatedPlan,
    *,
    new_node_ids: set[str] | None = None,
    reused_node_slots: dict[str, str] | None = None,
) -> None:
    existing_rows = {
        row.node_key: row
        for row in (
            db.query(ResearchAgentNode)
            .filter(ResearchAgentNode.run_id == run.id)
            .all()
        )
    }
    reused_node_slots = reused_node_slots or {}
    for node in plan.nodes:
        if new_node_ids is not None and node.id not in new_node_ids:
            continue
        reused_slot_key = reused_node_slots.get(node.id)
        if (
            reused_slot_key is not None
            and reused_slot_key in existing_rows
        ):
            row = existing_rows[reused_slot_key]
            row.node_key = node.id
            row.node_type = "tool"
            row.dependencies_json = _json_dump(node.depends_on)
            row.tool_name = node.tool_name
            row.input_json = _json_dump(node.arguments)
            row.output_summary_json = None
            row.reason = node.reason
            row.completion_condition = node.completion_condition
            row.status = "pending"
            row.retry_count = 0
            row.retry_limit = node.retry_limit
            row.error_message = None
            row.started_at = None
            row.completed_at = None
            existing_rows[node.id] = row
            continue
        if node.id in existing_rows:
            continue
        row = ResearchAgentNode(
            run_id=run.id,
            node_key=node.id,
            node_type="tool",
            dependencies_json=_json_dump(node.depends_on),
            tool_name=node.tool_name,
            input_json=_json_dump(node.arguments),
            reason=node.reason,
            completion_condition=node.completion_condition,
            retry_limit=node.retry_limit,
            status="pending",
        )
        db.add(row)
        existing_rows[node.id] = row
    run.plan_json = _json_dump(_plan_payload(plan))
    run.plan_version = plan.version


def _select_replan_reuse_slots(
    run: ResearchAgentRun,
    plan: ValidatedPlan,
    budget: AgentBudgetRequest,
) -> list[str]:
    needed = max(0, len(plan.nodes) + 1 - budget.max_nodes)
    if needed == 0:
        return []
    plan_ids = [node.id for node in plan.nodes]
    plan_order = {
        node_id: index
        for index, node_id in enumerate(plan_ids)
    }
    dependencies_by_node = {
        node.id: set(node.depends_on)
        for node in plan.nodes
    }
    candidates = [
        node.node_key
        for node in run.nodes
        if node.status == "skipped"
        and node.node_key in plan_order
    ]
    candidates.sort(
        key=lambda node_id: (
            sum(
                node_id in dependencies
                for dependencies in dependencies_by_node.values()
            ),
            -plan_order[node_id],
        )
    )
    return candidates[:needed]


def _store_replan_decision(
    db: Session,
    run: ResearchAgentRun,
    old_plan: ValidatedPlan,
    *,
    accepted: bool,
    new_plan_version: int | None,
    reason: str,
    planner_source: str,
    added_nodes: list[str],
    reused_node_ids: list[str],
    decision: dict[str, Any] | None,
    error_category: str | None = None,
    zero_evidence_trigger: bool = False,
) -> None:
    decision = decision or {}
    _store_node_artifact(
        db,
        run_id=run.id,
        artifact_type="replan_decision",
        payload={
            "trigger": "search_result",
            "zero_evidence_trigger": zero_evidence_trigger,
            "old_plan_version": old_plan.version,
            "new_plan_version": new_plan_version,
            "reason": reason,
            "planner_source": planner_source,
            "added_nodes": sorted(added_nodes),
            "accepted": accepted,
            "error_category": error_category,
            "external_search_requested": bool(
                decision.get("external_search_requested")
            ),
            "external_search_triggered": bool(
                accepted
                and decision.get("external_search_requested")
            ),
            "external_search_query": decision.get(
                "external_search_query"
            ),
            "reused_node_ids": reused_node_ids,
            "remaining_tool_calls": (
                run.max_tool_calls - run.tool_calls_used
            ),
            "remaining_arxiv_requests": (
                run.max_arxiv_requests - run.arxiv_requests_used
            ),
            "remaining_llm_calls": (
                run.max_llm_calls - run.llm_calls_used
            ),
        },
    )


def _zero_evidence_replan_used(
    db: Session,
    run_id: str,
) -> bool:
    rows = (
        db.query(ResearchAgentArtifact)
        .filter(
            ResearchAgentArtifact.run_id == run_id,
            ResearchAgentArtifact.artifact_type == "replan_decision",
        )
        .all()
    )
    for row in rows:
        payload = _json_load(row.content_json, {})
        if (
            isinstance(payload, dict)
            and payload.get("zero_evidence_trigger") is True
        ):
            return True
    return False


def _is_cancel_requested(
    run_id: str,
    session_factory: Callable[[], Session],
) -> bool:
    db = session_factory()
    try:
        row = (
            db.query(
                ResearchAgentRun.cancel_requested,
                ResearchAgentRun.status,
            )
            .filter(ResearchAgentRun.id == run_id)
            .first()
        )
        return bool(
            row
            and (row[0] or row[1] == "cancelled")
        )
    finally:
        db.close()


def _mark_cancelled(db: Session, run: ResearchAgentRun) -> None:
    for node in run.nodes:
        if node.status in {"pending", "running"}:
            node.status = "cancelled"
            node.completed_at = _utcnow()
    run.cancel_requested = True
    run.status = "cancelled"
    run.completed_at = _utcnow()
    db.commit()


def _fail_run(
    db: Session,
    run: ResearchAgentRun,
    message: str,
    *,
    node: ResearchAgentNode | None = None,
) -> None:
    if node is not None:
        node.status = "failed"
        node.error_message = message[:2000]
        node.completed_at = _utcnow()
    run.status = "failed"
    run.error_message = message[:4000]
    run.completed_at = _utcnow()
    db.commit()


def _select_ready_node(run: ResearchAgentRun) -> ResearchAgentNode | None:
    node_by_key = {node.node_key: node for node in run.nodes}
    for node in run.nodes:
        if node.status not in {"pending", "retry"}:
            continue
        dependencies = _json_load(node.dependencies_json, [])
        if all(
            node_by_key.get(dependency) is not None
            and node_by_key[dependency].status == "completed"
            for dependency in dependencies
        ):
            return node
    return None


def _has_unfinished_nodes(run: ResearchAgentRun) -> bool:
    return any(node.status in {"pending", "retry", "running"} for node in run.nodes)


def _mark_dependency_blocked_nodes(
    db: Session,
    run: ResearchAgentRun,
) -> list[str]:
    node_by_key = {node.node_key: node for node in run.nodes}
    blocked: list[str] = []
    changed = True
    while changed:
        changed = False
        for node in run.nodes:
            if node.status not in {"pending", "retry"}:
                continue
            dependencies = _json_load(node.dependencies_json, [])
            if not any(
                node_by_key.get(dependency) is None
                or node_by_key[dependency].status
                in {"failed", "skipped", "blocked", "cancelled"}
                for dependency in dependencies
            ):
                continue
            node.status = "blocked"
            node.error_message = "依赖节点未成功完成，当前节点不能执行。"
            node.completed_at = _utcnow()
            _store_strategy_decision(
                db,
                run_id=run.id,
                node=node,
                strategy="dependency_block",
                outcome="blocked",
                reason=node.error_message,
            )
            _store_node_artifact(
                db,
                run_id=run.id,
                artifact_type=NODE_ERROR_ARTIFACT,
                payload={
                    "node_id": node.id,
                    "node_key": node.node_key,
                    "tool_name": node.tool_name,
                    "error": {
                        "category": "internal_error",
                        "code": "AGENT_DEPENDENCY_BLOCKED",
                        "message": node.error_message,
                        "retryable": False,
                    },
                },
            )
            blocked.append(node.node_key)
            changed = True
    if blocked:
        db.commit()
    return blocked


def _evidence_source_key(item: Any) -> str:
    if isinstance(item, dict):
        return source_relevance_key(item)
    if item.source_type == "local_full_text":
        return f"local:{item.paper_id}:{item.chunk_id}"
    if item.source_type == "external_arxiv_abstract":
        return f"external:{item.arxiv_id}"
    return (
        f"{item.source_type}:{item.paper_id}:"
        f"{item.chunk_id}:{item.arxiv_id}"
    )


def _evidence_purpose_for_tool(tool_name: str | None) -> str:
    if tool_name in {
        "search_local_papers",
        "search_arxiv",
        "compare_papers",
        "analyze_paper_evidence",
    }:
        return "claim_evidence"
    if tool_name == "get_verifiable_references":
        return "reference_metadata"
    if tool_name in {
        "explore_knowledge_graph",
        "compare_knowledge_methods",
        "find_knowledge_path",
        "explore_research_gaps",
    }:
        return "graph_structure"
    return "navigation_aid"


def _load_source_occurrences(
    db: Session,
    run_id: str,
) -> dict[str, list[dict[str, Any]]]:
    occurrences: dict[str, list[dict[str, Any]]] = {}
    rows = (
        db.query(ResearchAgentArtifact)
        .filter(
            ResearchAgentArtifact.run_id == run_id,
            ResearchAgentArtifact.artifact_type == NODE_OUTPUT_ARTIFACT,
        )
        .order_by(ResearchAgentArtifact.created_at.asc())
        .all()
    )
    for row in rows:
        payload = _json_load(row.content_json, {})
        if not isinstance(payload, dict):
            continue
        output = payload.get("output")
        if not isinstance(output, dict):
            continue
        tool_name = payload.get("tool_name")
        for source in output.get("sources", []):
            if not isinstance(source, dict):
                continue
            key = _evidence_source_key(source)
            purpose = source.get("evidence_purpose")
            if purpose not in {
                "claim_evidence",
                "reference_metadata",
                "graph_structure",
                "navigation_aid",
            }:
                purpose = _evidence_purpose_for_tool(tool_name)
            occurrences.setdefault(key, []).append(
                {
                    "evidence_purpose": purpose,
                    "relevance_status": (
                        source.get("relevance_status")
                        or "unassessed"
                    ),
                    "report_eligible": bool(
                        source.get("report_eligible")
                    ),
                    "tool_name": tool_name,
                    "node_key": payload.get("node_key"),
                }
            )
    return occurrences


def _build_evidence_quality(
    db: Session,
    run_id: str,
    evidence: list[ResearchAgentEvidence],
) -> dict[str, dict[str, Any]]:
    relevance = _load_relevance_index(db, run_id)
    occurrences = _load_source_occurrences(db, run_id)
    details: dict[str, dict[str, Any]] = {}
    purpose_priority = {
        "claim_evidence": 4,
        "graph_structure": 3,
        "reference_metadata": 2,
        "navigation_aid": 1,
    }
    for item in evidence:
        key = _evidence_source_key(item)
        occurrence_rows = occurrences.get(key, [])
        purposes = list(
            dict.fromkeys(
                occurrence["evidence_purpose"]
                for occurrence in occurrence_rows
            )
        )
        claim_occurrences = [
            occurrence
            for occurrence in occurrence_rows
            if occurrence["evidence_purpose"] == "claim_evidence"
        ]
        if claim_occurrences:
            primary_purpose = "claim_evidence"
            relevance_rows = claim_occurrences
        elif purposes:
            primary_purpose = max(
                purposes,
                key=lambda value: purpose_priority[value],
            )
            relevance_rows = occurrence_rows
        else:
            primary_purpose = _evidence_purpose_for_tool(
                item.tool_call.tool_name
                if item.tool_call is not None
                else None
            )
            relevance_rows = []
        judgment = relevance.get(key, {})
        relevance_status = (
            judgment.get("status")
            if not relevance_rows
            else None
        )
        for occurrence in relevance_rows:
            occurrence_status = occurrence.get(
                "relevance_status",
                "unassessed",
            )
            relevance_status = merge_relevance_status(
                relevance_status,
                occurrence_status,
            )
        relevance_status = relevance_status or "unassessed"
        source_integrity = "valid" if item.is_valid else "invalid"
        report_eligible = (
            source_integrity == "valid"
            and primary_purpose == "claim_evidence"
            and relevance_status in {"direct", "partial"}
            and any(
                occurrence.get("relevance_status")
                in {"direct", "partial"}
                for occurrence in claim_occurrences
            )
        )
        if source_integrity == "invalid":
            evidence_status = "invalid"
        elif primary_purpose == "reference_metadata":
            evidence_status = "reference_metadata"
        elif primary_purpose == "graph_structure":
            evidence_status = "graph_structure"
        elif primary_purpose == "navigation_aid":
            evidence_status = "navigation_aid"
        elif relevance_status == "direct":
            evidence_status = (
                "partial"
                if item.source_type == "external_arxiv_abstract"
                else "verified"
            )
        elif relevance_status == "partial":
            evidence_status = "partial"
        elif relevance_status == "irrelevant":
            evidence_status = "excluded"
        elif relevance_status == "uncertain":
            evidence_status = "uncertain"
        else:
            evidence_status = "unassessed"
        details[key] = {
            "evidence_status": evidence_status,
            "source_integrity": source_integrity,
            "relevance_status": relevance_status,
            "relevance_reason": judgment.get("reason"),
            "relevance_method": judgment.get("method"),
            "evidence_purpose": primary_purpose,
            "evidence_purposes": purposes or [primary_purpose],
            "report_eligible": report_eligible,
        }
    return details


def _report_sources(
    db: Session,
    run_id: str,
    *,
    quality: dict[str, dict[str, Any]] | None = None,
) -> list[ResearchAgentEvidence]:
    evidence = (
        db.query(ResearchAgentEvidence)
        .filter(
            ResearchAgentEvidence.run_id == run_id,
            ResearchAgentEvidence.is_valid.is_(True),
        )
        .order_by(ResearchAgentEvidence.created_at.asc())
        .all()
    )
    quality = quality or _build_evidence_quality(db, run_id, evidence)
    return [
        item
        for item in evidence
        if quality[_evidence_source_key(item)]["report_eligible"]
    ]


def _source_label(evidence: ResearchAgentEvidence) -> str:
    if evidence.source_type == "local_full_text":
        return (
            f"{evidence.title or '本地论文'}"
            f"（paper_id={evidence.paper_id}, page={evidence.page_number}, "
            f"chunk_id={evidence.chunk_id}）"
        )
    return (
        f"{evidence.title or 'arXiv 论文'}"
        f"（arXiv:{evidence.arxiv_id}，仅摘要，无全文页码）"
    )


def _fallback_report(
    run: ResearchAgentRun,
    evidence: list[ResearchAgentEvidence],
    quality: dict[str, dict[str, Any]] | None = None,
) -> ReportModelOutput:
    quality = quality or {}
    local_count = sum(
        item.source_type == "local_full_text" for item in evidence
    )
    external_count = sum(
        item.source_type == "external_arxiv_abstract" for item in evidence
    )
    verified_count = sum(
        quality.get(_evidence_source_key(item), {}).get(
            "evidence_status",
            "partial",
        )
        == "verified"
        for item in evidence
    )
    partial_count = len(evidence) - verified_count
    grouped: dict[str, list[tuple[int, ResearchAgentEvidence]]] = {}
    for index, item in enumerate(evidence, start=1):
        key = (
            f"paper:{item.paper_id}"
            if item.source_type == "local_full_text"
            else f"external:{item.arxiv_id}"
        )
        grouped.setdefault(key, []).append((index, item))

    sections: list[ReportSection] = []
    for group in list(grouped.values())[:12]:
        title = group[0][1].title or "未命名来源"
        contents = []
        citation_ids = []
        statuses = []
        for index, item in group:
            citation_id = f"S{index}"
            citation_ids.append(citation_id)
            status = quality.get(
                _evidence_source_key(item),
                {},
            ).get("evidence_status", "partial")
            statuses.append(status)
            contents.append(
                f"[{citation_id}] {item.excerpt}\n"
                f"定位：{_source_label(item)}"
            )
        evidence_status = (
            "verified"
            if statuses and all(status == "verified" for status in statuses)
            else "partial"
        )
        sections.append(
            ReportSection(
                heading=f"论文证据：{title}"[:300],
                content="\n\n".join(contents)[:12000],
                citation_ids=citation_ids,
                claim_kind="paper_evidence",
                evidence_status=evidence_status,
            )
        )

    if not sections:
        failed_nodes = [
            f"{node.node_key}（{node.error_message or node.status}）"
            for node in run.nodes
            if node.status in {"failed", "skipped", "blocked"}
        ]
        sections = [
            ReportSection(
                heading="证据状态：缺少可用研究结论",
                content=(
                    "当前没有同时满足来源真实性、claim_evidence 用途和"
                    "直接/部分相关性准入的证据，因此系统不能给出主题性"
                    "研究结论。本报告不会用模型常识或标题相似度补写"
                    "论文观点。"
                ),
                citation_ids=[],
                claim_kind="scope_explanation",
                evidence_status="missing",
            ),
            ReportSection(
                heading="已执行的研究路径",
                content=(
                    "未能完成的分析或检索节点："
                    + (
                        "；".join(failed_nodes)
                        if failed_nodes
                        else "无可用结果"
                    )
                    + "。后续应补充直接相关的本地全文后再生成研究结论。"
                ),
                citation_ids=[],
                claim_kind="scope_explanation",
                evidence_status="missing",
            ),
        ]

    return ReportModelOutput(
        title=f"研究报告：{run.topic or run.goal[:120]}",
        executive_summary=(
            f"本报告基于运行时校验后保留的 {len(evidence)} 条来源生成："
            f"已验证 {verified_count} 条、部分证据 {partial_count} 条；"
            f"其中本地全文 {local_count} 条、arXiv 摘要 {external_count} 条。"
            "本降级模式按论文整理原始证据，不用生成模型补写未出现的"
            "方法、结论或因果关系；arXiv 摘要不提供全文页码或 Chunk 证据。"
        ),
        sections=sections,
        limitations=(
            "报告没有使用未检索到的知识补写论文事实。"
            "部分证据表示来源真实可定位，但语义相关性尚未确认或仅获得"
            "有限上下文；它们不能冒充已验证的核心结论。"
        ),
    )


def _report_markdown(
    report: ReportModelOutput,
    evidence: list[ResearchAgentEvidence],
    quality: dict[str, dict[str, Any]] | None = None,
    evidence_audit: dict[str, Any] | None = None,
) -> str:
    quality = quality or {}
    claim_labels = {
        "paper_evidence": "论文证据",
        "agent_synthesis": "Agent 归纳",
        "scope_explanation": "范围说明",
    }
    status_labels = {
        "verified": "已验证",
        "partial": "部分证据",
        "missing": "缺失证据",
    }
    parts = [
        f"# {report.title}",
        "",
        report.executive_summary,
        "",
    ]
    for section in report.sections:
        citations = ", ".join(section.citation_ids)
        citation_line = citations or "无（范围说明）"
        parts.extend(
            [
                f"## {section.heading}",
                "",
                section.content,
                "",
                (
                    f"内容类型：{claim_labels[section.claim_kind]} ｜ "
                    f"证据等级：{status_labels[section.evidence_status]} ｜ "
                    f"引用：{citation_line}"
                ),
                "",
            ]
        )
    parts.extend(["## 证据来源", ""])
    for index, item in enumerate(evidence, start=1):
        status = quality.get(
            _evidence_source_key(item),
            {},
        ).get("evidence_status", "partial")
        relevance_status = quality.get(
            _evidence_source_key(item),
            {},
        ).get("relevance_status", "uncertain")
        parts.append(
            f"- [S{index}] [证据等级：{status_labels.get(status, status)}；"
            f"相关性：{relevance_status}] {_source_label(item)}"
        )
    quality_counts = {
        status: sum(
            value.get("evidence_status") == status
            for value in quality.values()
        )
        for status in ("verified", "partial", "missing")
    }
    parts.extend(
        [
            "",
            "## 证据质量说明",
            "",
            (
                f"已验证 {quality_counts['verified']} 条，部分证据 "
                f"{quality_counts['partial']} 条。已验证表示来源可定位且"
                "语义判断为直接相关；部分证据表示来源已经通过本地真实性"
                "校验，但语义相关性尚未确认或仅获得有限上下文。"
            ),
        ]
    )
    if evidence_audit:
        parts.extend(
            [
                "",
                "## 证据准入审计",
                "",
                (
                    f"- 直接支持结论："
                    f"{len(evidence_audit.get('direct_source_ids', []))} 条；"
                    f"部分支持："
                    f"{len(evidence_audit.get('partial_source_ids', []))} 条。"
                ),
                (
                    f"- 尚未判断："
                    f"{len(evidence_audit.get('unassessed_sources', []))} 条；"
                    f"相关但判断不确定："
                    f"{len(evidence_audit.get('uncertain_sources', []))} 条。"
                ),
                (
                    f"- 已排除的无关来源："
                    f"{len(evidence_audit.get('excluded_irrelevant_sources', []))} 条；"
                    f"无效来源："
                    f"{len(evidence_audit.get('invalid_sources', []))} 条。"
                ),
                (
                    f"- 参考文献元数据辅助来源："
                    f"{len(evidence_audit.get('reference_metadata_sources', []))} 条；"
                    f"图谱结构辅助来源："
                    f"{len(evidence_audit.get('graph_auxiliary_sources', []))} 条。"
                ),
            ]
        )
    if report.limitations:
        parts.extend(["", "## 局限", "", report.limitations])
    return "\n".join(parts).strip() + "\n"


# Retained for v0.4 module-surface compatibility. Runtime execution always
# uses `_llm_report_bounded` so JSON repair, deadlines and budgets are enforced.
def _legacy_llm_report(
    run: ResearchAgentRun,
    evidence: list[ResearchAgentEvidence],
) -> ReportModelOutput:
    source_text = "\n\n".join(
        (
            f"[S{index}] {_source_label(item)}\n"
            f"来源类型：{item.source_type}\n"
            f"原文/摘要：{item.excerpt}"
        )
        for index, item in enumerate(evidence, start=1)
    )
    settings = get_settings()
    client = get_llm_client()
    response = client.chat.completions.create(
        model=settings.llm_model_name,
        messages=[
            {
                "role": "system",
                "content": (
                    "你是证据约束的科研报告生成器。只能使用给定来源，"
                    "不得把 arXiv 摘要伪装成全文页码证据。只返回合法 JSON。"
                ),
            },
            {
                "role": "user",
                "content": (
                    f"研究目标：{run.goal}\n\n"
                    f"研究主题：{run.topic}\n"
                    f"核心问题：{run.research_question}\n\n"
                    f"可用来源：\n{source_text}\n\n"
                    "输出结构："
                    '{"title":"...","executive_summary":"...",'
                    '"sections":[{"heading":"...","content":"...",'
                    '"citation_ids":["S1"]}],"limitations":"..."}。'
                    "每个事实性章节至少引用一个可用来源 ID。"
                ),
            },
        ],
        temperature=0.1,
        response_format={"type": "json_object"},
        timeout=75,
    )
    content = response.choices[0].message.content
    if not content:
        raise AppError(
            "报告模型未返回内容。",
            code="AGENT_REPORT_EMPTY",
            status_code=502,
        )
    raw = re.sub(
        r"^```(?:json)?\s*|\s*```$",
        "",
        content.strip(),
        flags=re.IGNORECASE,
    )
    report = ReportModelOutput.model_validate_json(raw)
    allowed = {f"S{index}" for index in range(1, len(evidence) + 1)}
    cited: set[str] = set()
    for section in report.sections:
        if not section.citation_ids:
            raise ValueError("Report section has no citations.")
        if any(citation not in allowed for citation in section.citation_ids):
            raise ValueError("Report cited an unknown source.")
        cited.update(section.citation_ids)
    if not cited:
        raise ValueError("Report did not cite an evidence source.")
    return report


def _llm_report_bounded(
    run: ResearchAgentRun,
    evidence: list[ResearchAgentEvidence],
    *,
    max_attempts: int,
    consume_llm_call: Callable[[], None],
    deadline: datetime | None = None,
    evidence_quality: dict[str, dict[str, Any]] | None = None,
    completed_analysis: str | None = None,
) -> tuple[ReportModelOutput, list[dict[str, Any]]]:
    evidence_quality = evidence_quality or {}
    source_text = "\n\n".join(
        (
            f"[S{index}] {_source_label(item)}\n"
            f"source_type: {item.source_type}\n"
            f"evidence_status: "
            f"{evidence_quality.get(_evidence_source_key(item), {}).get('evidence_status', 'partial')}\n"
            f"relevance_status: "
            f"{evidence_quality.get(_evidence_source_key(item), {}).get('relevance_status', 'uncertain')}\n"
            f"excerpt: {item.excerpt}"
        )
        for index, item in enumerate(evidence, start=1)
    )
    completed_analysis_section = (
        (
            "\n\nCompleted node analysis summaries. These are agent "
            "synthesis or organization of the supplied sources, not new "
            "evidence and not citation source IDs:\n"
            f"{completed_analysis}"
        )
        if completed_analysis
        else ""
    )
    settings = get_settings()
    client = get_llm_client()
    messages: list[dict[str, str]] = [
        {
            "role": "system",
            "content": (
                "You produce evidence-grounded research reports. Use only "
                "the supplied sources. Never present an arXiv abstract as "
                "full-text page evidence. Return one valid JSON object only."
            ),
        },
        {
            "role": "user",
            "content": (
                f"Research goal: {run.goal}\n\n"
                f"Topic: {run.topic}\n"
                f"Research question: {run.research_question}\n\n"
                f"Available sources:\n{source_text}"
                f"{completed_analysis_section}\n\n"
                "Write for a beginner who may know nothing about the topic. "
                "First explain core concepts using only the supplied sources, "
                "then organize evidence by theme. Use completed node "
                "analyses only to organize and synthesize the supplied "
                "sources; never treat them as evidence or cite node names "
                "as source IDs. "
                "Explain common ground and differences across papers. Clearly "
                "separate claims explicitly supported by papers "
                "(claim_kind=paper_evidence), your own constrained organization "
                "or inference (claim_kind=agent_synthesis), and report scope "
                "(claim_kind=scope_explanation). State evidence limits and "
                "evidence-grounded further directions. Do not turn missing "
                "evidence into a finding.\n\n"
                "Required structure:\n"
                '{"title":"...","executive_summary":"...",'
                '"sections":[{"heading":"...","content":"...",'
                '"citation_ids":["S1"],"claim_kind":"paper_evidence",'
                '"evidence_status":"verified"}],"limitations":"..."}\n'
                "Every paper_evidence or agent_synthesis section must cite "
                "at least one supplied source ID. Only scope_explanation may "
                "use an empty citation_ids list. Use partial honestly when "
                "the cited source is partial or uncertain."
            ),
        },
    ]
    schema_text = json.dumps(
        ReportModelOutput.model_json_schema(),
        ensure_ascii=False,
    )
    allowed = {f"S{index}" for index in range(1, len(evidence) + 1)}
    diagnostics: list[dict[str, Any]] = []

    for attempt in range(1, max_attempts + 1):
        timeout = 75
        if deadline is not None:
            remaining_seconds = (
                deadline - datetime.utcnow()
            ).total_seconds()
            if remaining_seconds <= 2:
                diagnostics.append(
                    {
                        "stage": "final_report",
                        "attempt": attempt,
                        "failure_kind": "run_time_budget_exhausted",
                        "remaining_seconds": max(0, int(remaining_seconds)),
                    }
                )
                raise ReportGenerationError(
                    "Run time budget is insufficient for final report generation.",
                    code="AGENT_REPORT_TIME_BUDGET_EXHAUSTED",
                    diagnostics=diagnostics,
                )
            timeout = min(timeout, max(1, int(remaining_seconds - 1)))
        consume_llm_call()
        try:
            response = client.chat.completions.create(
                model=settings.llm_model_name,
                messages=messages,
                temperature=0.1,
                response_format={"type": "json_object"},
                timeout=timeout,
            )
        except Exception as exc:
            diagnostics.append(
                safe_diagnostics(
                    stage="final_report",
                    attempt=attempt,
                    content=None,
                    finish_reason=None,
                    failure_kind=classify_llm_exception(exc),
                    error=exc,
                )
            )
            raise ReportGenerationError(
                "Final report LLM request failed.",
                code="AGENT_REPORT_LLM_ERROR",
                diagnostics=diagnostics,
            ) from exc

        content: str | None = None
        try:
            content = response_content(response)
            report = ReportModelOutput.model_validate(
                parse_json_object(content)
            )
            cited: set[str] = set()
            for section in report.sections:
                if not section.citation_ids:
                    if section.claim_kind != "scope_explanation":
                        raise ValueError(
                            "Factual or synthesis report section has no citations."
                        )
                if any(
                    citation not in allowed
                    for citation in section.citation_ids
                ):
                    raise ValueError(
                        "Report cited an unknown evidence source."
                    )
                cited.update(section.citation_ids)
            if not cited:
                raise ValueError(
                    "Report did not cite an evidence source."
                )
            if evidence_quality:
                status_by_id = {
                    f"S{index}": evidence_quality.get(
                        _evidence_source_key(item),
                        {},
                    ).get("evidence_status", "partial")
                    for index, item in enumerate(evidence, start=1)
                }
                normalized_sections: list[ReportSection] = []
                for section in report.sections:
                    if not section.citation_ids:
                        normalized_status = "missing"
                    elif all(
                        status_by_id.get(citation) == "verified"
                        for citation in section.citation_ids
                    ):
                        normalized_status = "verified"
                    else:
                        normalized_status = "partial"
                    normalized_sections.append(
                        section.model_copy(
                            update={
                                "evidence_status": normalized_status,
                            }
                        )
                    )
                report = report.model_copy(
                    update={"sections": normalized_sections}
                )
            return report, diagnostics
        except (LLMJSONError, ValidationError) as exc:
            failure_kind = (
                exc.kind
                if isinstance(exc, LLMJSONError)
                else "schema_validation_error"
            )
            diagnostics.append(
                safe_diagnostics(
                    stage="final_report",
                    attempt=attempt,
                    content=content,
                    finish_reason=finish_reason(response),
                    failure_kind=failure_kind,
                    error=exc,
                )
            )
            if attempt < max_attempts:
                messages = repair_messages(
                    invalid_content=content or "",
                    schema_text=schema_text,
                    instruction=(
                        "Preserve every substantive claim and use only the "
                        "S-prefixed citation IDs that already appeared in "
                        "the malformed response."
                    ),
                )
                continue
            raise ReportGenerationError(
                "Final report structured output remained invalid.",
                code=(
                    "AGENT_REPORT_SCHEMA_ERROR"
                    if failure_kind == "schema_validation_error"
                    else (
                        "AGENT_REPORT_JSON_ERROR"
                        if failure_kind
                        in {"json_parse_error", "json_shape_error"}
                        else "AGENT_REPORT_RESPONSE_ERROR"
                    )
                ),
                diagnostics=diagnostics,
            ) from exc
        except ValueError as exc:
            diagnostics.append(
                safe_diagnostics(
                    stage="final_report",
                    attempt=attempt,
                    content=content,
                    finish_reason=finish_reason(response),
                    failure_kind="citation_validation_error",
                    error=exc,
                )
            )
            if attempt < max_attempts:
                messages = [
                    {
                        "role": "system",
                        "content": (
                            "Repair the supplied report JSON. Remove unsupported "
                            "claims or change them to a scope_explanation only "
                            "when they do not assert a research finding. Never "
                            "invent a citation, paper, page or result."
                        ),
                    },
                    {
                        "role": "user",
                        "content": (
                            "Allowed citation IDs: "
                            f"{', '.join(sorted(allowed))}\n"
                            "Every paper_evidence or agent_synthesis section "
                            "must cite at least one allowed S-id. Return JSON "
                            "matching this schema:\n"
                            f"{schema_text}\n\n"
                            "Invalid response:\n"
                            f"{(content or '')[:30000]}"
                        ),
                    },
                ]
                continue
            raise ReportGenerationError(
                "Final report citation validation failed.",
                code="AGENT_REPORT_CITATION_ERROR",
                diagnostics=diagnostics,
            ) from exc

    raise ReportGenerationError(
        "Final report LLM produced no usable result.",
        code="AGENT_REPORT_EMPTY",
        diagnostics=diagnostics,
    )


def _classified_source_payload(
    item: ResearchAgentEvidence,
    detail: dict[str, Any],
) -> dict[str, Any]:
    return {
        "source_key": _evidence_source_key(item),
        "source_type": item.source_type,
        "paper_id": item.paper_id,
        "page_number": item.page_number,
        "chunk_id": item.chunk_id,
        "arxiv_id": item.arxiv_id,
        "title": item.title,
        "source_integrity": detail["source_integrity"],
        "relevance_status": detail["relevance_status"],
        "relevance_reason": detail.get("relevance_reason"),
        "relevance_method": detail.get("relevance_method"),
        "evidence_purpose": detail["evidence_purpose"],
        "evidence_purposes": detail["evidence_purposes"],
        "report_eligible": detail["report_eligible"],
    }


def _finalize_run(
    db: Session,
    run: ResearchAgentRun,
    *,
    force_partial: bool = False,
) -> None:
    db.refresh(run)
    if run.cancel_requested or run.status == "cancelled":
        _mark_cancelled(db, run)
        return
    all_evidence = (
        db.query(ResearchAgentEvidence)
        .filter(
            ResearchAgentEvidence.run_id == run.id,
        )
        .order_by(ResearchAgentEvidence.created_at.asc())
        .all()
    )
    quality = _build_evidence_quality(
        db,
        run.id,
        all_evidence,
    )
    all_quality = quality
    evidence = [
        item
        for item in all_evidence
        if quality[_evidence_source_key(item)]["report_eligible"]
    ]
    single_paper_scope: set[int] = set()
    for row in (
        db.query(ResearchAgentArtifact)
        .filter(
            ResearchAgentArtifact.run_id == run.id,
            ResearchAgentArtifact.artifact_type
            == STRATEGY_DECISION_ARTIFACT,
        )
        .all()
    ):
        payload = _json_load(row.content_json, {})
        if (
            isinstance(payload, dict)
            and payload.get("strategy") == "fallback_tool"
            and payload.get("outcome") == "succeeded"
            and payload.get("fallback_tool") == "analyze_paper_evidence"
        ):
            fallback_arguments = (
                payload.get("details", {}).get("fallback_arguments", {})
            )
            paper_id = (
                fallback_arguments.get("paper_id")
                if isinstance(fallback_arguments, dict)
                else None
            )
            if isinstance(paper_id, int) and not isinstance(paper_id, bool):
                single_paper_scope.add(paper_id)
    if single_paper_scope:
        evidence = [
            item
            for item in evidence
            if item.source_type == "local_full_text"
            and item.paper_id in single_paper_scope
        ]
    quality = {
        _evidence_source_key(item): quality[_evidence_source_key(item)]
        for item in evidence
    }
    report: ReportModelOutput | None = None
    report_generation_mode = "fallback"
    report_diagnostics: list[dict[str, Any]] = []
    report_attempts = 0
    settings = get_settings()
    if evidence and getattr(settings, "llm_api_key", ""):
        remaining = max(0, run.max_llm_calls - run.llm_calls_used)
        if remaining:

            def consume_report_call() -> None:
                nonlocal report_attempts
                db.refresh(run)
                if run.llm_calls_used >= run.max_llm_calls:
                    raise ReportGenerationError(
                        "Final report LLM budget was exhausted.",
                        code="AGENT_REPORT_LLM_BUDGET_EXHAUSTED",
                        diagnostics=report_diagnostics,
                    )
                run.llm_calls_used += 1
                report_attempts += 1
                db.commit()

            report_deadline = (
                run.started_at
                + timedelta(seconds=run.max_execution_seconds)
                if run.started_at
                else None
            )
            completed_analysis = _completed_analysis_context(
                _load_completed_node_outputs(db, run.id)
            )
            try:
                report, report_diagnostics = _llm_report_bounded(
                    run,
                    evidence,
                    max_attempts=min(2, remaining),
                    consume_llm_call=consume_report_call,
                    deadline=report_deadline,
                    evidence_quality=quality,
                    completed_analysis=completed_analysis,
                )
                report_generation_mode = "llm"
            except ReportGenerationError as exc:
                report_diagnostics = exc.diagnostics or [
                    {
                        "stage": "final_report",
                        "failure_kind": "generation_error",
                        "code": exc.code,
                    }
                ]
            except Exception as exc:
                report_diagnostics = [
                    safe_diagnostics(
                        stage="final_report",
                        attempt=max(1, report_attempts),
                        content=None,
                        finish_reason=None,
                        failure_kind=classify_llm_exception(exc),
                        error=exc,
                    )
                ]
        else:
            report_diagnostics = [
                {
                    "stage": "final_report",
                    "failure_kind": "budget_exhausted",
                    "code": "AGENT_REPORT_LLM_BUDGET_EXHAUSTED",
                    "remaining_calls": 0,
                }
            ]
    if report is None:
        report = _fallback_report(run, evidence, quality)
    if report_diagnostics:
        db.add(
            ResearchAgentArtifact(
                run_id=run.id,
                artifact_type="llm_diagnostics",
                content_json=_json_dump(
                    {
                        "stage": "final_report",
                        "generation_mode": report_generation_mode,
                        "attempts": report_attempts,
                        "diagnostics": report_diagnostics,
                    }
                ),
                valid_source_count=0,
            )
        )

    source_payload = [
        {
            "source_id": f"S{index}",
            "source_type": item.source_type,
            "paper_id": item.paper_id,
            "page_number": item.page_number,
            "chunk_id": item.chunk_id,
            "arxiv_id": item.arxiv_id,
            "title": item.title,
            "content_hash": item.content_hash,
            "source_url": item.source_url,
            **quality[_evidence_source_key(item)],
        }
        for index, item in enumerate(evidence, start=1)
    ]
    classified_sources = [
        _classified_source_payload(
            item,
            all_quality[_evidence_source_key(item)],
        )
        for item in all_evidence
    ]
    unassessed_sources = [
        payload
        for payload in classified_sources
        if payload["evidence_purpose"] == "claim_evidence"
        and payload["relevance_status"] == "unassessed"
        and payload["source_integrity"] == "valid"
    ]
    uncertain_sources = [
        payload
        for payload in classified_sources
        if payload["evidence_purpose"] == "claim_evidence"
        and payload["relevance_status"] == "uncertain"
        and payload["source_integrity"] == "valid"
    ]
    excluded_irrelevant_sources = [
        payload
        for payload in classified_sources
        if payload["evidence_purpose"] == "claim_evidence"
        and payload["relevance_status"] == "irrelevant"
        and payload["source_integrity"] == "valid"
    ]
    reference_metadata_sources = [
        payload
        for payload in classified_sources
        if "reference_metadata" in payload["evidence_purposes"]
    ]
    graph_auxiliary_sources = [
        payload
        for payload in classified_sources
        if "graph_structure" in payload["evidence_purposes"]
    ]
    invalid_sources = [
        payload
        for payload in classified_sources
        if payload["source_integrity"] == "invalid"
    ]
    missing_evidence: list[dict[str, Any]] = []
    for node in run.nodes:
        if node.status in {"failed", "skipped", "blocked"}:
            missing_evidence.append(
                {
                    "description": (
                        f"节点 {node.node_key} 未提供结果："
                        f"{node.error_message or node.status}"
                    ),
                    "node_key": node.node_key,
                    "status": node.status,
                }
            )
    if not any(
        value["evidence_status"] == "verified"
        for value in quality.values()
    ):
        missing_evidence.append(
            {
                "description": (
                    "缺少同时通过本地来源校验与语义判断的直接相关全文证据。"
                ),
                "node_key": None,
                "status": "missing",
            }
        )
    if not evidence:
        missing_evidence.append(
            {
                "description": (
                    "没有任何来源同时满足真实性、claim_evidence 用途和"
                    "直接/部分相关性要求，报告不能给出主题性研究结论。"
                ),
                "node_key": None,
                "status": "missing",
            }
        )
    if unassessed_sources:
        missing_evidence.append(
            {
                "description": (
                    f"{len(unassessed_sources)} 条来源尚未完成研究相关性判断，"
                    "未作为研究结论证据。"
                ),
                "node_key": None,
                "status": "unassessed",
            }
        )
    if uncertain_sources:
        missing_evidence.append(
            {
                "description": (
                    f"{len(uncertain_sources)} 条来源的相关性判断仍不确定，"
                    "未作为研究结论证据。"
                ),
                "node_key": None,
                "status": "uncertain",
            }
        )
    if excluded_irrelevant_sources:
        missing_evidence.append(
            {
                "description": (
                    f"{len(excluded_irrelevant_sources)} 条真实来源被判定为"
                    "与研究问题无关，已排除出结论证据。"
                ),
                "node_key": None,
                "status": "excluded",
            }
        )
    evidence_quality = {
        "direct_source_ids": [
            payload["source_id"]
            for payload in source_payload
            if payload["evidence_status"] == "verified"
        ],
        "verified_source_ids": [
            payload["source_id"]
            for payload in source_payload
            if payload["evidence_status"] == "verified"
        ],
        "partial_source_ids": [
            payload["source_id"]
            for payload in source_payload
            if payload["evidence_status"] == "partial"
        ],
        "unassessed_sources": unassessed_sources,
        "uncertain_sources": uncertain_sources,
        "excluded_irrelevant_sources": excluded_irrelevant_sources,
        "reference_metadata_sources": reference_metadata_sources,
        "graph_auxiliary_sources": graph_auxiliary_sources,
        "invalid_sources": invalid_sources,
        "missing": missing_evidence,
    }
    markdown = _report_markdown(
        report,
        evidence,
        quality,
        evidence_quality,
    )
    structured = {
        "report": report.model_dump(mode="json"),
        "markdown": markdown,
        "sources": source_payload,
        "evidence_quality": evidence_quality,
        "plan_version": run.plan_version,
        "replan_count": run.replan_count,
        "generation_mode": report_generation_mode,
    }
    db.add(
        ResearchAgentArtifact(
            run_id=run.id,
            artifact_type="final_report",
            content_json=_json_dump(structured),
            valid_source_count=len(evidence),
        )
    )
    warning_nodes = [
        node for node in run.nodes
        if node.status in {"failed", "skipped"}
    ]
    blocked_nodes = [
        node for node in run.nodes
        if node.status == "blocked"
    ]
    has_nonempty_output = False
    for row in (
        db.query(ResearchAgentArtifact)
        .filter(
            ResearchAgentArtifact.run_id == run.id,
            ResearchAgentArtifact.artifact_type == NODE_OUTPUT_ARTIFACT,
        )
        .all()
    ):
        payload = _json_load(row.content_json, {})
        output = (
            payload.get("output")
            if isinstance(payload, dict)
            else None
        )
        if (
            isinstance(output, dict)
            and isinstance(output.get("result_count"), int)
            and output["result_count"] > 0
        ):
            has_nonempty_output = True
            break
    if force_partial and evidence:
        run.status = "partial"
    elif not evidence:
        run.status = "partial" if has_nonempty_output else "failed"
    elif blocked_nodes:
        run.status = "partial"
    elif warning_nodes or report_diagnostics:
        run.status = "completed_with_warnings"
    else:
        run.status = "completed"
    if evidence:
        run.error_message = None
    elif not run.error_message:
        run.error_message = (
            "未获得同时满足来源真实性和研究相关性准入、可用于研究结论"
            "的有效来源；"
            "已生成明确标记缺失证据的"
            f"降级报告，任务状态为 {run.status}。"
        )
    run.completed_at = _utcnow()
    db.commit()


def _replace_runtime_plan_node(
    db: Session,
    run: ResearchAgentRun,
    node: ResearchAgentNode,
    replacement: PlannedNode,
    *,
    reason: str,
) -> None:
    payload = _json_load(run.plan_json, {})
    if not isinstance(payload, dict):
        payload = {}
    nodes = payload.get("nodes")
    if not isinstance(nodes, list):
        return
    for index, item in enumerate(nodes):
        if isinstance(item, dict) and item.get("id") == node.node_key:
            nodes[index] = replacement.model_dump(mode="json")
            break
    old_version = max(
        run.plan_version,
        int(payload.get("version") or 0),
    )
    new_version = old_version + 1
    payload["version"] = new_version
    payload["nodes"] = nodes
    run.plan_json = _json_dump(payload)
    run.plan_version = new_version
    _store_node_artifact(
        db,
        run_id=run.id,
        artifact_type="plan_version",
        payload={
            "version": new_version,
            "action": "adaptive_route",
            "change_reason": reason,
            "plan": payload,
        },
    )


def _rewrite_compare_node_as_single_analysis(
    db: Session,
    run: ResearchAgentRun,
    node: ResearchAgentNode,
    *,
    paper_id: int,
    query: str,
    direct_chunk_ids: list[int],
) -> None:
    dependencies = _json_load(node.dependencies_json, [])
    topic = (
        " ".join((run.topic or query or "单篇论文证据分析").split())[:200]
    )
    if len(topic) < 3:
        topic = "单篇论文证据分析"
    arguments = {
        "paper_id": paper_id,
        "topic": topic,
        "focus_query": query[:300],
        "research_question": (run.research_question or query)[:1000],
        "include_future_work": True,
        "evidence_chunk_ids": direct_chunk_ids[:20],
    }
    reason = (
        f"语义相关性判断仅确认 paper_id={paper_id} 为直接相关资料，"
        "因此不强制执行多论文综述，改用可追溯单篇证据分析。"
    )
    completion = (
        "返回绑定真实论文、页码和 Chunk 的单篇分析；若模型失败，"
        "则保留逐 Chunk 原文证据。"
    )
    replacement = PlannedNode(
        id=node.node_key,
        tool_name="analyze_paper_evidence",
        arguments=arguments,
        depends_on=dependencies,
        reason=reason,
        completion_condition=completion,
        retry_limit=0,
    )
    node.tool_name = replacement.tool_name
    node.input_json = _json_dump(replacement.arguments)
    node.reason = replacement.reason
    node.completion_condition = replacement.completion_condition
    node.retry_limit = replacement.retry_limit
    _replace_runtime_plan_node(
        db,
        run,
        node,
        replacement,
        reason=reason,
    )
    _store_strategy_decision(
        db,
        run_id=run.id,
        node=node,
        strategy="semantic_route",
        outcome="adapted",
        reason=reason,
        fallback_tool="analyze_paper_evidence",
        details={
            "direct_paper_ids": [paper_id],
            "direct_chunk_ids": direct_chunk_ids,
            "avoided_tool": "compare_papers",
        },
    )


def _skip_pending_comparisons(
    db: Session,
    run: ResearchAgentRun,
    *,
    reason: str,
    source_node_key: str,
) -> None:
    for candidate in run.nodes:
        if (
            candidate.status not in {"pending", "retry"}
            or candidate.tool_name != "compare_papers"
            or source_node_key
            not in _json_load(candidate.dependencies_json, [])
        ):
            continue
        candidate.status = "skipped"
        candidate.completed_at = _utcnow()
        candidate.error_message = reason
        _store_strategy_decision(
            db,
            run_id=run.id,
            node=candidate,
            strategy="semantic_route",
            outcome="skipped",
            reason=reason,
            details={
                "avoided_tool": "compare_papers",
                "source_node_key": source_node_key,
            },
        )
    db.commit()


def _relevant_output_key(output_key: str) -> str | None:
    for prefix in ("data.", ""):
        old_prefix = f"{prefix}result_paper_ids"
        if (
            output_key == old_prefix
            or output_key.startswith(f"{old_prefix}.")
        ):
            return output_key.replace(
                old_prefix,
                f"{prefix}relevant_paper_ids",
                1,
            )
    return None


def _route_pending_paper_dependent_nodes(
    db: Session,
    run: ResearchAgentRun,
    nodes: list[ResearchAgentNode],
    *,
    source_node_key: str,
    direct_paper_ids: list[int],
) -> None:
    for node in nodes:
        if (
            node.status not in {"pending", "retry"}
            or node.tool_name not in _PAPER_DEPENDENT_TOOLS
        ):
            continue
        planned = _plan_node_for_run(run, node)
        if planned is None:
            continue
        matching_bindings = {
            name: binding
            for name, binding in planned.input_bindings.items()
            if binding.source_node_id == source_node_key
            and _relevant_output_key(binding.output_key) is not None
        }
        if not matching_bindings:
            continue
        if not direct_paper_ids:
            node.status = "skipped"
            node.completed_at = _utcnow()
            node.error_message = (
                "语义相关性判断未确认直接相关论文，"
                f"跳过依赖论文内容的节点 {node.tool_name}。"
            )
            _store_strategy_decision(
                db,
                run_id=run.id,
                node=node,
                strategy="semantic_route",
                outcome="skipped",
                reason=node.error_message,
                details={
                    "avoided_tool": node.tool_name,
                    "source_node_key": source_node_key,
                },
            )
            continue
        bindings = dict(planned.input_bindings)
        for name in matching_bindings:
            binding = bindings[name]
            relevant_key = _relevant_output_key(binding.output_key)
            bindings[name] = binding.model_copy(
                update={"output_key": relevant_key}
            )
        replacement = planned.model_copy(
            update={"input_bindings": bindings}
        )
        _replace_runtime_plan_node(
            db,
            run,
            node,
            replacement,
            reason=(
                "将下游论文节点绑定到语义判断确认的 "
                "relevant_paper_ids，避免使用未筛选论文。"
            ),
        )


def _adapt_execution_to_relevance(
    db: Session,
    run: ResearchAgentRun,
    *,
    source_node: ResearchAgentNode,
    result: dict[str, Any],
    query: str,
) -> None:
    audits = [
        audit
        for audit in _load_relevance_audits(db, run.id)
        if audit.get("node_key") == source_node.node_key
    ]
    if not audits:
        return
    audit = audits[-1]
    comparable = [
        node
        for node in run.nodes
        if node.status in {"pending", "retry"}
        and node.tool_name == "compare_papers"
        and source_node.node_key
        in _json_load(node.dependencies_json, [])
    ]
    paper_dependent_nodes = [
        node
        for node in run.nodes
        if node.status in {"pending", "retry"}
        and node.tool_name in _PAPER_DEPENDENT_TOOLS
        and source_node.node_key
        in _json_load(node.dependencies_json, [])
    ]
    if not comparable and not paper_dependent_nodes:
        return

    direct_ids = [
        int(source["paper_id"])
        for source in result.get("sources", [])
        if isinstance(source, dict)
        and source.get("source_type") == "local_full_text"
        and source.get("relevance_status") == "direct"
        and isinstance(source.get("paper_id"), int)
    ]
    direct_ids = list(dict.fromkeys(direct_ids))
    _route_pending_paper_dependent_nodes(
        db,
        run,
        paper_dependent_nodes,
        source_node_key=source_node.node_key,
        direct_paper_ids=direct_ids,
    )
    if len(direct_ids) >= 2:
        if comparable:
            _store_strategy_decision(
                db,
                run_id=run.id,
                node=comparable[0],
                strategy="semantic_route",
                outcome="comparison_allowed",
                reason=(
                    f"语义判断确认 {len(direct_ids)} 篇直接相关论文，"
                    "允许进行多论文证据比较。"
                ),
                details={"direct_paper_ids": direct_ids[:5]},
            )
        db.commit()
        return

    if len(direct_ids) == 1:
        if not comparable:
            db.commit()
            return
        chosen = comparable[0]
        paper_id = direct_ids[0]
        direct_chunk_ids = [
            int(source["chunk_id"])
            for source in result.get("sources", [])
            if isinstance(source, dict)
            and source.get("paper_id") == paper_id
            and source.get("relevance_status") == "direct"
            and isinstance(source.get("chunk_id"), int)
        ]
        _rewrite_compare_node_as_single_analysis(
            db,
            run,
            chosen,
            paper_id=paper_id,
            query=query,
            direct_chunk_ids=list(dict.fromkeys(direct_chunk_ids)),
        )
        for extra in comparable[1:]:
            extra.status = "skipped"
            extra.completed_at = _utcnow()
            extra.error_message = (
                "已切换到单篇证据分析，额外多论文比较节点不再执行。"
            )
        db.commit()
        return

    if comparable:
        reason = (
            "语义相关性判断未确认至少两篇直接相关论文，"
            "跳过强制多论文比较并继续其余独立路径。"
        )
        _skip_pending_comparisons(
            db,
            run,
            reason=reason,
            source_node_key=source_node.node_key,
        )
    else:
        db.commit()


def _execute_fallback_tool(
    db: Session,
    run: ResearchAgentRun,
    node: ResearchAgentNode,
    planned_node: Any,
    *,
    registry: ToolRegistry,
    session_factory: Callable[[], Session],
    decision_reason: str | None = None,
) -> tuple[bool, dict[str, Any] | None, str | None]:
    fallback_name = planned_node.fallback_tool
    if not fallback_name:
        return False, None, "替代工具未配置。"
    try:
        spec = registry.get(fallback_name)
    except ToolExecutionError as exc:
        return False, None, str(exc)
    arguments = planned_node.fallback_arguments
    if run.tool_calls_used >= run.max_tool_calls:
        return False, None, "工具调用预算已耗尽，不能执行替代工具。"
    call_count = (
        db.query(ResearchAgentToolCall)
        .filter(
            ResearchAgentToolCall.run_id == run.id,
            ResearchAgentToolCall.tool_name == fallback_name,
                ResearchAgentToolCall.status != "interrupted",
        )
        .count()
    )
    if call_count >= spec.max_calls_per_run:
        return False, None, "替代工具已达到单任务调用上限。"
    if (
        fallback_name == "search_arxiv"
        and run.arxiv_requests_used >= run.max_arxiv_requests
    ):
        return False, None, "arXiv 请求预算已耗尽，不能执行替代工具。"
    required_calls = (
        1
        if spec.dynamic_llm_calls and spec.llm_calls_per_execution
        else spec.llm_calls_per_execution
    )
    if (
        required_calls
        and run.llm_calls_used
        + required_calls
        + LLM_REPORT_RESERVED_CALLS
        > run.max_llm_calls
    ):
        return False, None, "LLM 预算已耗尽，不能执行替代工具。"

    run.tool_calls_used += 1
    if fallback_name == "search_arxiv":
        run.arxiv_requests_used += 1
    if not spec.dynamic_llm_calls:
        run.llm_calls_used += spec.llm_calls_per_execution
    call = ResearchAgentToolCall(
        run_id=run.id,
        node_id=node.id,
        tool_name=fallback_name,
        attempt=node.retry_count + 1,
        arguments_summary_json=_json_dump(arguments),
        status="running",
        started_at=_utcnow(),
    )
    db.add(call)
    db.commit()
    started = time.monotonic()
    try:
        result = registry.execute(
            fallback_name,
            arguments,
            ToolContext(
                db=db,
                run_id=run.id,
                node_id=node.id,
                cancel_check=lambda: _is_cancel_requested(
                    run.id,
                    session_factory,
                ),
                consume_llm_call=(
                    _dynamic_llm_call_consumer(db, run)
                    if spec.dynamic_llm_calls
                    else None
                ),
                **_llm_context_fields(),
            ),
        )
        duration_ms = int((time.monotonic() - started) * 1000)
        if duration_ms > spec.timeout * 1000:
            raise ToolExecutionError(
                f"替代工具执行耗时 {duration_ms}ms，超过 {spec.timeout}s 上限。",
                code="AGENT_TOOL_TIMEOUT",
                retryable=False,
            )
        semantic_purpose = _SEMANTIC_ASSESSMENT_PURPOSES.get(
            fallback_name
        )
        if semantic_purpose is not None:
            result = _assess_search_result(
                db,
                run,
                node,
                arguments,
                result,
                evidence_purpose=semantic_purpose,
            )
        valid_evidence = 0
        for raw_source in result.get("sources", []):
            try:
                source = SourceCandidate.model_validate(raw_source)
            except ValidationError:
                continue
            if _store_evidence(
                db,
                run_id=run.id,
                node_id=node.id,
                tool_call_id=call.id,
                source=source,
            ):
                valid_evidence += 1
        call.status = "completed"
        call.duration_ms = duration_ms
        call.completed_at = _utcnow()
        call.result_summary_json = _json_dump(
            {
                **_summarize_tool_result(result),
                "tool_status": result.get("status"),
                "validated_evidence_count": valid_evidence,
                "fallback_tool": fallback_name,
            }
        )
        _store_node_artifact(
            db,
            run_id=run.id,
            artifact_type=NODE_OUTPUT_ARTIFACT,
            payload={
                "node_id": node.id,
                "node_key": node.node_key,
                "tool_name": fallback_name,
                "requested_tool_name": node.tool_name,
                "output": result,
            },
            valid_source_count=valid_evidence,
        )
        _store_strategy_decision(
            db,
            run_id=run.id,
            node=node,
            strategy="fallback_tool",
            outcome="succeeded",
            reason=(
                decision_reason
                or "主工具失败后使用已注册只读替代工具。"
            ),
            fallback_tool=fallback_name,
            details={
                "failed_tool": node.tool_name,
                "fallback_arguments": arguments,
            },
        )
        node.status = "completed"
        node.error_message = None
        node.output_summary_json = call.result_summary_json
        node.completed_at = _utcnow()
        db.commit()
        return True, result, None
    except LeaseLostError:
        raise
    except (ToolExecutionError, Exception) as exc:
        db.rollback()
        call = db.get(ResearchAgentToolCall, call.id)
        category = (
            exc.category
            if isinstance(exc, ToolExecutionError)
            else "internal_error"
        )
        if call is not None:
            call.status = "failed"
            call.duration_ms = int((time.monotonic() - started) * 1000)
            call.error_message = str(exc)[:2000]
            call.completed_at = _utcnow()
            call.result_summary_json = _json_dump(
                {
                    "success": False,
                    "status": "error",
                    "error_category": category,
                    "error_code": "AGENT_FALLBACK_TOOL_FAILED",
                    "retryable": False,
                }
            )
        _store_strategy_decision(
            db,
            run_id=run.id,
            node=node,
            strategy="fallback_tool",
            outcome="failed",
            reason=decision_reason or str(exc),
            fallback_tool=fallback_name,
            error_category=category,
            details={"failed_tool": node.tool_name},
        )
        node.error_message = str(exc)[:2000]
        db.commit()
        return False, None, str(exc)


def _execute_compare_single_fallback(
    db: Session,
    run: ResearchAgentRun,
    node: ResearchAgentNode,
    arguments: dict[str, Any],
    *,
    registry: ToolRegistry,
    session_factory: Callable[[], Session],
    original_error: str,
) -> tuple[bool, dict[str, Any] | None, str | None]:
    planned = _plan_node_for_run(run, node)
    if planned is None:
        return False, None, "无法定位比较节点计划。"
    paper_ids = [
        int(item)
        for item in arguments.get("paper_ids", [])
        if isinstance(item, int) and not isinstance(item, bool)
    ]
    if not paper_ids:
        return False, None, "比较失败后没有可退回分析的论文 ID。"
    index = _load_relevance_index(db, run.id)
    direct_papers = _direct_paper_ids(index, requested=paper_ids)
    selected_paper_id = (
        direct_papers[0] if direct_papers else paper_ids[0]
    )
    direct_chunk_ids: list[int] = []
    for key, value in index.items():
        if (
            value.get("status") != "direct"
            or not key.startswith("local:")
        ):
            continue
        parts = key.split(":", 2)
        if len(parts) != 3:
            continue
        try:
            key_paper_id = int(parts[1])
            key_chunk_id = int(parts[2])
        except ValueError:
            continue
        if key_paper_id == selected_paper_id:
            direct_chunk_ids.append(key_chunk_id)

    topic = (
        " ".join((run.topic or str(arguments.get("topic") or "")).split())
        [:200]
    )
    if len(topic) < 3:
        topic = "单篇论文证据分析"
    fallback_arguments = {
        "paper_id": selected_paper_id,
        "topic": topic,
        "focus_query": (
            run.research_question or run.topic or topic
        )[:300],
        "research_question": (
            run.research_question or run.topic or topic
        )[:1000],
        "include_future_work": bool(
            arguments.get("include_future_work", True)
        ),
        "evidence_chunk_ids": list(dict.fromkeys(direct_chunk_ids))[:20],
    }
    adaptive_plan = planned.model_copy(
        update={
            "fallback_tool": "analyze_paper_evidence",
            "fallback_arguments": fallback_arguments,
        }
    )
    success, result, error = _execute_fallback_tool(
        db,
        run,
        node,
        adaptive_plan,
        registry=registry,
        session_factory=session_factory,
        decision_reason=(
            f"多论文综述失败（{original_error[:500]}）；"
            f"切换到 paper_id={selected_paper_id} 的可追溯单篇证据分析。"
        ),
    )
    if success:
        node.tool_name = "analyze_paper_evidence"
        db.commit()
    return success, result, error


def _execute_node(
    db: Session,
    run: ResearchAgentRun,
    node: ResearchAgentNode,
    *,
    registry: ToolRegistry,
    session_factory: Callable[[], Session],
    completed_outputs: dict[str, dict[str, Any]],
) -> tuple[bool, dict[str, Any] | None, str | None, bool]:
    try:
        spec = registry.get(node.tool_name or "")
    except ToolExecutionError as exc:
        node.status = "failed"
        node.error_message = str(exc)
        node.completed_at = _utcnow()
        _fail_run(db, run, str(exc), node=node)
        return False, None, str(exc), False

    original_arguments = _json_load(node.input_json, {})
    planned_node = _plan_node_for_run(run, node)
    bindings = planned_node.input_bindings if planned_node is not None else {}
    dependencies = _json_load(node.dependencies_json, [])
    node_statuses = {item.node_key: item.status for item in run.nodes}
    try:
        resolved = resolve_node_input(
            tool_name=node.tool_name or "",
            node_id=node.node_key,
            original_arguments=original_arguments,
            bindings=bindings,
            dependencies=dependencies,
            node_statuses=node_statuses,
            completed_outputs=completed_outputs,
            registry=registry,
        )
        arguments = resolved.arguments
        binding_sources = [
            source.as_dict() for source in resolved.binding_sources
        ]
    except BindingResolutionError as exc:
        node.status = "failed"
        node.error_message = str(exc)
        node.started_at = node.started_at or _utcnow()
        node.completed_at = _utcnow()
        _store_node_artifact(
            db,
            run_id=run.id,
            artifact_type=NODE_INPUT_ARTIFACT,
            payload={
                "node_id": node.id,
                "node_key": node.node_key,
                "tool_name": node.tool_name,
                "original_arguments": original_arguments,
                "resolved_arguments": None,
                "binding_sources": [],
                "error": {
                    "category": "validation_error",
                    "code": exc.code,
                    "message": str(exc),
                },
            },
        )
        _store_node_artifact(
            db,
            run_id=run.id,
            artifact_type=NODE_ERROR_ARTIFACT,
            payload={
                "node_id": node.id,
                "node_key": node.node_key,
                "tool_name": node.tool_name,
                "error": {
                    "category": "validation_error",
                    "code": exc.code,
                    "message": str(exc),
                    "retryable": False,
                },
            },
        )
        if node.tool_name == "compare_papers" and planned_node is not None:
            paper_ids: list[int] = []
            for binding in planned_node.input_bindings.values():
                output = completed_outputs.get(binding.source_node_id, {})
                candidates = output.get("result_paper_ids", [])
                if not isinstance(candidates, list):
                    continue
                paper_ids.extend(
                    int(item)
                    for item in candidates
                    if isinstance(item, int)
                    and not isinstance(item, bool)
                )
            paper_ids = list(dict.fromkeys(paper_ids))
            if paper_ids:
                fallback_arguments = {
                    **planned_node.arguments,
                    "paper_ids": paper_ids[:5],
                }
                success, result, error = _execute_compare_single_fallback(
                    db,
                    run,
                    node,
                    fallback_arguments,
                    registry=registry,
                    session_factory=session_factory,
                    original_error=(
                        f"比较输入绑定失败：{exc.code}"
                    ),
                )
                if success:
                    return True, result, None, True
        if (
            planned_node is not None
            and not planned_node.critical
            and planned_node.failure_strategy == "skip"
        ):
            node.status = "skipped"
            node.completed_at = _utcnow()
            _store_strategy_decision(
                db,
                run_id=run.id,
                node=node,
                strategy="skip",
                outcome="skipped",
                reason=str(exc),
                error_category="validation_error",
            )
            db.commit()
            return False, None, str(exc), True
        _fail_run(
            db,
            run,
            f"数据绑定失败：{exc}",
            node=node,
        )
        return False, None, str(exc), False

    adaptive_routing: dict[str, Any] | None = None
    if node.tool_name == "compare_papers":
        arguments, adaptive_routing = _restrict_compare_arguments(
            db,
            run.id,
            arguments,
        )
        if (
            adaptive_routing.get("applied")
            and not adaptive_routing.get("sufficient_for_comparison")
        ):
            success, result, error = _execute_compare_single_fallback(
                db,
                run,
                node,
                arguments,
                registry=registry,
                session_factory=session_factory,
                original_error=(
                    "语义判断未确认至少两篇直接相关论文"
                ),
            )
            if success:
                return True, result, None, True
            _fail_run(
                db,
                run,
                error or "单篇证据分析降级失败。",
                node=node,
            )
            return False, None, error, False
        if adaptive_routing.get("applied"):
            try:
                registry.validate_arguments(
                    node.tool_name or "",
                    arguments,
                )
            except ToolExecutionError as exc:
                _fail_run(db, run, str(exc), node=node)
                return False, None, str(exc), False

    _store_node_artifact(
        db,
        run_id=run.id,
        artifact_type=NODE_INPUT_ARTIFACT,
        payload={
            "node_id": node.id,
            "node_key": node.node_key,
            "tool_name": node.tool_name,
            "original_arguments": original_arguments,
            "resolved_arguments": arguments,
            "binding_sources": binding_sources,
            "adaptive_routing": adaptive_routing,
        },
    )
    last_error: str | None = None
    retryable = False
    last_error_category = "internal_error"
    max_attempts = min(spec.max_attempts, node.retry_limit + 1)
    node.status = "running"
    node.started_at = node.started_at or _utcnow()
    db.commit()

    for attempt in range(1, max_attempts + 1):
        if _is_cancel_requested(run.id, session_factory):
            break
        db.refresh(run)
        if run.tool_calls_used >= run.max_tool_calls:
            _fail_run(
                db,
                run,
                "工具调用预算已耗尽。",
                node=node,
            )
            return False, None, "工具调用预算已耗尽。", False
        tool_call_count = (
            db.query(ResearchAgentToolCall)
            .filter(
                ResearchAgentToolCall.run_id == run.id,
                ResearchAgentToolCall.tool_name == node.tool_name,
                ResearchAgentToolCall.status != "interrupted",
            )
            .count()
        )
        if tool_call_count >= spec.max_calls_per_run:
            _fail_run(
                db,
                run,
                f"工具 {node.tool_name} 已达到单任务调用上限。",
                node=node,
            )
            return False, None, "单工具调用预算已耗尽。", False
        if (
            node.tool_name == "search_arxiv"
            and run.arxiv_requests_used >= run.max_arxiv_requests
        ):
            _fail_run(
                db,
                run,
                "arXiv 网络请求预算已耗尽。",
                node=node,
            )
            return False, None, "arXiv 网络请求预算已耗尽。", False
        required_calls = (
            1
            if spec.dynamic_llm_calls and spec.llm_calls_per_execution
            else spec.llm_calls_per_execution
        )
        if (
            required_calls
            and run.llm_calls_used
            + required_calls
            + LLM_REPORT_RESERVED_CALLS
            > run.max_llm_calls
        ):
            _fail_run(
                db,
                run,
                "LLM 调用预算已耗尽。",
                node=node,
            )
            return False, None, "LLM 调用预算已耗尽。", False

        run.tool_calls_used += 1
        if node.tool_name == "search_arxiv":
            run.arxiv_requests_used += 1
        if not spec.dynamic_llm_calls:
            run.llm_calls_used += spec.llm_calls_per_execution
        call = ResearchAgentToolCall(
            run_id=run.id,
            node_id=node.id,
            tool_name=node.tool_name or "",
            attempt=attempt,
            arguments_summary_json=_json_dump(arguments),
            status="running",
            started_at=_utcnow(),
        )
        db.add(call)
        db.commit()
        started = time.monotonic()
        try:
            result = registry.execute(
                node.tool_name or "",
                arguments,
                ToolContext(
                    db=db,
                    run_id=run.id,
                    node_id=node.id,
                    cancel_check=lambda: _is_cancel_requested(
                        run.id,
                        session_factory,
                    ),
                    consume_llm_call=(
                        _dynamic_llm_call_consumer(db, run)
                        if spec.dynamic_llm_calls
                        else None
                    ),
                    **_llm_context_fields(),
                ),
            )
            duration_ms = int((time.monotonic() - started) * 1000)
            if duration_ms > spec.timeout * 1000:
                raise ToolExecutionError(
                    f"工具执行耗时 {duration_ms}ms，超过声明的 {spec.timeout}s 上限。",
                    code="AGENT_TOOL_TIMEOUT",
                    retryable=True,
                )
            semantic_purpose = _SEMANTIC_ASSESSMENT_PURPOSES.get(
                node.tool_name or ""
            )
            if semantic_purpose is not None:
                result = _assess_search_result(
                    db,
                    run,
                    node,
                    arguments,
                    result,
                    evidence_purpose=semantic_purpose,
                )
            valid_evidence = 0
            for raw_source in result.get("sources", []):
                try:
                    source = SourceCandidate.model_validate(raw_source)
                except ValidationError:
                    continue
                if _store_evidence(
                    db,
                    run_id=run.id,
                    node_id=node.id,
                    tool_call_id=call.id,
                    source=source,
                ):
                    valid_evidence += 1
            call.status = "completed"
            call.duration_ms = duration_ms
            call.completed_at = _utcnow()
            call.result_summary_json = _json_dump(
                {
                    **_summarize_tool_result(result),
                    "tool_status": result.get("status"),
                    "validated_evidence_count": valid_evidence,
                }
            )
            _store_node_artifact(
                db,
                run_id=run.id,
                artifact_type=NODE_OUTPUT_ARTIFACT,
                payload={
                    "node_id": node.id,
                    "node_key": node.node_key,
                    "tool_name": node.tool_name,
                    "output": result,
                },
                valid_source_count=valid_evidence,
            )
            node.status = "completed"
            node.output_summary_json = call.result_summary_json
            node.error_message = None
            node.completed_at = _utcnow()
            db.commit()
            return True, result, None, True
        except ToolExecutionError as exc:
            db.rollback()
            call = db.get(ResearchAgentToolCall, call.id)
            if call is not None:
                call.status = "failed"
                call.duration_ms = int((time.monotonic() - started) * 1000)
                call.error_message = str(exc)[:2000]
                call.result_summary_json = _json_dump(
                    {
                        "success": False,
                        "status": "error",
                        "error_category": exc.category,
                        "error_code": exc.code,
                        "retryable": exc.retryable,
                        "error_details": exc.details,
                    }
                )
                call.completed_at = _utcnow()
            node.retry_count = attempt
            last_error = str(exc)
            retryable = exc.retryable
            last_error_category = exc.category
            rate_limited = exc.code == "ARXIV_RATE_LIMITED"
            if rate_limited:
                retry_after = exc.details.get("retry_after")
                _store_strategy_decision(
                    db,
                    run_id=run.id,
                    node=node,
                    strategy="rate_limit_stop",
                    outcome="failed",
                    reason=(
                        "arXiv 返回限流，停止当前节点重试并保留剩余"
                        " arXiv 请求预算。"
                    ),
                    error_category=exc.category,
                    details={
                        "error_code": exc.code,
                        "retry_after": retry_after,
                        "retry_after_seconds": exc.details.get(
                            "retry_after_seconds"
                        ),
                        "cooldown_seconds": exc.details.get(
                            "cooldown_seconds"
                        ),
                        "remaining_arxiv_requests": max(
                            0,
                            run.max_arxiv_requests
                            - run.arxiv_requests_used,
                        ),
                    },
                )
            db.commit()
            if (
                rate_limited
                or not exc.retryable
                or attempt >= max_attempts
            ):
                break
        except Exception as exc:
            if isinstance(exc, LeaseLostError):
                raise
            db.rollback()
            call = db.get(ResearchAgentToolCall, call.id)
            if call is not None:
                call.status = "failed"
                call.duration_ms = int((time.monotonic() - started) * 1000)
                call.error_message = f"{type(exc).__name__}: {exc}"[:2000]
                call.result_summary_json = _json_dump(
                    {
                        "success": False,
                        "status": "error",
                        "error_category": "internal_error",
                        "error_code": "AGENT_TOOL_EXECUTION_FAILED",
                        "retryable": True,
                    }
                )
                call.completed_at = _utcnow()
            node.retry_count = attempt
            last_error = f"{type(exc).__name__}: {exc}"
            retryable = True
            last_error_category = "internal_error"
            db.commit()
            if attempt >= max_attempts:
                break

    if _is_cancel_requested(run.id, session_factory):
        return False, None, "cancelled", False

    strategy = (
        planned_node.failure_strategy
        if planned_node is not None
        else "retry_then_fail"
    )
    if strategy == "fallback_tool" and planned_node is not None:
        fallback_success, fallback_result, fallback_error = (
            _execute_fallback_tool(
                db,
                run,
                node,
                planned_node,
                registry=registry,
                session_factory=session_factory,
            )
        )
        if fallback_success:
            return True, fallback_result, None, True
        last_error = fallback_error or last_error
        last_error_category = "external_service_error"

    if node.tool_name == "compare_papers":
        fallback_success, fallback_result, fallback_error = (
            _execute_compare_single_fallback(
                db,
                run,
                node,
                arguments,
                registry=registry,
                session_factory=session_factory,
                original_error=last_error or "多论文证据综述失败。",
            )
        )
        if fallback_success:
            return True, fallback_result, None, True
        last_error = fallback_error or last_error
        last_error_category = "external_service_error"

    if strategy == "skip":
        node.status = "skipped"
        node.completed_at = _utcnow()
        node.error_message = last_error or "节点已跳过。"
        _store_strategy_decision(
            db,
            run_id=run.id,
            node=node,
            strategy="skip",
            outcome="skipped",
            reason=last_error or "非关键节点执行失败，按计划跳过。",
            error_category=last_error_category,
        )
        _store_node_artifact(
            db,
            run_id=run.id,
            artifact_type=NODE_ERROR_ARTIFACT,
            payload={
                "node_id": node.id,
                "node_key": node.node_key,
                "tool_name": node.tool_name,
                "error": {
                    "category": last_error_category,
                    "code": "AGENT_NODE_SKIPPED",
                    "message": last_error or "节点已跳过。",
                    "retryable": False,
                },
            },
        )
        db.commit()
        return False, None, last_error, True

    _fail_run(
        db,
        run,
        last_error or "工具执行失败。",
        node=node,
    )
    _store_node_artifact(
        db,
        run_id=run.id,
        artifact_type=NODE_ERROR_ARTIFACT,
        payload={
            "node_id": node.id,
            "node_key": node.node_key,
            "tool_name": node.tool_name,
            "error": {
                "category": last_error_category,
                "code": "AGENT_NODE_FAILED",
                "message": last_error or "工具执行失败。",
                "retryable": retryable,
            },
        },
    )
    db.commit()
    return False, None, last_error, retryable


def execute_research_run(
    run_id: str,
    session_factory: Callable[[], Session],
    *,
    registry: ToolRegistry = TOOL_REGISTRY,
    planner: ResearchPlanner | None = None,
    lease: RunLease | None = None,
    heartbeat: LeaseHeartbeat | None = None,
) -> None:
    db = session_factory()
    try:
        run = db.get(ResearchAgentRun, run_id)
        if run is None or run.status == "cancelled":
            return
        if run.status not in {"pending", "running", "cancelling"}:
            return
        if lease is not None:
            if heartbeat is None:
                raise ValueError("A heartbeat is required with an execution lease.")
            assert_lease(db, lease)
            reconcile_claimed_run(db, lease)
            db.refresh(run)
            _install_worker_fence(db, lease, heartbeat)
            if _is_cancel_requested(run.id, session_factory):
                _mark_cancelled(db, run)
                return
        planner = planner or ResearchPlanner(registry=registry)
        run.status = "running"
        run.started_at = run.started_at or _utcnow()
        run.error_message = None
        db.commit()
        budget = _budget_from_run(run)

        persisted_plan = _json_load(run.plan_json, None)
        if persisted_plan is not None and run.plan_version > 0:
            try:
                plan = ValidatedPlan.model_validate(persisted_plan)
            except ValidationError as exc:
                _fail_run(db, run, f"已确认计划无法读取：{exc}")
                return
        else:
            llm_calls_before_plan = run.llm_calls_used
            try:
                plan = planner.create_plan(run.goal, budget)
            except PlanValidationError as exc:
                _apply_planner_llm_usage(
                    run,
                    planner,
                    llm_calls_before_plan,
                )
                _fail_run(db, run, f"计划验证失败：{exc}")
                return
            except Exception as exc:
                _apply_planner_llm_usage(
                    run,
                    planner,
                    llm_calls_before_plan,
                )
                _fail_run(db, run, f"计划生成失败：{type(exc).__name__}: {exc}")
                return
            _apply_planner_llm_usage(
                run,
                planner,
                llm_calls_before_plan,
            )
            planner_diagnostics = getattr(
                planner,
                "last_llm_diagnostics",
                None,
            )
            if planner_diagnostics:
                _store_node_artifact(
                    db,
                    run_id=run.id,
                    artifact_type="llm_diagnostics",
                    payload={
                        "stage": "planner",
                        "generation_mode": plan.generated_by,
                        "attempts": (
                            planner_diagnostics.get("attempts", [])
                            if isinstance(planner_diagnostics, dict)
                            else []
                        ),
                        "diagnostics": (
                            planner_diagnostics
                            if isinstance(planner_diagnostics, dict)
                            else {}
                        ),
                    },
                )
            db.commit()
        if _is_cancel_requested(run.id, session_factory):
            _mark_cancelled(db, run)
            return
        run.topic = plan.topic
        run.research_question = plan.research_question
        run.time_range = plan.time_range
        run.analysis_dimensions_json = _json_dump(plan.analysis_dimensions)
        run.plan_version = plan.version
        persist_plan_nodes(db, run, plan)
        db.commit()

        while True:
            db.refresh(run)
            if _is_cancel_requested(run.id, session_factory):
                _mark_cancelled(db, run)
                return
            elapsed = (
                (_utcnow() - run.started_at).total_seconds()
                if run.started_at
                else 0
            )
            if elapsed > run.max_execution_seconds:
                _fail_run(db, run, "总执行时间预算已耗尽。")
                _finalize_run(db, run, force_partial=True)
                return
            if not _has_unfinished_nodes(run):
                _finalize_run(db, run)
                return
            node = _select_ready_node(run)
            if node is None:
                blocked = _mark_dependency_blocked_nodes(db, run)
                if blocked:
                    db.refresh(run)
                    _finalize_run(db, run)
                    return
                _fail_run(
                    db,
                    run,
                    "没有依赖已满足的 ready 节点，计划可能被失败依赖阻塞。",
                )
                return
            success, result, error, can_continue = _execute_node(
                db,
                run,
                node,
                registry=registry,
                session_factory=session_factory,
                completed_outputs=_load_completed_node_outputs(db, run.id),
            )
            if not success:
                if _is_cancel_requested(run.id, session_factory):
                    _mark_cancelled(db, run)
                    return
                if not can_continue:
                    _mark_dependency_blocked_nodes(db, run)
                    db.expire(run, ["nodes"])
                    if _select_ready_node(run) is not None:
                        run.status = "running"
                        run.error_message = None
                        db.commit()
                        continue
                    _finalize_run(db, run)
                    return
                continue

            db.refresh(run)
            if (
                node.tool_name == "search_arxiv"
                and result is not None
                and int(result.get("result_count") or 0) == 0
            ):
                node_arguments = _json_load(node.input_json, {})
                _store_node_artifact(
                    db,
                    run_id=run.id,
                    artifact_type="replan_decision",
                    payload={
                        "trigger": "external_search_result",
                        "old_plan_version": run.plan_version,
                        "new_plan_version": None,
                        "reason": (
                            "arXiv 外部补充检索已执行，但未返回任何"
                            "题录或摘要结果。"
                        ),
                        "planner_source": "controlled_replan",
                        "added_nodes": [],
                        "accepted": True,
                        "error_category": "empty_result",
                        "external_search_requested": True,
                        "external_search_triggered": True,
                        "external_search_completed": True,
                        "external_search_query": str(
                            node_arguments.get("query") or ""
                        ),
                        "external_search_result_count": 0,
                        "remaining_tool_calls": (
                            run.max_tool_calls - run.tool_calls_used
                        ),
                        "remaining_arxiv_requests": (
                            run.max_arxiv_requests
                            - run.arxiv_requests_used
                        ),
                        "remaining_llm_calls": (
                            run.max_llm_calls - run.llm_calls_used
                        ),
                    },
                )
                db.commit()
            if (
                node.tool_name == "search_local_papers"
                and result is not None
            ):
                _adapt_execution_to_relevance(
                    db,
                    run,
                    source_node=node,
                    result=result,
                    query=str(result.get("query") or ""),
                )
                db.refresh(run)
            zero_evidence_trigger = (
                node.tool_name == "search_local_papers"
                and _search_result_has_zero_effective_evidence(result)
            )
            can_replan = run.replan_count < run.max_replans
            zero_evidence_replan_exhausted = (
                zero_evidence_trigger
                and _zero_evidence_replan_used(db, run.id)
            )
            elapsed_before_replan = (
                (_utcnow() - run.started_at).total_seconds()
                if run.started_at
                else 0
            )
            remaining_tool_calls = (
                run.max_tool_calls - run.tool_calls_used
            )
            remaining_arxiv_requests = (
                run.max_arxiv_requests - run.arxiv_requests_used
            )
            replan_budget_block_reason: str | None = None
            if elapsed_before_replan >= run.max_execution_seconds:
                replan_budget_block_reason = (
                    "总执行时间预算已耗尽，未触发额外重规划。"
                )
            elif remaining_tool_calls <= 0:
                replan_budget_block_reason = (
                    "工具调用预算已耗尽，未触发额外重规划。"
                )
            elif (
                zero_evidence_trigger
                and run.arxiv_requests_used > 0
                and remaining_arxiv_requests <= 0
            ):
                replan_budget_block_reason = (
                    "arXiv 请求预算已耗尽，未触发额外零证据重规划。"
                )
            allow_replan = (
                can_replan
                and not zero_evidence_replan_exhausted
                and replan_budget_block_reason is None
            )
            if (
                node.tool_name == "search_local_papers"
                and result is not None
                and allow_replan
            ):
                old_plan_payload = _json_load(run.plan_json, {})
                try:
                    old_plan = ValidatedPlan.model_validate(old_plan_payload)
                except ValidationError:
                    old_plan = plan
                reused_node_ids = _select_replan_reuse_slots(
                    run,
                    old_plan,
                    budget,
                )
                replan_base = old_plan
                if reused_node_ids:
                    reused_set = set(reused_node_ids)
                    replan_base = old_plan.model_copy(
                        update={
                            "nodes": [
                                item
                                for item in old_plan.nodes
                                if item.id not in reused_set
                            ]
                        }
                    )
                replanned = planner.controlled_replan(
                    replan_base,
                    budget=budget,
                    source_node_id=node.node_key,
                    result=result,
                )
                if replanned is not None:
                    new_ids = {
                        item.id for item in replanned.nodes
                    } - {item.id for item in old_plan.nodes}
                    replan_decision = getattr(
                        planner,
                        "last_replan_decision",
                        None,
                    )
                    if not isinstance(replan_decision, dict):
                        replan_decision = {}
                        external_node = next(
                            (
                                item
                                for item in replanned.nodes
                                if item.id in new_ids
                                and item.tool_name == "search_arxiv"
                            ),
                            None,
                        )
                        if external_node is not None:
                            replan_decision = {
                                "external_search_requested": True,
                                "external_search_query": (
                                    external_node.arguments.get("query")
                                ),
                                "reason": external_node.reason,
                                "error_category": None,
                            }
                    if len(new_ids) > 3:
                        _store_replan_decision(
                            db,
                            run,
                            old_plan,
                            accepted=False,
                            new_plan_version=None,
                            reason="单次重规划新增节点数超过安全上限。",
                            planner_source=replanned.generated_by,
                            added_nodes=sorted(new_ids),
                            reused_node_ids=[],
                            decision=replan_decision,
                            error_category="replan_node_add_limit_exceeded",
                            zero_evidence_trigger=zero_evidence_trigger,
                        )
                        db.commit()
                        continue
                    persist_plan_nodes(
                        db,
                        run,
                        replanned,
                        new_node_ids=new_ids,
                        reused_node_slots=dict(
                            zip(
                                sorted(new_ids),
                                reused_node_ids,
                            )
                        ),
                    )
                    run.replan_count += 1
                    reason = (
                        replan_decision.get("reason")
                        or ResearchPlanner.replan_reason(
                            old_plan,
                            source_node_id=node.node_key,
                            result=result,
                        )
                    )
                    _store_replan_decision(
                        db,
                        run,
                        old_plan,
                        accepted=True,
                        new_plan_version=replanned.version,
                        reason=reason,
                        planner_source=replanned.generated_by,
                        added_nodes=sorted(new_ids),
                        reused_node_ids=reused_node_ids,
                        decision=replan_decision,
                        zero_evidence_trigger=zero_evidence_trigger,
                    )
                    _store_node_artifact(
                        db,
                        run_id=run.id,
                        artifact_type="plan_version",
                        payload={
                            "version": replanned.version,
                            "action": "replanned",
                            "change_reason": reason,
                            "plan": replanned.model_dump(mode="json"),
                        },
                    )
                    db.commit()
                    plan = replanned
                else:
                    replan_decision = getattr(
                        planner,
                        "last_replan_decision",
                        None,
                    )
                    if not isinstance(replan_decision, dict):
                        already_planned = any(
                            item.tool_name == "search_arxiv"
                            for item in old_plan.nodes
                        )
                        replan_decision = {
                            "external_search_requested": False,
                            "external_search_query": None,
                            "reason": (
                                "计划中已经包含 search_arxiv。"
                                if already_planned
                                else "受控重规划未生成可执行节点。"
                            ),
                            "error_category": (
                                "external_search_already_planned"
                                if already_planned
                                else "replan_not_applicable"
                            ),
                        }
                    _store_replan_decision(
                        db,
                        run,
                        old_plan,
                        accepted=False,
                        new_plan_version=None,
                        reason=str(
                            replan_decision.get("reason")
                            or "受控重规划被拒绝。"
                        ),
                        planner_source="controlled_replan",
                        added_nodes=[],
                        reused_node_ids=[],
                        decision=replan_decision,
                        error_category=replan_decision.get(
                            "error_category"
                        ),
                        zero_evidence_trigger=zero_evidence_trigger,
                    )
                    db.commit()
            if (
                node.tool_name == "search_local_papers"
                and result is not None
                and not allow_replan
            ):
                old_plan_payload = _json_load(run.plan_json, {})
                try:
                    old_plan = ValidatedPlan.model_validate(
                        old_plan_payload
                    )
                except ValidationError:
                    old_plan = plan
                relevance_summary = result.get("relevance_summary")
                direct_count = (
                    int(
                        relevance_summary.get("counts", {}).get(
                            "direct"
                        )
                        or 0
                    )
                    if isinstance(relevance_summary, dict)
                    and isinstance(
                        relevance_summary.get("counts"),
                        dict,
                    )
                    else int(result.get("result_count") or 0)
                )
                already_planned = any(
                    item.tool_name == "search_arxiv"
                    for item in old_plan.nodes
                )
                external_needed = direct_count < 2 and not already_planned
                if zero_evidence_replan_exhausted:
                    rejection_reason = (
                        "本任务已经使用过一次零证据触发重规划；"
                        "为避免循环，不再追加新的研究节点。"
                    )
                    rejection_category = "zero_evidence_replan_limit"
                elif replan_budget_block_reason is not None:
                    rejection_reason = replan_budget_block_reason
                    rejection_category = "replan_budget_exhausted"
                else:
                    rejection_reason = (
                        "动态重规划次数预算已耗尽，"
                        "未触发新的研究节点。"
                    )
                    rejection_category = "replan_budget_exhausted"
                _store_replan_decision(
                    db,
                    run,
                    old_plan,
                    accepted=False,
                    new_plan_version=None,
                    reason=rejection_reason,
                    planner_source="controlled_replan",
                    added_nodes=[],
                    reused_node_ids=[],
                    decision={
                        "external_search_requested": external_needed,
                        "external_search_query": (
                            old_plan.search_query or old_plan.topic
                        )
                        if external_needed
                        else None,
                    },
                    error_category=rejection_category,
                    zero_evidence_trigger=zero_evidence_trigger,
                )
                db.commit()
    finally:
        db.close()
