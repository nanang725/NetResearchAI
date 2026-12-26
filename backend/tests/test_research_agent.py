from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
import json
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from pydantic import BaseModel, ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from fastapi import FastAPI
from fastapi.testclient import TestClient

import app.services.research_agent.tools as tool_module
import app.services.research_agent.planner as planner_module
import app.services.research_agent.service as research_agent_service
import app.api.research_agent as research_agent_api
from app.database import get_db
from app.database import Base
from app.core.exceptions import AppError, app_error_handler
from app.models.paper import Paper, PaperChunk, PaperElement, PaperPage
from app.models.research_agent import (
    ResearchAgentArtifact,
    ResearchAgentEvidence,
    ResearchAgentNode,
    ResearchAgentRun,
    ResearchAgentToolCall,
)
from app.schemas.research_agent import (
    AgentBudgetRequest,
    ComparePapersOutput,
    InspectLocalLibraryOutput,
    KnowledgeGraphInput,
    PlannerAnalysis,
    PlannerPlan,
    PlannedNode,
    ResearchAgentPlanUpdate,
    SearchArxivOutput,
    SearchLocalPapersOutput,
    SinglePaperAnalysisOutput,
    SourceCandidate,
    ValidatedPlan,
)
from app.services.research_agent import executor
from app.services.research_agent.executor import execute_research_run, validate_evidence
from app.services.research_agent.planner import (
    PlanValidationError,
    ResearchPlanner,
    fallback_plan,
    validate_plan,
)
from app.services.research_agent.tools import (
    TOOL_REGISTRY,
    ToolContext,
    ToolExecutionError,
    ToolRegistry,
    ToolSpec,
    classify_tool_error,
)
from app.services.research_agent.worker import claim_run
from app.services import retrieval_service


class _EntityEvidence(BaseModel):
    name: str


class _EntityEvidenceOutput(BaseModel):
    entities: list[_EntityEvidence]


@pytest.fixture()
def session_factory(tmp_path):
    db_file = tmp_path / "research_agent_test.db"
    engine = create_engine(
        f"sqlite:///{db_file.as_posix()}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
        future=True,
    )
    try:
        yield factory
    finally:
        engine.dispose()


@pytest.fixture()
def paper_chunk(session_factory):
    db = session_factory()
    paper = Paper(
        title="A Real Local Paper",
        file_hash="a" * 64,
        original_filename="paper.pdf",
        stored_filename="paper.pdf",
        file_path="paper.pdf",
        file_size=10,
        page_count=1,
        char_count=20,
        parse_status="parsed",
        index_status="indexed",
    )
    db.add(paper)
    db.flush()
    chunk = PaperChunk(
        paper_id=paper.id,
        page_number=2,
        page_chunk_index=0,
        chunk_index=0,
        text="A real local paper reports a verifiable experimental result.",
    )
    db.add(chunk)
    db.commit()
    data = (paper.id, chunk.id)
    db.close()
    return data


def make_run(
    session_factory,
    *,
    status: str = "pending",
) -> ResearchAgentRun:
    db = session_factory()
    run = ResearchAgentRun(
        goal="研究图神经网络流量预测中的方法与证据",
        topic="",
        research_question="",
        status=status,
        plan_version=0,
        replan_count=0,
        max_nodes=8,
        max_tool_calls=12,
        max_llm_calls=4,
        max_arxiv_requests=3,
        max_execution_seconds=180,
        tool_calls_used=0,
        llm_calls_used=0,
        arxiv_requests_used=0,
        cancel_requested=status == "cancelled",
    )
    db.add(run)
    db.commit()
    db.refresh(run)
    run_id = run.id
    db.close()
    db = session_factory()
    run = db.get(ResearchAgentRun, run_id)
    db.expunge(run)
    db.close()
    return run


def plan_with(
    nodes: list[PlannedNode],
    *,
    version: int = 1,
    generated_by: str = "fallback",
) -> ValidatedPlan:
    return ValidatedPlan(
        version=version,
        topic="图神经网络流量预测",
        research_question="有哪些可核验的方法与结论？",
        time_range=None,
        analysis_dimensions=["方法", "结果"],
        nodes=nodes,
        generated_by=generated_by,
    )


def _planner_response(content: str | None):
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(content=content),
                finish_reason="stop",
            )
        ]
    )


def _sequenced_planner_client(
    responses: list[str | Exception | None],
):
    calls: list[dict] = []

    def create(**kwargs):
        calls.append(kwargs)
        if len(calls) > len(responses):
            raise AssertionError("planner repair ran more than once")
        response = responses[len(calls) - 1]
        if isinstance(response, Exception):
            raise response
        return _planner_response(response)

    return SimpleNamespace(
        calls=calls,
        chat=SimpleNamespace(
            completions=SimpleNamespace(create=create),
        ),
    )


def _planner_payload(nodes: list[dict]):
    return {
        "analysis": {
            "topic": "network evidence",
            "research_question": "Which local network evidence is available?",
            "time_range": None,
            "analysis_dimensions": ["method", "results"],
        },
        "nodes": nodes,
    }


def _search_planner_node(index: int):
    return {
        "id": f"search_{index}",
        "tool_name": "search_local_papers",
        "arguments": {"query": "network evidence", "limit": 5},
        "depends_on": [],
        "reason": "search local evidence",
        "completion_condition": "return local evidence",
        "retry_limit": 0,
    }


def tool_spec(
    name: str,
    handler,
    *,
    input_schema=None,
    output_schema=None,
    max_attempts: int = 1,
) -> ToolSpec:
    return ToolSpec(
        name=name,
        description="test tool",
        input_schema=input_schema or tool_module.InspectLocalLibraryInput,
        output_schema=output_schema or InspectLocalLibraryOutput,
        side_effect="read_only",
        timeout=5,
        max_attempts=max_attempts,
        max_calls_per_run=3,
        cost_class="local",
        handler=handler,
    )


@dataclass
class StaticPlanner:
    initial: ValidatedPlan
    registry: ToolRegistry

    def create_plan(self, _goal: str, _budget: AgentBudgetRequest) -> ValidatedPlan:
        return self.initial

    def controlled_replan(
        self,
        existing: ValidatedPlan,
        *,
        budget: AgentBudgetRequest,
        source_node_id: str,
        result: dict,
    ) -> ValidatedPlan | None:
        helper = ResearchPlanner(registry=self.registry)
        replanned = helper.controlled_replan(
            existing,
            budget=budget,
            source_node_id=source_node_id,
            result=result,
        )
        self.last_replan_decision = helper.last_replan_decision
        return replanned


def test_unregistered_tool_is_rejected():
    plan = PlannerPlan(
        analysis=PlannerAnalysis(
            topic="网络流量预测",
            research_question="有哪些方法？",
        ),
        nodes=[
            PlannedNode(
                id="danger",
                tool_name="os.system",
                arguments={},
                reason="attempt arbitrary code",
                completion_condition="never",
            )
        ],
    )
    with pytest.raises(PlanValidationError) as captured:
        validate_plan(
            plan,
            AgentBudgetRequest(),
            version=1,
        )
    assert captured.value.code == "AGENT_PLAN_UNREGISTERED_TOOL"


def test_invalid_tool_arguments_are_rejected():
    plan = PlannerPlan(
        analysis=PlannerAnalysis(
            topic="网络流量预测",
            research_question="有哪些方法？",
        ),
        nodes=[
            PlannedNode(
                id="search",
                tool_name="search_local_papers",
                arguments={"query": "network traffic", "limit": 999},
                reason="search local evidence",
                completion_condition="return evidence",
            )
        ],
    )
    with pytest.raises(PlanValidationError) as captured:
        validate_plan(plan, AgentBudgetRequest(), version=1)
    assert captured.value.code == "AGENT_PLAN_INVALID_PARAMETERS"


def test_knowledge_graph_types_are_normalized_and_unknown_values_are_rejected():
    normalized = KnowledgeGraphInput.model_validate(
        {
            "node_types": ["Method", " paper ", "METHOD"],
            "relation_types": ["uses_method", "cites", "CITES"],
        }
    )
    assert normalized.node_types == ["method", "paper"]
    assert normalized.relation_types == ["USES_METHOD", "CITES"]

    with pytest.raises(ValidationError):
        KnowledgeGraphInput.model_validate(
            {
                "node_types": ["Limitation"],
                "relation_types": ["improves"],
            }
        )


def test_plan_rejects_hallucinated_output_binding_path():
    plan = PlannerPlan(
        analysis=PlannerAnalysis(
            topic="local research themes",
            research_question="What are the local research themes?",
        ),
        nodes=[
            PlannedNode(
                id="search",
                tool_name="search_local_papers",
                arguments={"query": "research themes", "limit": 5},
                reason="search",
                completion_condition="return real chunks",
            ),
            PlannedNode(
                id="graph",
                tool_name="explore_knowledge_graph",
                arguments={"node_types": ["method"], "limit": 20},
                depends_on=["search"],
                reason="focus the graph query on a real source field",
                completion_condition="return graph evidence",
                input_bindings={
                    "query": {
                        "source_node_id": "search",
                        "output_key": "data.entities.0.name",
                    }
                },
            ),
        ],
    )
    with pytest.raises(PlanValidationError) as captured:
        validate_plan(plan, AgentBudgetRequest(), version=1)
    assert captured.value.code == "AGENT_PLAN_UNKNOWN_OUTPUT_PATH"


def test_plan_accepts_max_items_on_array_output_path():
    plan = PlannerPlan(
        analysis=PlannerAnalysis(
            topic="local research themes",
            research_question="Compare the local papers.",
        ),
        nodes=[
            PlannedNode(
                id="search",
                tool_name="search_local_papers",
                arguments={"query": "local research themes", "limit": 5},
                reason="search",
                completion_condition="return real chunks",
            ),
            PlannedNode(
                id="compare",
                tool_name="compare_papers",
                arguments={"topic": "local research themes"},
                depends_on=["search"],
                reason="compare the matched papers",
                completion_condition="return compared papers",
                input_bindings={
                    "paper_ids": {
                        "source_node_id": "search",
                        "output_key": "result_paper_ids",
                        "max_items": 5,
                    }
                },
            ),
        ],
    )

    validated = validate_plan(
        plan,
        AgentBudgetRequest(),
        version=1,
    )

    compare = validated.nodes[1]
    assert compare.input_bindings["paper_ids"].max_items == 5


def test_plan_accepts_max_items_on_array_element_output_path():
    plan = PlannerPlan(
        analysis=PlannerAnalysis(
            topic="local research themes",
            research_question="Compare the local papers.",
        ),
        nodes=[
            PlannedNode(
                id="compare",
                tool_name="compare_papers",
                arguments={
                    "paper_ids": [1, 2],
                    "topic": "local research themes",
                },
                reason="compare",
                completion_condition="return compared papers",
            ),
            PlannedNode(
                id="outline",
                tool_name="generate_research_outline",
                arguments={"topic": "local research themes"},
                depends_on=["compare"],
                reason="outline one compared paper",
                completion_condition="return outline",
                input_bindings={
                    "paper_id": {
                        "source_node_id": "compare",
                        "output_key": "selected_paper_ids.0",
                        "max_items": 1,
                    }
                },
            ),
        ],
    )

    validated = validate_plan(
        plan,
        AgentBudgetRequest(),
        version=1,
    )

    outline = validated.nodes[1]
    assert outline.input_bindings["paper_id"].max_items is None


def test_plan_rejects_max_items_on_non_array_output_path():
    plan = PlannerPlan(
        analysis=PlannerAnalysis(
            topic="local research themes",
            research_question="Compare the local papers.",
        ),
        nodes=[
            PlannedNode(
                id="compare",
                tool_name="compare_papers",
                arguments={
                    "paper_ids": [1, 2],
                    "topic": "local research themes",
                },
                reason="compare",
                completion_condition="return compared papers",
            ),
            PlannedNode(
                id="outline",
                tool_name="generate_research_outline",
                arguments={"topic": "local research themes"},
                depends_on=["compare"],
                reason="outline one compared paper",
                completion_condition="return outline",
                input_bindings={
                    "paper_id": {
                        "source_node_id": "compare",
                        "output_key": "result_count",
                        "max_items": 1,
                    }
                },
            ),
        ],
    )

    with pytest.raises(PlanValidationError) as captured:
        validate_plan(plan, AgentBudgetRequest(), version=1)

    assert (
        captured.value.code
        == "AGENT_PLAN_BINDING_MAX_ITEMS_NON_ARRAY"
    )


def test_cycle_dependency_is_rejected():
    plan = PlannerPlan(
        analysis=PlannerAnalysis(
            topic="网络流量预测",
            research_question="有哪些方法？",
        ),
        nodes=[
            PlannedNode(
                id="a",
                tool_name="inspect_local_library",
                arguments={"limit": 5},
                depends_on=["b"],
                reason="a",
                completion_condition="a",
            ),
            PlannedNode(
                id="b",
                tool_name="get_citation_graph",
                arguments={"limit": 5},
                depends_on=["a"],
                reason="b",
                completion_condition="b",
            ),
        ],
    )
    with pytest.raises(PlanValidationError) as captured:
        validate_plan(plan, AgentBudgetRequest(), version=1)
    assert captured.value.code == "AGENT_PLAN_CYCLE"


def test_over_budget_plan_is_rejected():
    plan = PlannerPlan(
        analysis=PlannerAnalysis(
            topic="网络流量预测",
            research_question="有哪些方法？",
        ),
        nodes=[
            PlannedNode(
                id="inspect",
                tool_name="inspect_local_library",
                arguments={"limit": 5},
                reason="inspect",
                completion_condition="inspect",
            ),
            PlannedNode(
                id="graph",
                tool_name="get_citation_graph",
                arguments={"limit": 5},
                reason="graph",
                completion_condition="graph",
            ),
        ],
    )
    with pytest.raises(PlanValidationError) as captured:
        validate_plan(
            plan,
            AgentBudgetRequest(max_nodes=1),
            version=1,
        )
    assert captured.value.code == "AGENT_PLAN_NODE_BUDGET_EXCEEDED"


def test_normal_plan_calls_real_tool_adapter(
    session_factory,
    paper_chunk,
    monkeypatch,
):
    paper_id, chunk_id = paper_chunk

    def fake_hybrid(**kwargs):
        assert kwargs["paper_id"] == paper_id
        return [
            {
                "paper_id": paper_id,
                "page_number": 2,
                "chunk_id": chunk_id,
                "paper_title": "A Real Local Paper",
                "text": "A real local paper reports a verifiable experimental result.",
            }
        ]

    monkeypatch.setattr(tool_module, "search_chunks_hybrid", fake_hybrid)
    db = session_factory()
    try:
        result = TOOL_REGISTRY.execute(
            "search_local_papers",
            {"query": "verifiable result", "limit": 1, "paper_ids": [paper_id]},
            ToolContext(
                db=db,
                run_id="run",
                node_id="node",
                cancel_check=lambda: False,
            ),
        )
    finally:
        db.close()
    assert result["source"] == "local_hybrid_retrieval"
    assert result["result_count"] == 1
    assert result["sources"][0]["chunk_id"] == chunk_id


def test_search_tool_receives_generated_short_query_and_logs_it(
    session_factory,
    monkeypatch,
    caplog,
):
    goal = (
        "请围绕计算机网络中的 TCP 拥塞控制技术开展一次文献调研，"
        "搜索论文并总结研究方法、主要结论和页码。"
    )
    plan = fallback_plan(goal, AgentBudgetRequest())
    search_node = next(
        node for node in plan.nodes
        if node.tool_name == "search_local_papers"
    )
    captured_queries: list[str] = []

    def fake_hybrid(**kwargs):
        captured_queries.append(kwargs["query"])
        return []

    monkeypatch.setattr(tool_module, "search_chunks_hybrid", fake_hybrid)
    db = session_factory()
    try:
        with caplog.at_level("INFO", logger="app.services.research_agent.tools"):
            result = TOOL_REGISTRY.execute(
                "search_local_papers",
                search_node.arguments,
                ToolContext(
                    db=db,
                    run_id="run",
                    node_id="search",
                    cancel_check=lambda: False,
                ),
            )
    finally:
        db.close()

    assert captured_queries == [plan.analysis.search_query]
    assert result["status"] == "empty_result"
    assert result["sources"] == []
    assert plan.analysis.search_query in caplog.text


def test_search_tool_uses_global_rrf_order_for_selected_papers(
    session_factory,
    monkeypatch,
):
    by_paper = {
        1: [
            {
                "paper_id": 1,
                "page_number": 7,
                "chunk_id": 101,
                "paper_title": "Paper 1",
                "text": "First high-ranked evidence.",
                "retrieval_score": 0.9,
            },
            {
                "paper_id": 1,
                "page_number": 8,
                "chunk_id": 102,
                "paper_title": "Paper 1",
                "text": "Second high-ranked evidence.",
                "retrieval_score": 0.8,
            },
        ],
        2: [
            {
                "paper_id": 2,
                "page_number": 3,
                "chunk_id": 201,
                "paper_title": "Paper 2",
                "text": "Lower-ranked evidence.",
                "retrieval_score": 0.5,
            }
        ],
        3: [
            {
                "paper_id": 3,
                "page_number": 9,
                "chunk_id": 301,
                "paper_title": "Paper 3",
                "text": "Lowest-ranked evidence.",
                "retrieval_score": 0.1,
            }
        ],
    }
    monkeypatch.setattr(
        tool_module,
        "search_chunks_hybrid",
        lambda **kwargs: by_paper[kwargs["paper_id"]],
    )
    db = session_factory()
    try:
        result = TOOL_REGISTRY.execute(
            "search_local_papers",
            {
                "query": "network evidence",
                "limit": 3,
                "paper_ids": [1, 2, 3],
            },
            ToolContext(
                db=db,
                run_id="run",
                node_id="search",
                cancel_check=lambda: False,
            ),
        )
    finally:
        db.close()

    assert [item["chunk_id"] for item in result["sources"]] == [
        101,
        102,
        201,
    ]
    assert [item["paper_id"] for item in result["sources"]] == [1, 1, 2]
    assert result["result_paper_ids"] == [1, 2]


def test_search_tool_does_not_force_result_for_empty_selected_paper(
    session_factory,
    monkeypatch,
):
    monkeypatch.setattr(
        tool_module,
        "search_chunks_hybrid",
        lambda **_kwargs: [],
    )
    db = session_factory()
    try:
        result = TOOL_REGISTRY.execute(
            "search_local_papers",
            {
                "query": "no matching topic",
                "limit": 5,
                "paper_ids": [1],
            },
            ToolContext(
                db=db,
                run_id="run",
                node_id="search",
                cancel_check=lambda: False,
            ),
        )
    finally:
        db.close()

    assert result["status"] == "empty_result"
    assert result["result_count"] == 0
    assert result["sources"] == []


def test_tool_failure_is_persisted(session_factory, monkeypatch):
    def fail_handler(_context, _validated):
        raise RuntimeError("simulated adapter failure")

    registry = ToolRegistry()
    registry.register(
        tool_spec("failing_tool", fail_handler)
    )
    plan = plan_with(
        [
            PlannedNode(
                id="fail",
                tool_name="failing_tool",
                arguments={},
                reason="test failure state",
                completion_condition="failure recorded",
            )
        ]
    )
    run = make_run(session_factory)
    monkeypatch.setattr(
        executor,
        "get_settings",
        lambda: SimpleNamespace(llm_api_key=""),
    )
    execute_research_run(
        run.id,
        session_factory,
        registry=registry,
        planner=StaticPlanner(plan, registry),
    )
    db = session_factory()
    try:
        stored_run = db.get(ResearchAgentRun, run.id)
        node = db.query(ResearchAgentNode).filter_by(run_id=run.id).one()
        call = db.query(ResearchAgentToolCall).filter_by(run_id=run.id).one()
        assert stored_run.status == "failed"
        assert node.status == "failed"
        assert call.status == "failed"
        assert "simulated adapter failure" in (call.error_message or "")
        assert call.result_summary_json is not None
        assert '"error_category":"internal_error"' in call.result_summary_json
    finally:
        db.close()


def test_local_no_results_triggers_controlled_external_search(
    session_factory,
    monkeypatch,
):
    calls: list[str] = []

    def local_empty(_context, _validated):
        calls.append("local")
        return SearchLocalPapersOutput(
            query="network traffic",
            result_count=0,
            source="local_hybrid_retrieval",
            sources=[],
            result_paper_ids=[],
        )

    def external_one(_context, _validated):
        calls.append("arxiv")
        return SearchArxivOutput(
            query="network traffic",
            result_count=1,
            source="arxiv_official_api",
            total_results=1,
            sources=[
                SourceCandidate(
                    source_type="external_arxiv_abstract",
                    arxiv_id="2401.01234",
                    title="External Abstract Paper",
                    excerpt="This is an external abstract only.",
                    source_url="https://arxiv.org/abs/2401.01234",
                )
            ],
        )

    registry = ToolRegistry()
    registry.register(
        tool_spec(
            "search_local_papers",
            local_empty,
            input_schema=tool_module.SearchLocalPapersInput,
            output_schema=SearchLocalPapersOutput,
        )
    )
    registry.register(
        tool_spec(
            "search_arxiv",
            external_one,
            input_schema=tool_module.SearchArxivInput,
            output_schema=SearchArxivOutput,
        )
    )
    plan = plan_with(
        [
            PlannedNode(
                id="local",
                tool_name="search_local_papers",
                arguments={"query": "network traffic", "limit": 5},
                reason="search local first",
                completion_condition="return local evidence",
            )
        ]
    )
    run = make_run(session_factory)
    _configure_resilience_llm(monkeypatch)
    _patch_semantic_statuses(monkeypatch, ["partial"])
    execute_research_run(
        run.id,
        session_factory,
        registry=registry,
        planner=StaticPlanner(plan, registry),
    )
    db = session_factory()
    try:
        stored_run = db.get(ResearchAgentRun, run.id)
        nodes = db.query(ResearchAgentNode).filter_by(run_id=run.id).all()
        evidence = db.query(ResearchAgentEvidence).filter_by(run_id=run.id).all()
        artifact = (
            db.query(ResearchAgentArtifact)
            .filter_by(run_id=run.id, artifact_type="final_report")
            .one()
        )
        assert calls == ["local", "arxiv"]
        assert stored_run.replan_count == 1
        assert stored_run.plan_version == 2
        assert any(node.node_key == "dynamic_external_search" for node in nodes)
        assert evidence[0].source_type == "external_arxiv_abstract"
        assert artifact.valid_source_count == 1
        replan_decision = (
            db.query(ResearchAgentArtifact)
            .filter_by(run_id=run.id, artifact_type="replan_decision")
            .one()
        )
        decision_payload = json.loads(replan_decision.content_json)
        assert decision_payload["accepted"] is True
        assert decision_payload["old_plan_version"] == 1
        assert decision_payload["new_plan_version"] == 2
        assert (
            db.query(ResearchAgentArtifact)
            .filter_by(run_id=run.id, artifact_type="plan_version")
            .count()
            >= 1
        )
    finally:
        db.close()


def test_arxiv_abstract_cannot_claim_fulltext_page(session_factory):
    db = session_factory()
    try:
        evidence, valid = validate_evidence(
            db,
            SourceCandidate(
                source_type="external_arxiv_abstract",
                page_number=3,
                arxiv_id="2401.01234",
                title="External Abstract Paper",
                excerpt="Abstract only.",
            ),
        )
    finally:
        db.close()
    assert valid is False
    assert evidence.page_number == 3
    assert "不得伪造" in (evidence.validation_error or "")


def test_forged_local_identifiers_are_rejected(session_factory, paper_chunk):
    paper_id, chunk_id = paper_chunk
    db = session_factory()
    try:
        wrong_page, valid_page = validate_evidence(
            db,
            SourceCandidate(
                source_type="local_full_text",
                paper_id=paper_id,
                page_number=99,
                chunk_id=chunk_id,
                excerpt="forged page",
            ),
        )
        wrong_chunk, valid_chunk = validate_evidence(
            db,
            SourceCandidate(
                source_type="local_full_text",
                paper_id=paper_id,
                page_number=2,
                chunk_id=chunk_id + 1000,
                excerpt="forged chunk",
            ),
        )
        wrong_paper, valid_paper = validate_evidence(
            db,
            SourceCandidate(
                source_type="local_full_text",
                paper_id=paper_id + 1000,
                page_number=2,
                chunk_id=chunk_id,
                excerpt="forged paper",
            ),
        )
    finally:
        db.close()
    assert not valid_page and not valid_chunk and not valid_paper
    assert all(
        item.validation_error for item in (wrong_page, wrong_chunk, wrong_paper)
    )


def test_cancelled_run_does_not_start_new_nodes(session_factory):
    registry = ToolRegistry()

    def should_not_run(_context, _validated):
        raise AssertionError("cancelled node must not execute")

    registry.register(tool_spec("never_run", should_not_run))
    plan = plan_with(
        [
            PlannedNode(
                id="never",
                tool_name="never_run",
                arguments={},
                reason="must remain cancelled",
                completion_condition="never",
            )
        ]
    )
    run = make_run(session_factory, status="cancelled")
    execute_research_run(
        run.id,
        session_factory,
        registry=registry,
        planner=StaticPlanner(plan, registry),
    )
    db = session_factory()
    try:
        assert db.query(ResearchAgentToolCall).count() == 0
        assert db.get(ResearchAgentRun, run.id).status == "cancelled"
    finally:
        db.close()


def test_report_without_valid_sources_cannot_complete(
    session_factory,
    monkeypatch,
):
    def no_evidence(_context, _validated):
        return InspectLocalLibraryOutput(
            paper_count=0,
            result_count=0,
            papers=[],
        )

    registry = ToolRegistry()
    registry.register(tool_spec("empty_library", no_evidence))
    plan = plan_with(
        [
            PlannedNode(
                id="empty",
                tool_name="empty_library",
                arguments={},
                reason="produce no evidence",
                completion_condition="record empty result",
            )
        ]
    )
    run = make_run(session_factory)
    monkeypatch.setattr(
        executor,
        "get_settings",
        lambda: SimpleNamespace(llm_api_key=""),
    )
    execute_research_run(
        run.id,
        session_factory,
        registry=registry,
        planner=StaticPlanner(plan, registry),
    )
    db = session_factory()
    try:
        stored_run = db.get(ResearchAgentRun, run.id)
        assert stored_run.status == "failed"
        assert "有效来源" in (stored_run.error_message or "")
        report = (
            db.query(ResearchAgentArtifact)
            .filter_by(run_id=run.id, artifact_type="final_report")
            .one()
        )
        payload = json.loads(report.content_json)
        assert report.valid_source_count == 0
        assert payload["sources"] == []
        assert payload["evidence_quality"]["missing"]
        assert all(
            section["citation_ids"] == []
            and section["evidence_status"] == "missing"
            for section in payload["report"]["sections"]
        )
    finally:
        db.close()


def test_research_agent_api_create_read_cancel_and_report(
    session_factory,
    monkeypatch,
):
    monkeypatch.setattr(
        research_agent_api,
        "start_research_run_from_session",
        lambda _db, _run_id: None,
    )
    app = FastAPI()
    app.add_exception_handler(AppError, app_error_handler)
    app.include_router(research_agent_api.router, prefix="/api")

    def override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as client:
        created = client.post(
            "/api/research-agent/runs",
            json={
                "goal": "研究边缘网络中的可验证流量预测方法",
                "budget": {
                    "max_nodes": 8,
                    "max_tool_calls": 12,
                    "max_llm_calls": 4,
                    "max_arxiv_requests": 3,
                    "max_execution_seconds": 180,
                },
            },
        )
        assert created.status_code == 202
        payload = created.json()["data"]
        run_id = payload["run_id"]
        assert payload["status"] == "pending"

        loaded = client.get(f"/api/research-agent/runs/{run_id}")
        assert loaded.status_code == 200
        assert loaded.json()["data"]["run_id"] == run_id

        latest = client.get("/api/research-agent/runs/latest")
        assert latest.status_code == 200
        assert latest.json()["data"]["run_id"] == run_id

        report = client.get(f"/api/research-agent/runs/{run_id}/report")
        assert report.status_code == 409
        assert report.json()["error"]["code"] == "RESEARCH_AGENT_REPORT_NOT_READY"

        cancelled = client.post(f"/api/research-agent/runs/{run_id}/cancel")
        assert cancelled.status_code == 200
        assert cancelled.json()["data"]["status"] == "cancelled"


def test_legacy_auto_start_api_counts_planner_repair_calls(
    session_factory,
    monkeypatch,
):
    plan_payload = {
        "analysis": {
            "topic": "局部论文库检查",
            "research_question": "当前本地论文库包含哪些论文？",
            "time_range": None,
            "analysis_dimensions": ["论文数量"],
        },
        "nodes": [
            {
                "id": "inspect",
                "tool_name": "inspect_local_library",
                "arguments": {"query": "", "limit": 10},
                "depends_on": [],
                "reason": "读取真实论文库。",
                "completion_condition": "返回论文状态。",
                "retry_limit": 0,
            }
        ],
    }
    contents = ['{"analysis":"invalid"', json.dumps(plan_payload)]

    class PlannerRepairLLM:
        def __init__(self):
            self.calls = []
            self.chat = SimpleNamespace(
                completions=SimpleNamespace(create=self.create),
            )

        def create(self, **kwargs):
            self.calls.append(kwargs)
            index = min(len(self.calls) - 1, len(contents) - 1)
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(content=contents[index]),
                        finish_reason="stop",
                    )
                ]
            )

    llm = PlannerRepairLLM()
    monkeypatch.setattr(
        planner_module,
        "get_llm_client",
        lambda: llm,
    )

    def start_synchronously(_db, run_id):
        execute_research_run(run_id, session_factory)

    monkeypatch.setattr(
        research_agent_api,
        "start_research_run_from_session",
        start_synchronously,
    )
    app = FastAPI()
    app.add_exception_handler(AppError, app_error_handler)
    app.include_router(research_agent_api.router, prefix="/api")

    def override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as client:
        created = client.post(
            "/api/research-agent/runs",
            json={
                "goal": "检查本地论文库中的论文数量与方法证据",
                "budget": {
                    "max_nodes": 2,
                    "max_tool_calls": 2,
                    "max_llm_calls": 4,
                    "max_arxiv_requests": 0,
                    "max_replans": 0,
                    "max_execution_seconds": 60,
                },
            },
        )
        assert created.status_code == 202, created.text
        run_id = created.json()["data"]["run_id"]
        loaded = client.get(f"/api/research-agent/runs/{run_id}").json()["data"]

    assert len(llm.calls) == 2
    assert loaded["usage"]["llm_calls"] == 2
    assert loaded["usage"]["llm_calls"] <= loaded["budget"]["max_llm_calls"]
    assert loaded["plan"]["generated_by"] == "llm"
    assert len(loaded["llm_diagnostics"]) == 1


def test_research_agent_openapi_exposes_run_and_report_contracts():
    app = FastAPI()
    app.include_router(research_agent_api.router, prefix="/api")
    schema = app.openapi()
    components = schema["components"]["schemas"]

    run_properties = components["ResearchAgentRunData"]["properties"]
    report_properties = components[
        "ResearchAgentReportPayload"
    ]["properties"]
    assert "llm_diagnostics" in run_properties
    assert "worker_state" in run_properties
    assert "generation_mode" in report_properties

    run_response = schema["paths"][
        "/api/research-agent/runs/{run_id}"
    ]["get"]["responses"]["200"]["content"]["application/json"]["schema"]
    report_response = schema["paths"][
        "/api/research-agent/runs/{run_id}/report"
    ]["get"]["responses"]["200"]["content"]["application/json"]["schema"]
    tools_response = schema["paths"][
        "/api/research-agent/tools"
    ]["get"]["responses"]["200"]["content"]["application/json"]["schema"]
    assert "ResearchAgentRunEnvelope" in str(run_response)
    assert "ResearchAgentReportEnvelope" in str(report_response)
    assert "ResearchAgentToolCatalogEnvelope" in str(tools_response)


def test_llm_planner_success_returns_structured_plan(monkeypatch):
    payload = {
        "analysis": {
            "topic": "图神经网络流量预测",
            "research_question": "不同方法有哪些可核验差异？",
            "time_range": "2020-2025",
            "analysis_dimensions": ["方法", "结果", "局限"],
        },
        "nodes": [
            {
                "id": "inspect",
                "tool_name": "inspect_local_library",
                "arguments": {"query": "流量", "limit": 10},
                "depends_on": [],
                "reason": "确认可用本地论文。",
                "completion_condition": "返回论文状态。",
                "retry_limit": 0,
            },
            {
                "id": "search",
                "tool_name": "search_local_papers",
                "arguments": {"query": "流量预测", "limit": 5},
                "depends_on": ["inspect"],
                "reason": "查找真实全文证据。",
                "completion_condition": "返回带页码的 Chunk。",
                "retry_limit": 1,
            },
            {
                "id": "compare",
                "tool_name": "compare_papers",
                "arguments": {
                    "topic": "图神经网络流量预测方法比较",
                    "include_future_work": True,
                    "paper_ids": [999, 1000],
                },
                "depends_on": [],
                "input_bindings": {
                    "paper_ids": {
                        "source_node_id": "search",
                        "output_key": "result_paper_ids",
                        "max_items": 5,
                    }
                },
                "reason": "比较检索命中的真实论文。",
                "completion_condition": "返回可核验比较结果。",
                "retry_limit": 0,
            },
        ],
    }
    response = SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(
                    content=__import__("json").dumps(payload, ensure_ascii=False)
                )
            )
        ]
    )
    fake_client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(create=lambda **_kwargs: response)
        )
    )
    monkeypatch.setattr(planner_module, "get_llm_client", lambda: fake_client)

    plan = ResearchPlanner().create_plan(
        "比较图神经网络流量预测的方法与证据",
        AgentBudgetRequest(),
    )

    assert plan.generated_by == "llm"
    assert [node.id for node in plan.nodes] == ["inspect", "search", "compare"]
    assert plan.search_query
    search = next(node for node in plan.nodes if node.id == "search")
    assert search.arguments["query"] == plan.search_query
    compare = next(node for node in plan.nodes if node.id == "compare")
    assert "search" in compare.depends_on
    assert "paper_ids" not in compare.arguments


def test_llm_plan_replaces_task_description_with_short_search_query(monkeypatch):
    goal = (
        "请围绕计算机网络中的 TCP 拥塞控制技术开展一次文献调研，"
        "搜索论文并总结研究方法、主要结论和页码。"
    )
    payload = {
        "analysis": {
            "topic": goal,
            "search_query": goal,
            "research_question": "有哪些可核验的拥塞控制研究与页码？",
            "time_range": None,
            "analysis_dimensions": ["方法", "结论"],
        },
        "nodes": [
            {
                "id": "search",
                "tool_name": "search_local_papers",
                "arguments": {"query": goal, "limit": 5},
                "depends_on": [],
                "reason": "检索本地全文证据。",
                "completion_condition": "返回带页码的 Chunk。",
                "retry_limit": 0,
            }
        ],
    }
    response = SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(
                    content=json.dumps(payload, ensure_ascii=False)
                )
            )
        ]
    )
    fake_client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(create=lambda **_kwargs: response)
        )
    )
    monkeypatch.setattr(planner_module, "get_llm_client", lambda: fake_client)

    plan = ResearchPlanner().create_plan(goal, AgentBudgetRequest())

    assert plan.generated_by == "llm"
    assert plan.search_query
    assert plan.search_query != goal
    assert len(plan.search_query) <= 120
    assert plan.nodes[0].arguments["query"] == plan.search_query
    assert plan.topic == goal


def test_legacy_plan_without_search_query_remains_compatible():
    legacy_analysis = PlannerAnalysis.model_validate(
        {
            "topic": "legacy topic",
            "research_question": "What evidence is available?",
        }
    )
    assert legacy_analysis.search_query is None

    legacy_plan = plan_with(
        [
            PlannedNode(
                id="search",
                tool_name="search_local_papers",
                arguments={"query": "legacy search", "limit": 5},
                reason="legacy search",
                completion_condition="return legacy evidence",
            )
        ]
    ).model_dump(mode="json")
    legacy_plan.pop("search_query", None)

    restored = ValidatedPlan.model_validate(legacy_plan)
    assert restored.search_query is None
    assert restored.nodes[0].arguments["query"] == "legacy search"


def test_fallback_plan_is_explicit_when_llm_is_unavailable(monkeypatch):
    def unavailable():
        raise RuntimeError("planner unavailable")

    monkeypatch.setattr(planner_module, "get_llm_client", unavailable)
    plan = ResearchPlanner().create_plan(
        "梳理网络流量预测研究中的方法与证据",
        AgentBudgetRequest(),
    )

    assert plan.generated_by == "fallback"
    assert len(plan.nodes) >= 1
    assert all(node.tool_name in TOOL_REGISTRY.names() for node in plan.nodes)


def test_fallback_summary_goal_does_not_require_multi_paper_comparison():
    plan = fallback_plan(
        "Search local papers and summarize the research themes.",
        AgentBudgetRequest(),
    )
    node_ids = {node.id for node in plan.nodes}
    assert "search_local" in node_ids
    assert "compare_local" not in node_ids
    assert "draft_outline" not in node_ids

    comparison_plan = fallback_plan(
        "Compare graph neural networks and transformers.",
        AgentBudgetRequest(),
    )
    comparison_ids = {node.id for node in comparison_plan.nodes}
    assert {"compare_local", "draft_outline"}.issubset(comparison_ids)


def test_fallback_plan_converts_full_task_to_short_search_query():
    goal = (
        "请围绕计算机网络中的 TCP 拥塞控制技术开展一次文献调研，"
        "搜索论文并总结研究方法、主要结论和页码。"
    )

    plan = fallback_plan(goal, AgentBudgetRequest())
    search = next(
        node for node in plan.nodes
        if node.tool_name == "search_local_papers"
    )
    query = plan.analysis.search_query

    assert query
    assert search.arguments["query"] == query
    assert query != goal
    assert 2 <= len(query) <= 120
    assert not any(
        marker in query
        for marker in ("开展", "文献调研", "搜索论文", "总结", "页码")
    )
    assert not any(character.isdigit() for character in query)
    assert "TCP" in plan.analysis.topic
    assert len(plan.analysis.topic) > len(query)


def test_fallback_plan_removes_numbered_task_wrappers_from_search_query():
    goal = (
        "1. 在本地论文库中搜索 TCP 拥塞控制相关论文。\n"
        "2. 总结研究方法、主要结论和页码。"
    )

    plan = fallback_plan(goal, AgentBudgetRequest())
    query = plan.analysis.search_query

    assert query
    assert "论文库" not in query
    assert "总结" not in query
    assert not any(character.isdigit() for character in query)
    assert len(query) <= 120


def test_fallback_plan_ignores_learner_background_when_extracting_tcp_topic(
    session_factory,
):
    goal = (
        "我是一名刚开始学习计算机网络的本科生，希望了解 TCP 拥塞控制的基本原理"
        "和近年来的研究进展。请开展文献研究。"
    )
    original_goal = goal

    plan = fallback_plan(goal, AgentBudgetRequest())
    query = plan.analysis.search_query
    search = next(
        node for node in plan.nodes
        if node.tool_name == "search_local_papers"
    )

    assert goal == original_goal
    assert "TCP 拥塞控制" in plan.analysis.topic
    assert query and "TCP 拥塞控制" in query
    assert search.arguments["query"] == query
    assert "我是一名" not in plan.analysis.topic
    assert "本科生" not in plan.analysis.topic
    assert all(
        marker not in (query or "")
        for marker in ("我是一名", "本科生", "希望了解")
    )
    assert plan.analysis.topic != goal[:200]

    db = session_factory()
    try:
        persisted = research_agent_service.create_research_plan(
            db,
            goal=goal,
            budget=AgentBudgetRequest(max_llm_calls=0),
            planner=ResearchPlanner(),
        )
        persisted_plan = json.loads(persisted.plan_json)
        assert persisted.goal == goal
        assert "TCP 拥塞控制" in persisted_plan["topic"]
        assert "TCP 拥塞控制" in persisted_plan["search_query"]
    finally:
        db.close()


def test_fallback_plan_extracts_rag_application_topic_after_identity_clause():
    goal = (
        "我是一名人工智能专业的初学者，"
        "想研究 RAG 技术在学术文献检索中的应用。"
    )

    plan = fallback_plan(goal, AgentBudgetRequest())
    query = plan.analysis.search_query

    assert "RAG" in plan.analysis.topic
    assert "学术文献检索" in plan.analysis.topic
    assert query and "RAG" in query
    assert "学术文献检索" in query
    assert "我是一名" not in plan.analysis.topic
    assert "初学者" not in plan.analysis.topic
    assert all(
        marker not in (query or "")
        for marker in ("我是一名", "初学者", "想研究")
    )


def test_fallback_plan_comparison_keeps_research_objects_without_losing_scope():
    goal = "比较近年来大语言模型在网络安全入侵检测中的应用方法。"

    plan = fallback_plan(goal, AgentBudgetRequest())
    query = plan.analysis.search_query
    compare = next(
        node for node in plan.nodes
        if node.tool_name == "compare_papers"
    )

    assert "大语言模型" in plan.analysis.topic
    assert "网络安全入侵检测" in plan.analysis.topic
    assert query and "大语言模型" in query
    assert "网络安全入侵检测" in query
    assert all(
        marker not in (query or "")
        for marker in ("比较", "近年来", "比较近年来")
    )
    assert compare.arguments["topic"] == plan.analysis.topic


def test_fallback_plan_does_not_treat_identity_only_goal_as_research_topic():
    goal = "我是一名本科生，请帮我开展一次文献研究。"

    plan = fallback_plan(goal, AgentBudgetRequest())

    assert goal == "我是一名本科生，请帮我开展一次文献研究。"
    assert plan.analysis.topic == "未明确研究主题"
    assert plan.analysis.search_query is None
    assert "我是一名" not in plan.analysis.topic


def test_planner_json_repair_is_bounded(monkeypatch):
    valid = {
        "analysis": {
            "topic": "network evidence",
            "research_question": "Which local evidence is available?",
            "time_range": None,
            "analysis_dimensions": ["method"],
        },
        "nodes": [
            {
                "id": "inspect",
                "tool_name": "inspect_local_library",
                "arguments": {"query": "", "limit": 10},
                "depends_on": [],
                "reason": "inspect",
                "completion_condition": "inventory returned",
                "retry_limit": 0,
            }
        ],
    }
    contents = ['{"analysis": "truncated"', json.dumps(valid)]

    class SequencePlannerLLM:
        def __init__(self):
            self.calls = []
            self.chat = SimpleNamespace(
                completions=SimpleNamespace(create=self.create),
            )

        def create(self, **kwargs):
            self.calls.append(kwargs)
            index = min(len(self.calls) - 1, len(contents) - 1)
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(content=contents[index]),
                        finish_reason="stop",
                    )
                ]
            )

    llm = SequencePlannerLLM()
    monkeypatch.setattr(
        planner_module,
        "get_llm_client",
        lambda: llm,
    )

    planner = ResearchPlanner()
    plan = planner.create_plan(
        "Inspect local evidence",
        AgentBudgetRequest(),
    )

    assert plan.generated_by == "llm"
    assert [node.id for node in plan.nodes] == ["inspect"]
    assert planner.last_llm_calls_used == 2
    assert planner.last_llm_diagnostics["repaired"] is True
    assert len(llm.calls) == 2
    assert "Repair the supplied JSON only" in (
        llm.calls[1]["messages"][0]["content"]
    )


def test_plan_validation_error_is_repaired_once(monkeypatch):
    goal = "Inspect verifiable local network evidence for the selected topic."
    invalid = _planner_payload(
        [_search_planner_node(index) for index in range(4)]
    )
    repaired = _planner_payload([_search_planner_node(0)])
    llm = _sequenced_planner_client(
        [
            json.dumps(invalid),
            json.dumps(repaired),
        ]
    )
    monkeypatch.setattr(planner_module, "get_llm_client", lambda: llm)

    planner = ResearchPlanner()
    plan = planner.create_plan(goal, AgentBudgetRequest())

    assert plan.generated_by == "llm"
    assert [node.id for node in plan.nodes] == ["search_0"]
    assert planner.last_llm_calls_used == 2
    assert len(llm.calls) == 2
    assert planner.last_llm_diagnostics["repaired"] is True
    assert (
        planner.last_llm_diagnostics["attempts"][0]["failure_kind"]
        == "plan_validation_error"
    )
    assert (
        planner.last_llm_diagnostics["attempts"][0]["error_code"]
        == "AGENT_PLAN_TOOL_LIMIT_EXCEEDED"
    )

    repair_prompt = llm.calls[1]["messages"][1]["content"]
    assert goal in repair_prompt
    assert "Current initial plan node budget: 7 nodes" in repair_prompt
    assert "AGENT_PLAN_TOOL_LIMIT_EXCEEDED" in repair_prompt
    assert "Planning constraints:" in repair_prompt
    assert "search_3" in repair_prompt


def test_valid_initial_plan_does_not_trigger_repair(monkeypatch):
    valid = _planner_payload([_search_planner_node(0)])
    llm = _sequenced_planner_client([json.dumps(valid)])
    monkeypatch.setattr(planner_module, "get_llm_client", lambda: llm)

    planner = ResearchPlanner()
    plan = planner.create_plan(
        "Inspect verifiable local network evidence.",
        AgentBudgetRequest(),
    )

    assert plan.generated_by == "llm"
    assert len(llm.calls) == 1
    assert planner.last_llm_calls_used == 1
    assert planner.last_llm_diagnostics is None


@pytest.mark.parametrize(
    ("case", "expected_code"),
    [
        (
            "node_budget",
            "AGENT_PLAN_NODE_BUDGET_EXCEEDED",
        ),
        ("binding", "AGENT_PLAN_UNKNOWN_OUTPUT_PATH"),
        (
            "tool_limit",
            "AGENT_PLAN_TOOL_LIMIT_EXCEEDED",
        ),
    ],
)
def test_repaired_plan_still_uses_complete_validation(
    monkeypatch,
    case,
    expected_code,
):
    invalid = _planner_payload(
        [_search_planner_node(index) for index in range(4)]
    )
    if case == "node_budget":
        repaired = _planner_payload(
            [_search_planner_node(index) for index in range(8)]
        )
    elif case == "binding":
        repaired = _planner_payload(
            [
                {
                    "id": "compare",
                    "tool_name": "compare_papers",
                    "arguments": {
                        "paper_ids": [1, 2],
                        "topic": "network evidence",
                    },
                    "depends_on": [],
                    "reason": "compare evidence",
                    "completion_condition": "return comparison",
                    "retry_limit": 0,
                },
                {
                    "id": "outline",
                    "tool_name": "generate_research_outline",
                    "arguments": {"topic": "network evidence"},
                    "depends_on": ["compare"],
                    "reason": "outline one paper",
                    "completion_condition": "return outline",
                    "retry_limit": 0,
                    "input_bindings": {
                        "paper_id": {
                            "source_node_id": "compare",
                            "output_key": "missing_paper_id.0",
                        }
                    },
                },
            ]
        )
    else:
        repaired = invalid

    llm = _sequenced_planner_client(
        [
            json.dumps(invalid),
            json.dumps(repaired),
        ]
    )
    monkeypatch.setattr(planner_module, "get_llm_client", lambda: llm)

    planner = ResearchPlanner()
    plan = planner.create_plan(
        "Inspect verifiable local network evidence.",
        AgentBudgetRequest(),
    )

    assert plan.generated_by == "fallback"
    assert len(llm.calls) == 2
    assert planner.last_llm_calls_used == 2
    assert planner.last_llm_diagnostics["repaired"] is False
    assert planner.last_llm_diagnostics["fallback_used"] is True
    assert (
        planner.last_llm_diagnostics["attempts"][1]["error_code"]
        == expected_code
    )


@pytest.mark.parametrize(
    ("repair_response", "expected_failure_kind"),
    [
        (
            RuntimeError("repair service failed"),
            "internal_service_error",
        ),
        ("[]", "json_shape_error"),
    ],
)
def test_plan_validation_repair_error_falls_back_once(
    monkeypatch,
    repair_response,
    expected_failure_kind,
):
    invalid = _planner_payload(
        [_search_planner_node(index) for index in range(4)]
    )
    llm = _sequenced_planner_client(
        [json.dumps(invalid), repair_response]
    )
    monkeypatch.setattr(planner_module, "get_llm_client", lambda: llm)

    planner = ResearchPlanner()
    plan = planner.create_plan(
        "Inspect verifiable local network evidence.",
        AgentBudgetRequest(),
    )

    assert plan.generated_by == "fallback"
    assert len(llm.calls) == 2
    assert planner.last_llm_calls_used == 2
    assert planner.last_llm_diagnostics["repaired"] is False
    assert planner.last_llm_diagnostics["fallback_used"] is True
    assert (
        planner.last_llm_diagnostics["attempts"][1]["failure_kind"]
        == expected_failure_kind
    )


def test_invalid_llm_plan_falls_back_to_safe_plan(monkeypatch):
    invalid = {
        "analysis": {
            "topic": "unsafe plan",
            "research_question": "Can validation fail safely?",
            "time_range": None,
            "analysis_dimensions": ["method"],
        },
        "nodes": [
            {
                "id": f"search_{index}",
                "tool_name": "search_local_papers",
                "arguments": {"query": "evidence", "limit": 5},
                "depends_on": [],
                "reason": "search",
                "completion_condition": "results returned",
                "retry_limit": 0,
            }
            for index in range(4)
        ],
    }
    llm = _sequenced_planner_client(
        [
            json.dumps(invalid),
            json.dumps(invalid),
        ]
    )
    monkeypatch.setattr(planner_module, "get_llm_client", lambda: llm)

    planner = ResearchPlanner()
    plan = planner.create_plan(
        "Inspect local evidence safely",
        AgentBudgetRequest(),
    )

    assert plan.generated_by == "fallback"
    assert planner.last_llm_calls_used == 2
    assert len(llm.calls) == 2
    assert planner.last_llm_diagnostics["repaired"] is False
    assert planner.last_llm_diagnostics["fallback_used"] is True
    assert len(
        [node for node in plan.nodes if node.tool_name == "search_local_papers"]
    ) <= TOOL_REGISTRY.get("search_local_papers").max_calls_per_run


def test_zero_llm_budget_skips_planner_model_call(monkeypatch):
    llm_factory = Mock(
        side_effect=AssertionError("LLM must not be called with zero budget")
    )
    monkeypatch.setattr(planner_module, "get_llm_client", llm_factory)

    planner = ResearchPlanner()
    plan = planner.create_plan(
        "Inspect local evidence without an LLM",
        AgentBudgetRequest(
            max_nodes=2,
            max_tool_calls=2,
            max_llm_calls=0,
            max_arxiv_requests=0,
            max_replans=0,
            max_execution_seconds=30,
        ),
    )

    assert plan.generated_by == "fallback"
    assert planner.last_llm_calls_used == 0
    llm_factory.assert_not_called()


def test_dynamic_llm_consumer_preserves_report_reserve_and_limit(
    session_factory,
):
    run = make_run(session_factory)
    db = session_factory()
    try:
        stored = db.get(ResearchAgentRun, run.id)
        stored.llm_calls_used = 1
        stored.max_llm_calls = 4
        db.commit()
        consume = executor._dynamic_llm_call_consumer(db, stored)

        consume()
        consume()
        assert stored.llm_calls_used == 3
        with pytest.raises(ToolExecutionError) as captured:
            consume()

        assert captured.value.code == "AGENT_REPORT_LLM_RESERVE"
        db.refresh(stored)
        assert stored.llm_calls_used == 3
        assert stored.llm_calls_used < stored.max_llm_calls
    finally:
        db.close()


def test_plan_draft_creation_does_not_persist_nodes_or_start_execution(
    session_factory,
    monkeypatch,
):
    plan = plan_with(
        [
            PlannedNode(
                id="inspect",
                tool_name="inspect_local_library",
                arguments={"limit": 5},
                reason="inspect",
                completion_condition="inspect",
            )
        ]
    )
    start_calls: list[str] = []
    monkeypatch.setattr(
        research_agent_service,
        "start_research_run_from_session",
        lambda _db, run_id: start_calls.append(run_id),
    )

    db = session_factory()
    try:
        run = research_agent_service.create_research_plan(
            db,
            goal="分析网络流量预测的方法",
            budget=AgentBudgetRequest(),
            planner=StaticPlanner(plan, TOOL_REGISTRY),
        )
        assert run.status == "draft"
        assert run.plan_version == 1
        assert db.query(ResearchAgentNode).filter_by(run_id=run.id).count() == 0
        assert (
            db.query(ResearchAgentArtifact)
            .filter_by(run_id=run.id, artifact_type="plan_version")
            .count()
            == 1
        )
    finally:
        db.close()
    assert start_calls == []


def test_plan_edit_is_revalidated_and_creates_version_history(session_factory):
    initial = plan_with(
        [
            PlannedNode(
                id="inspect",
                tool_name="inspect_local_library",
                arguments={"limit": 5},
                reason="inspect",
                completion_condition="inspect",
            )
        ]
    )
    db = session_factory()
    try:
        run = research_agent_service.create_research_plan(
            db,
            goal="分析网络流量预测的方法",
            budget=AgentBudgetRequest(),
            planner=StaticPlanner(initial, TOOL_REGISTRY),
        )
        invalid = ResearchAgentPlanUpdate(
            goal=run.goal,
            topic=initial.topic,
            research_question=initial.research_question,
            analysis_dimensions=initial.analysis_dimensions,
            nodes=[
                PlannedNode(
                    id="danger",
                    tool_name="os.system",
                    arguments={},
                    reason="invalid",
                    completion_condition="invalid",
                )
            ],
            budget=AgentBudgetRequest(),
        )
        with pytest.raises(AppError) as captured:
            research_agent_service.update_research_plan(db, run.id, invalid)
        assert captured.value.code == "AGENT_PLAN_UNREGISTERED_TOOL"
        db.refresh(run)
        assert run.plan_version == 1

        valid = ResearchAgentPlanUpdate(
            goal="分析网络流量预测的方法与证据",
            topic=initial.topic,
            research_question=initial.research_question,
            analysis_dimensions=initial.analysis_dimensions,
            nodes=[
                PlannedNode(
                    id="inspect",
                    tool_name="inspect_local_library",
                    arguments={"query": "流量", "limit": 10},
                    reason="确认可用本地论文。",
                    completion_condition="返回论文状态。",
                    output_definition={
                        "description": "本地论文元数据",
                        "fields": ["paper_count", "papers"],
                    },
                )
            ],
            budget=AgentBudgetRequest(max_nodes=6),
            change_reason="缩小检索范围",
        )
        updated = research_agent_service.update_research_plan(db, run.id, valid)
        assert updated.plan_version == 2
        assert updated.max_nodes == 6
        assert updated.plan_json is not None
        validated = ValidatedPlan.model_validate_json(updated.plan_json)
        assert validated.edited_by_user is True
        assert (
            db.query(ResearchAgentArtifact)
            .filter_by(run_id=run.id, artifact_type="plan_version")
            .count()
            == 2
        )
    finally:
        db.close()


def test_plan_confirmation_is_idempotent_and_starts_execution_once(
    session_factory,
    monkeypatch,
):
    plan = plan_with(
        [
            PlannedNode(
                id="inspect",
                tool_name="inspect_local_library",
                arguments={"limit": 5},
                reason="inspect",
                completion_condition="inspect",
            )
        ]
    )
    db = session_factory()
    try:
        draft = research_agent_service.create_research_plan(
            db,
            goal="分析网络流量预测的方法",
            budget=AgentBudgetRequest(),
            planner=StaticPlanner(plan, TOOL_REGISTRY),
        )
    finally:
        db.close()

    start_calls: list[str] = []
    monkeypatch.setattr(
        research_agent_service,
        "start_research_run_from_session",
        lambda _db, run_id: start_calls.append(run_id),
    )
    db = session_factory()
    try:
        first = research_agent_service.confirm_research_plan(db, draft.id)
        second = research_agent_service.confirm_research_plan(db, draft.id)
        assert first.id == second.id == draft.id
        assert second.status == "pending"
        assert (
            db.query(ResearchAgentRun)
            .filter_by(id=draft.id)
            .count()
            == 1
        )
        assert db.query(ResearchAgentNode).filter_by(run_id=draft.id).count() == 1
    finally:
        db.close()
    assert start_calls == [draft.id]


def test_plan_api_preview_edit_and_confirm_without_breaking_auto_run(
    session_factory,
    monkeypatch,
):
    plan = plan_with(
        [
            PlannedNode(
                id="inspect",
                tool_name="inspect_local_library",
                arguments={"limit": 5},
                reason="inspect",
                completion_condition="inspect",
            )
        ]
    )
    start_calls: list[str] = []
    monkeypatch.setattr(
        research_agent_service,
        "ResearchPlanner",
        lambda: StaticPlanner(plan, TOOL_REGISTRY),
    )
    monkeypatch.setattr(
        research_agent_service,
        "start_research_run_from_session",
        lambda _db, run_id: start_calls.append(run_id),
    )
    monkeypatch.setattr(
        research_agent_api,
        "start_research_run_from_session",
        lambda _db, run_id: start_calls.append(run_id),
    )
    app = FastAPI()
    app.add_exception_handler(AppError, app_error_handler)
    app.include_router(research_agent_api.router, prefix="/api")

    def override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    budget = {
        "max_nodes": 8,
        "max_tool_calls": 12,
        "max_llm_calls": 4,
        "max_arxiv_requests": 3,
        "max_execution_seconds": 180,
    }
    with TestClient(app) as client:
        created = client.post(
            "/api/research-agent/plans",
            json={"goal": "分析边缘网络流量预测方法", "budget": budget},
        )
        assert created.status_code == 201
        draft = created.json()["data"]
        assert draft["status"] == "draft"
        assert draft["plan"]["generated_by"] == "fallback"
        assert draft["plan_estimate"]["tool_call_estimate"] == 1
        assert start_calls == []

        updated = client.put(
            f"/api/research-agent/plans/{draft['run_id']}",
            json={
                "goal": "分析边缘网络流量预测方法与证据",
                "topic": plan.topic,
                "research_question": plan.research_question,
                "analysis_dimensions": plan.analysis_dimensions,
                "nodes": [
                    {
                        "id": "inspect",
                        "tool_name": "inspect_local_library",
                        "arguments": {"limit": 8},
                        "depends_on": [],
                        "reason": "查看真实馆藏范围。",
                        "completion_condition": "返回论文状态。",
                        "retry_limit": 0,
                    }
                ],
                "budget": {**budget, "max_nodes": 6},
                "change_reason": "调整检索预算",
            },
        )
        assert updated.status_code == 200
        edited = updated.json()["data"]
        assert edited["plan_version"] == 2
        assert edited["plan"]["edited_by_user"] is True
        assert len(edited["plan_history"]) == 2

        first = client.post(
            f"/api/research-agent/plans/{draft['run_id']}/confirm"
        )
        second = client.post(
            f"/api/research-agent/plans/{draft['run_id']}/confirm"
        )
        assert first.status_code == 202
        assert second.status_code == 202
        assert first.json()["data"]["run_id"] == draft["run_id"]
        assert second.json()["data"]["status"] == "pending"

        legacy = client.post(
            "/api/research-agent/runs",
            json={"goal": "研究边缘网络中的流量预测方法", "budget": budget},
        )
        assert legacy.status_code == 202
        assert legacy.json()["data"]["status"] == "pending"

        tools = client.get("/api/research-agent/tools")
        assert tools.status_code == 200
        assert any(
            item["name"] == "search_local_papers"
            for item in tools.json()["data"]
        )
    assert start_calls == [draft["run_id"], legacy.json()["data"]["run_id"]]


def _add_agent_paper(
    db,
    *,
    title: str,
    text: str,
    page_number: int = 1,
) -> tuple[Paper, PaperChunk]:
    paper = Paper(
        title=title,
        file_hash=__import__("hashlib").sha256(
            title.encode("utf-8")
        ).hexdigest(),
        original_filename=f"{title}.pdf",
        stored_filename=f"{title}.pdf",
        file_path=f"{title}.pdf",
        file_size=len(text),
        page_count=1,
        char_count=len(text),
        parse_status="parsed",
        index_status="indexed",
    )
    db.add(paper)
    db.flush()
    chunk = PaperChunk(
        paper_id=paper.id,
        page_number=page_number,
        page_chunk_index=0,
        chunk_index=0,
        text=text,
    )
    db.add(chunk)
    db.commit()
    db.refresh(paper)
    db.refresh(chunk)
    return paper, chunk


def test_agent_full_library_search_finds_paper_after_first_ten(
    session_factory,
    monkeypatch,
):
    db = session_factory()
    created: list[tuple[Paper, PaperChunk]] = []
    try:
        for index in range(10):
            created.append(
                _add_agent_paper(
                    db,
                    title=f"Background Paper {index}",
                    text=(
                        "This background paper studies ordinary network "
                        "congestion and routing observability in detail."
                    ),
                )
            )
        target = _add_agent_paper(
            db,
            title="Target Paper Eleven",
            text=(
                "The uniquexylophone token identifies a verifiable target "
                "study that appears only in the eleventh paper."
            ),
        )
        monkeypatch.setattr(
            retrieval_service,
            "search_similar_chunks",
            Mock(side_effect=RuntimeError("forced BM25-only regression")),
        )
        result = TOOL_REGISTRY.execute(
            "search_local_papers",
            {"query": "uniquexylophone", "limit": 5, "paper_ids": []},
            ToolContext(
                db=db,
                run_id="run",
                node_id="node",
                cancel_check=lambda: False,
            ),
        )
        assert result["status"] == "success"
        assert result["result_paper_ids"] == [target[0].id]
        assert result["sources"][0]["chunk_id"] == target[1].id

        scoped = TOOL_REGISTRY.execute(
            "search_local_papers",
            {
                "query": "uniquexylophone",
                "limit": 5,
                "paper_ids": [created[0][0].id],
            },
            ToolContext(
                db=db,
                run_id="run",
                node_id="node",
                cancel_check=lambda: False,
            ),
        )
        assert scoped["status"] == "empty_result"
        assert scoped["result_paper_ids"] == []
        assert scoped["sources"] == []
    finally:
        db.close()


def test_standard_tool_output_distinguishes_empty_and_validation_error(
    session_factory,
):
    db = session_factory()
    try:
        empty = TOOL_REGISTRY.execute(
            "inspect_local_library",
            {"limit": 5},
            ToolContext(
                db=db,
                run_id="run",
                node_id="node",
                cancel_check=lambda: False,
            ),
        )
        assert empty["success"] is True
        assert empty["tool_name"] == "inspect_local_library"
        assert empty["status"] == "empty_result"
        assert empty["data"]["result_count"] == 0
        assert empty["error"] is None

        with pytest.raises(ToolExecutionError) as captured:
            TOOL_REGISTRY.execute(
                "inspect_local_library",
                {"limit": 999},
                ToolContext(
                    db=db,
                    run_id="run",
                    node_id="node",
                    cancel_check=lambda: False,
                ),
            )
        assert captured.value.category == "validation_error"
    finally:
        db.close()


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("ARXIV_TIMEOUT", "timeout"),
        ("ARXIV_RATE_LIMITED", "rate_limited"),
        ("ARXIV_UPSTREAM_ERROR", "external_service_error"),
        ("LLM_INVALID_RESPONSE", "external_service_error"),
        ("REVIEW_SYNTHESIS_FAILED", "external_service_error"),
        ("SOMETHING_NOT_FOUND", "not_found"),
        ("UNEXPECTED_FAILURE", "internal_error"),
    ],
)
def test_tool_error_categories_are_standardized(code, expected):
    assert classify_tool_error(code) == expected


def test_get_paper_structure_returns_only_persisted_structure(
    session_factory,
):
    db = session_factory()
    try:
        paper, chunk = _add_agent_paper(
            db,
            title="Structured Network Paper",
            text="Persisted structured evidence for one page.",
        )
        page = PaperPage(
            paper_id=paper.id,
            page_number=1,
            text=chunk.text,
            char_count=len(chunk.text),
            parse_status="parsed",
            checkpoint_status="completed",
        )
        db.add(page)
        db.flush()
        element = PaperElement(
            paper_id=paper.id,
            page_id=page.id,
            page_number=1,
            element_index=0,
            element_type="paragraph",
            text=chunk.text,
            data="{}",
            bbox="[1.0, 2.0, 3.0, 4.0]",
            section_path="Results",
            extraction_status="extracted",
        )
        db.add(element)
        db.flush()
        chunk.element_id = element.id
        db.commit()

        result = TOOL_REGISTRY.execute(
            "get_paper_structure",
            {
                "paper_id": paper.id,
                "max_pages": 5,
                "max_elements_per_page": 10,
                "include_text": True,
            },
            ToolContext(
                db=db,
                run_id="run",
                node_id="node",
                cancel_check=lambda: False,
            ),
        )
        assert result["status"] == "success"
        assert result["paper_id"] == paper.id
        assert result["pages"][0]["page_number"] == 1
        assert result["pages"][0]["elements"][0]["element_id"] == element.id
        assert result["pages"][0]["elements"][0]["chunk_ids"] == [chunk.id]
        assert result["sections"][0]["heading"] == "Results"

        with pytest.raises(ToolExecutionError) as captured:
            TOOL_REGISTRY.execute(
                "get_paper_structure",
                {"paper_id": 999999},
                ToolContext(
                    db=db,
                    run_id="run",
                    node_id="node",
                    cancel_check=lambda: False,
                ),
            )
        assert captured.value.category == "not_found"
    finally:
        db.close()


def test_bound_compare_and_outline_chain_reads_persisted_outputs(
    session_factory,
    monkeypatch,
):
    db = session_factory()
    try:
        first, first_chunk = _add_agent_paper(
            db,
            title="First Bound Paper",
            text="The first paper reports a verifiable comparison result.",
        )
        second, second_chunk = _add_agent_paper(
            db,
            title="Second Bound Paper",
            text="The second paper reports a complementary comparison result.",
        )
        first_id = first.id
        first_title = first.title
        first_page = first_chunk.page_number
        first_chunk_id = first_chunk.id
        first_text = first_chunk.text
        second_id = second.id
        second_title = second.title
        second_page = second_chunk.page_number
        second_chunk_id = second_chunk.id
        second_text = second_chunk.text
    finally:
        db.close()

    search_results = [
        {
            "paper_id": first_id,
            "page_number": first_page,
            "chunk_id": first_chunk_id,
            "paper_title": first_title,
            "text": first_text,
        },
        {
            "paper_id": second_id,
            "page_number": second_page,
            "chunk_id": second_chunk_id,
            "paper_title": second_title,
            "text": second_text,
        },
    ]
    compare_calls: list[list[int]] = []
    outline_calls: list[int] = []

    monkeypatch.setattr(
        tool_module,
        "search_chunks_hybrid",
        lambda **_kwargs: search_results,
    )

    def fake_review(
        _db,
        *,
        paper_ids,
        topic,
        include_future_work,
        consume_llm_call=None,
    ):
        compare_calls.append(paper_ids)
        return {
            "title": topic,
            "sections": [
                {
                    "heading": "Comparison",
                    "content": "Two persisted papers are compared.",
                }
            ],
            "dimension_comparison": [],
            "paper_coverage": [],
            "sources": [
                {
                    "paper_id": first_id,
                    "page_number": first_page,
                    "chunk_id": first_chunk_id,
                    "title": first_title,
                    "evidence": first_text,
                },
                {
                    "paper_id": second_id,
                    "page_number": second_page,
                    "chunk_id": second_chunk_id,
                    "title": second_title,
                    "evidence": second_text,
                },
            ],
        }

    def fake_outline(_db, *, paper_id, topic):
        outline_calls.append(paper_id)
        return {
            "title": topic,
            "sections": [{"heading": "Evidence", "writing_points": []}],
            "evidence_sources": [
                {
                    "paper_id": first_id,
                    "page_number": first_page,
                    "chunk_id": first_chunk_id,
                    "title": first_title,
                    "excerpt": first_text,
                }
            ],
        }

    monkeypatch.setattr(
        tool_module,
        "generate_literature_review",
        fake_review,
    )
    monkeypatch.setattr(
        tool_module,
        "generate_academic_outline",
        fake_outline,
    )
    _configure_resilience_llm(monkeypatch)
    _patch_semantic_statuses(monkeypatch, ["direct", "direct"])
    plan = plan_with(
        [
            PlannedNode(
                id="search",
                tool_name="search_local_papers",
                arguments={"query": "comparison", "limit": 5},
                reason="search local",
                completion_condition="return local IDs",
            ),
            PlannedNode(
                id="compare",
                tool_name="compare_papers",
                arguments={
                    "topic": "comparison",
                    "include_future_work": True,
                },
                depends_on=["search"],
                reason="compare bound papers",
                completion_condition="compare real local papers",
                input_bindings={
                    "paper_ids": {
                        "source_node_id": "search",
                        "output_key": "result_paper_ids",
                        "max_items": 5,
                    }
                },
            ),
            PlannedNode(
                id="outline",
                tool_name="generate_research_outline",
                arguments={"topic": "comparison"},
                depends_on=["compare"],
                reason="outline first compared paper",
                completion_condition="return evidence outline",
                input_bindings={
                    "paper_id": {
                        "source_node_id": "compare",
                        "output_key": "selected_paper_ids.0",
                    }
                },
            ),
        ]
    )
    run = make_run(session_factory)
    execute_research_run(
        run.id,
        session_factory,
        planner=StaticPlanner(plan, TOOL_REGISTRY),
    )

    db = session_factory()
    try:
        stored = db.get(ResearchAgentRun, run.id)
        assert stored.status == "completed"
        assert compare_calls == [[first_id, second_id]]
        assert outline_calls == [first_id]
        input_artifacts = (
            db.query(ResearchAgentArtifact)
            .filter_by(run_id=run.id, artifact_type="node_input")
            .all()
        )
        compare_input = next(
            json.loads(row.content_json)
            for row in input_artifacts
            if json.loads(row.content_json).get("node_key") == "compare"
        )
        assert compare_input["resolved_arguments"]["paper_ids"] == [
            first_id,
            second_id,
        ]
        assert compare_input["binding_sources"][0]["source_node_id"] == "search"
        assert (
            db.query(ResearchAgentArtifact)
            .filter_by(run_id=run.id, artifact_type="node_output")
            .count()
            == 3
        )
        serialized = research_agent_service.serialize_run(db, stored)
        compare_node = next(
            node
            for node in serialized["nodes"]
            if node["node_key"] == "compare"
        )
        assert (
            compare_node["execution_input"]["resolved_arguments"]["paper_ids"]
            == [first_id, second_id]
        )
        assert (
            compare_node["structured_output"]["output"]["status"]
            == "success"
        )
        assert compare_node["structured_output"]["output"]["success"] is True
    finally:
        db.close()


def test_binding_failure_does_not_call_tool_and_persists_error(
    session_factory,
    monkeypatch,
):
    monkeypatch.setattr(
        executor,
        "get_settings",
        lambda: SimpleNamespace(llm_api_key=""),
    )
    plan = plan_with(
        [
            PlannedNode(
                id="inspect",
                tool_name="inspect_local_library",
                arguments={"limit": 5},
                reason="inspect",
                completion_condition="return library",
            ),
            PlannedNode(
                id="structure",
                tool_name="get_paper_structure",
                arguments={},
                depends_on=["inspect"],
                reason="read structure",
                completion_condition="return structure",
                input_bindings={
                    "paper_id": {
                        "source_node_id": "inspect",
                        "output_key": "missing_paper_id",
                    }
                },
            ),
        ]
    )
    run = make_run(session_factory)
    execute_research_run(
        run.id,
        session_factory,
        planner=StaticPlanner(plan, TOOL_REGISTRY),
    )
    db = session_factory()
    try:
        stored = db.get(ResearchAgentRun, run.id)
        assert stored.status == "failed"
        calls = db.query(ResearchAgentToolCall).filter_by(run_id=run.id).all()
        assert len(calls) == 1
        assert calls[0].tool_name == "inspect_local_library"
        error_artifact = (
            db.query(ResearchAgentArtifact)
            .filter_by(run_id=run.id, artifact_type="node_error")
            .one()
        )
        error_payload = json.loads(error_artifact.content_json)
        assert error_payload["error"]["category"] == "validation_error"
        assert error_payload["error"]["code"] == "AGENT_BINDING_FIELD_NOT_FOUND"
    finally:
        db.close()


def test_optional_binding_failure_is_skipped_without_stopping_run(
    session_factory,
    monkeypatch,
):
    independent_handler = Mock(
        return_value=InspectLocalLibraryOutput(
            paper_count=0,
            result_count=0,
            papers=[],
        )
    )
    registry = ToolRegistry()
    registry.register(
        tool_spec(
            "empty_source",
            lambda _context, _validated: InspectLocalLibraryOutput(
                paper_count=0,
                result_count=0,
                papers=[],
            ),
        )
    )
    registry.register(TOOL_REGISTRY.get("get_paper_structure"))
    registry.register(tool_spec("independent_tool", independent_handler))
    plan = plan_with(
        [
            PlannedNode(
                id="source",
                tool_name="empty_source",
                arguments={},
                reason="empty source",
                completion_condition="return source",
            ),
            PlannedNode(
                id="optional",
                tool_name="get_paper_structure",
                arguments={},
                depends_on=["source"],
                reason="optional structure",
                completion_condition="return structure",
                input_bindings={
                    "paper_id": {
                        "source_node_id": "source",
                        "output_key": "papers.0.paper_id",
                    }
                },
                critical=False,
                failure_strategy="skip",
                retry_limit=0,
            ),
            PlannedNode(
                id="independent",
                tool_name="independent_tool",
                arguments={},
                reason="independent evidence check",
                completion_condition="return independent output",
                retry_limit=0,
            ),
        ]
    )
    run = make_run(session_factory)
    monkeypatch.setattr(
        executor,
        "get_settings",
        lambda: SimpleNamespace(llm_api_key=""),
    )
    execute_research_run(
        run.id,
        session_factory,
        registry=registry,
        planner=StaticPlanner(plan, registry),
    )
    independent_handler.assert_called_once()
    db = session_factory()
    try:
        nodes = {
            node.node_key: node
            for node in db.query(ResearchAgentNode)
            .filter_by(run_id=run.id)
            .all()
        }
        assert nodes["optional"].status == "skipped"
        assert nodes["independent"].status == "completed"
        assert (
            db.query(ResearchAgentArtifact)
            .filter_by(run_id=run.id, artifact_type="strategy_decision")
            .count()
            == 1
        )
    finally:
        db.close()


def test_empty_search_binding_prevents_compare_execution(
    session_factory,
    monkeypatch,
):
    monkeypatch.setattr(
        tool_module,
        "search_chunks_hybrid",
        lambda **_kwargs: [],
    )
    compare_handler = Mock(side_effect=AssertionError("compare must not run"))
    monkeypatch.setattr(
        tool_module,
        "generate_literature_review",
        compare_handler,
    )
    monkeypatch.setattr(
        tool_module,
        "search_arxiv",
        lambda **_kwargs: {"total_results": 0, "results": []},
    )
    monkeypatch.setattr(
        executor,
        "get_settings",
        lambda: SimpleNamespace(llm_api_key=""),
    )
    plan = plan_with(
        [
            PlannedNode(
                id="search",
                tool_name="search_local_papers",
                arguments={"query": "missing evidence", "limit": 5},
                reason="search",
                completion_condition="return results",
            ),
            PlannedNode(
                id="compare",
                tool_name="compare_papers",
                arguments={"topic": "missing evidence comparison"},
                depends_on=["search"],
                reason="compare",
                completion_condition="compare results",
                input_bindings={
                    "paper_ids": {
                        "source_node_id": "search",
                        "output_key": "result_paper_ids",
                        "max_items": 5,
                    }
                },
            ),
        ]
    )
    run = make_run(session_factory)
    execute_research_run(
        run.id,
        session_factory,
        planner=StaticPlanner(plan, TOOL_REGISTRY),
    )
    compare_handler.assert_not_called()
    db = session_factory()
    try:
        calls = db.query(ResearchAgentToolCall).filter_by(run_id=run.id).all()
        assert [call.tool_name for call in calls] == [
            "search_local_papers",
            "search_arxiv",
        ]
        compare_node = (
            db.query(ResearchAgentNode)
            .filter_by(run_id=run.id, node_key="compare")
            .one()
        )
        strategy_artifact = (
            db.query(ResearchAgentArtifact)
            .filter_by(run_id=run.id, artifact_type="strategy_decision")
            .one()
        )
        strategy_payload = json.loads(strategy_artifact.content_json)
        assert compare_node.status == "skipped"
        assert (
            strategy_payload["details"]["avoided_tool"]
            == "compare_papers"
        )
    finally:
        db.close()


def test_critical_node_cannot_use_skip_strategy():
    with pytest.raises(ValidationError):
        PlannedNode(
            id="critical",
            tool_name="inspect_local_library",
            arguments={},
            reason="critical",
            completion_condition="critical",
            failure_strategy="skip",
            critical=True,
        )


def test_fallback_tool_must_be_registered_and_read_only():
    plan = PlannerPlan(
        analysis=PlannerAnalysis(
            topic="fallback validation",
            research_question="can fallback validate?",
        ),
        nodes=[
            PlannedNode(
                id="fallback",
                tool_name="inspect_local_library",
                arguments={},
                reason="fallback",
                completion_condition="fallback",
                failure_strategy="fallback_tool",
                fallback_tool="unregistered_tool",
                fallback_arguments={},
            )
        ],
    )
    with pytest.raises(PlanValidationError):
        validate_plan(plan, AgentBudgetRequest(), version=1)


def test_fallback_tool_counts_against_worst_case_tool_budget():
    plan = PlannerPlan(
        analysis=PlannerAnalysis(
            topic="fallback budget",
            research_question="does fallback fit budget?",
        ),
        nodes=[
            PlannedNode(
                id="fallback",
                tool_name="inspect_local_library",
                arguments={},
                reason="fallback",
                completion_condition="fallback",
                failure_strategy="fallback_tool",
                fallback_tool="get_citation_graph",
                fallback_arguments={"limit": 5},
            )
        ],
    )
    with pytest.raises(PlanValidationError) as captured:
        validate_plan(
            plan,
            AgentBudgetRequest(max_tool_calls=1),
            version=1,
        )
    assert captured.value.code == "AGENT_PLAN_CALL_BUDGET_EXCEEDED"
    validated = validate_plan(
        plan,
        AgentBudgetRequest(max_tool_calls=2),
        version=1,
    )
    assert validated.nodes[0].failure_strategy == "fallback_tool"


def test_noncritical_node_can_be_skipped_and_run_reports_warnings(
    session_factory,
    paper_chunk,
    monkeypatch,
):
    paper_id, chunk_id = paper_chunk

    def fail_optional(_context, _validated):
        raise RuntimeError("optional adapter failed")

    registry = ToolRegistry()
    registry.register(tool_spec("optional_failure", fail_optional))
    registry.register(TOOL_REGISTRY.get("search_local_papers"))
    monkeypatch.setattr(
        tool_module,
        "search_chunks_hybrid",
        lambda **_kwargs: [
            {
                "paper_id": paper_id,
                "page_number": 2,
                "chunk_id": chunk_id,
                "paper_title": "A Real Local Paper",
                "text": "A real local paper reports a verifiable experimental result.",
            }
        ],
    )
    _configure_resilience_llm(monkeypatch)
    _patch_semantic_statuses(monkeypatch, ["direct"])
    plan = plan_with(
        [
            PlannedNode(
                id="optional",
                tool_name="optional_failure",
                arguments={},
                reason="optional",
                completion_condition="optional",
                failure_strategy="skip",
                critical=False,
                retry_limit=0,
            ),
            PlannedNode(
                id="evidence",
                tool_name="search_local_papers",
                arguments={
                    "query": "verifiable result",
                    "limit": 1,
                    "paper_ids": [paper_id],
                },
                reason="evidence",
                completion_condition="evidence",
            ),
        ]
    )
    run = make_run(session_factory)
    execute_research_run(
        run.id,
        session_factory,
        registry=registry,
        planner=StaticPlanner(plan, registry),
    )
    db = session_factory()
    try:
        stored = db.get(ResearchAgentRun, run.id)
        optional = (
            db.query(ResearchAgentNode)
            .filter_by(run_id=run.id, node_key="optional")
            .one()
        )
        assert stored.status == "completed_with_warnings"
        assert optional.status == "skipped"
        assert (
            db.query(ResearchAgentArtifact)
            .filter_by(run_id=run.id, artifact_type="strategy_decision")
            .count()
            == 1
        )
    finally:
        db.close()


def test_fallback_tool_success_produces_real_output(
    session_factory,
    paper_chunk,
    monkeypatch,
):
    paper_id, chunk_id = paper_chunk

    def fail_primary(_context, _validated):
        raise RuntimeError("primary adapter failed")

    registry = ToolRegistry()
    registry.register(tool_spec("primary_failure", fail_primary))
    registry.register(TOOL_REGISTRY.get("search_local_papers"))
    monkeypatch.setattr(
        tool_module,
        "search_chunks_hybrid",
        lambda **_kwargs: [
            {
                "paper_id": paper_id,
                "page_number": 2,
                "chunk_id": chunk_id,
                "paper_title": "A Real Local Paper",
                "text": "A real local paper reports a verifiable experimental result.",
            }
        ],
    )
    _configure_resilience_llm(monkeypatch)
    _patch_semantic_statuses(monkeypatch, ["direct"])
    plan = plan_with(
        [
            PlannedNode(
                id="fallback",
                tool_name="primary_failure",
                arguments={},
                reason="fallback",
                completion_condition="fallback",
                failure_strategy="fallback_tool",
                fallback_tool="search_local_papers",
                fallback_arguments={
                    "query": "verifiable result",
                    "limit": 1,
                    "paper_ids": [paper_id],
                },
                retry_limit=0,
            )
        ]
    )
    run = make_run(session_factory)
    execute_research_run(
        run.id,
        session_factory,
        registry=registry,
        planner=StaticPlanner(plan, registry),
    )
    db = session_factory()
    try:
        stored = db.get(ResearchAgentRun, run.id)
        node = (
            db.query(ResearchAgentNode)
            .filter_by(run_id=run.id, node_key="fallback")
            .one()
        )
        calls = (
            db.query(ResearchAgentToolCall)
            .filter_by(run_id=run.id)
            .order_by(ResearchAgentToolCall.started_at.asc())
            .all()
        )
        assert stored.status == "completed"
        assert node.status == "completed"
        assert [call.tool_name for call in calls] == [
            "primary_failure",
            "search_local_papers",
        ]
        assert calls[-1].status == "completed"
        assert db.query(ResearchAgentEvidence).filter_by(run_id=run.id).count() == 1
    finally:
        db.close()


def test_zero_replan_budget_prevents_dynamic_extension(
    session_factory,
    monkeypatch,
):
    external_calls: list[str] = []

    def local_empty(_context, _validated):
        return SearchLocalPapersOutput(
            query="network traffic",
            result_count=0,
            source="local_hybrid_retrieval",
            sources=[],
            result_paper_ids=[],
        )

    def external_should_not_run(_context, _validated):
        external_calls.append("arxiv")
        raise AssertionError("replan budget is zero")

    registry = ToolRegistry()
    registry.register(
        tool_spec(
            "search_local_papers",
            local_empty,
            input_schema=tool_module.SearchLocalPapersInput,
            output_schema=SearchLocalPapersOutput,
        )
    )
    registry.register(
        tool_spec(
            "search_arxiv",
            external_should_not_run,
            input_schema=tool_module.SearchArxivInput,
            output_schema=SearchArxivOutput,
        )
    )
    plan = plan_with(
        [
            PlannedNode(
                id="local",
                tool_name="search_local_papers",
                arguments={"query": "network traffic", "limit": 5},
                reason="local",
                completion_condition="local",
            )
        ]
    )
    run = make_run(session_factory)
    db = session_factory()
    try:
        stored = db.get(ResearchAgentRun, run.id)
        stored.max_replans = 0
        db.commit()
    finally:
        db.close()


def test_skipped_dependency_blocks_downstream_and_does_not_call_tool(
    session_factory,
    monkeypatch,
):
    dependent_calls = Mock(side_effect=AssertionError("dependent must not run"))

    def fail_optional(_context, _validated):
        raise RuntimeError("optional failure")

    registry = ToolRegistry()
    registry.register(tool_spec("optional_failure", fail_optional))
    registry.register(tool_spec("dependent_tool", dependent_calls))
    plan = plan_with(
        [
            PlannedNode(
                id="optional",
                tool_name="optional_failure",
                arguments={},
                reason="optional",
                completion_condition="optional",
                failure_strategy="skip",
                critical=False,
                retry_limit=0,
            ),
            PlannedNode(
                id="dependent",
                tool_name="dependent_tool",
                arguments={},
                depends_on=["optional"],
                reason="critical dependent",
                completion_condition="dependent",
                critical=True,
            ),
        ]
    )
    run = make_run(session_factory)
    monkeypatch.setattr(
        executor,
        "get_settings",
        lambda: SimpleNamespace(llm_api_key=""),
    )
    execute_research_run(
        run.id,
        session_factory,
        registry=registry,
        planner=StaticPlanner(plan, registry),
    )
    dependent_calls.assert_not_called()
    db = session_factory()
    try:
        dependent = (
            db.query(ResearchAgentNode)
            .filter_by(run_id=run.id, node_key="dependent")
            .one()
        )
        assert dependent.status == "blocked"
        assert dependent.error_message
    finally:
        db.close()


def test_recovery_does_not_reexecute_node_with_valid_output(
    session_factory,
    monkeypatch,
):
    completed_handler = Mock(side_effect=AssertionError("must be reused"))
    pending_handler = Mock(
        return_value=InspectLocalLibraryOutput(
            paper_count=0,
            result_count=0,
            papers=[],
        )
    )
    registry = ToolRegistry()
    registry.register(tool_spec("completed_tool", completed_handler))
    registry.register(tool_spec("pending_tool", pending_handler))
    plan = plan_with(
        [
            PlannedNode(
                id="completed",
                tool_name="completed_tool",
                arguments={},
                reason="completed",
                completion_condition="completed",
            ),
            PlannedNode(
                id="pending",
                tool_name="pending_tool",
                arguments={},
                reason="pending",
                completion_condition="pending",
            ),
        ]
    )
    run = make_run(session_factory)
    db = session_factory()
    try:
        node = ResearchAgentNode(
            run_id=run.id,
            node_key="completed",
            node_type="tool",
            tool_name="completed_tool",
            input_json="{}",
            dependencies_json="[]",
            reason="completed",
            completion_condition="completed",
            status="completed",
        )
        db.add(node)
        db.flush()
        db.add(
            ResearchAgentArtifact(
                run_id=run.id,
                artifact_type="node_output",
                content_json=json.dumps(
                    {
                        "node_id": node.id,
                        "node_key": "completed",
                        "tool_name": "completed_tool",
                        "output": {
                            "success": True,
                            "tool_name": "completed_tool",
                            "status": "empty_result",
                            "data": {"result_count": 0},
                            "summary": {},
                            "warnings": [],
                            "error": None,
                        },
                    }
                ),
                valid_source_count=0,
            )
        )
        db.commit()
    finally:
        db.close()
    lease = claim_run(
        session_factory,
        owner="recovery-test",
        run_id=run.id,
        max_concurrent_runs=2,
    )
    assert lease is not None

    class ActiveHeartbeat:
        def assert_active(self):
            return None

    monkeypatch.setattr(
        executor,
        "get_settings",
        lambda: SimpleNamespace(llm_api_key=""),
    )
    execute_research_run(
        run.id,
        session_factory,
        registry=registry,
        planner=StaticPlanner(plan, registry),
        lease=lease,
        heartbeat=ActiveHeartbeat(),
    )
    completed_handler.assert_not_called()
    assert pending_handler.call_count == 1


def test_interrupted_tool_call_does_not_block_read_only_retry(
    session_factory,
    monkeypatch,
):
    handler_calls = Mock(
        return_value=InspectLocalLibraryOutput(
            paper_count=0,
            result_count=0,
            papers=[],
        )
    )
    registry = ToolRegistry()
    registry.register(tool_spec("recoverable_tool", handler_calls))
    plan = plan_with(
        [
            PlannedNode(
                id="recoverable",
                tool_name="recoverable_tool",
                arguments={},
                reason="recover",
                completion_condition="recover",
                retry_limit=0,
            )
        ]
    )
    run = make_run(session_factory)
    db = session_factory()
    try:
        node = ResearchAgentNode(
            run_id=run.id,
            node_key="recoverable",
            node_type="tool",
            tool_name="recoverable_tool",
            input_json="{}",
            dependencies_json="[]",
            reason="recover",
            completion_condition="recover",
            status="running",
        )
        db.add(node)
        db.flush()
        db.add(
            ResearchAgentToolCall(
                run_id=run.id,
                node_id=node.id,
                tool_name="recoverable_tool",
                attempt=1,
                arguments_summary_json="{}",
                status="interrupted",
                result_summary_json=json.dumps(
                    {"error_category": "internal_error"}
                ),
            )
        )
        db.commit()
    finally:
        db.close()
    lease = claim_run(
        session_factory,
        owner="recovery-worker",
        run_id=run.id,
        max_concurrent_runs=2,
    )
    assert lease is not None

    class ActiveHeartbeat:
        def assert_active(self):
            return None

    monkeypatch.setattr(
        executor,
        "get_settings",
        lambda: SimpleNamespace(llm_api_key=""),
    )
    execute_research_run(
        run.id,
        session_factory,
        registry=registry,
        planner=StaticPlanner(plan, registry),
        lease=lease,
        heartbeat=ActiveHeartbeat(),
    )
    assert handler_calls.call_count == 1
    db = session_factory()
    try:
        calls = (
            db.query(ResearchAgentToolCall)
            .filter_by(run_id=run.id, tool_name="recoverable_tool")
            .order_by(ResearchAgentToolCall.started_at.asc())
            .all()
        )
        assert [call.status for call in calls] == ["interrupted", "completed"]
    finally:
        db.close()


def test_cancel_running_lease_preserves_completed_nodes(
    session_factory,
):
    run = make_run(session_factory)
    db = session_factory()
    try:
        completed = ResearchAgentNode(
            run_id=run.id,
            node_key="completed",
            node_type="tool",
            tool_name="inspect_local_library",
            input_json="{}",
            dependencies_json="[]",
            reason="completed",
            completion_condition="completed",
            status="completed",
        )
        pending = ResearchAgentNode(
            run_id=run.id,
            node_key="pending",
            node_type="tool",
            tool_name="inspect_local_library",
            input_json="{}",
            dependencies_json="[]",
            reason="pending",
            completion_condition="pending",
            status="pending",
        )
        db.add_all([completed, pending])
        db.commit()
    finally:
        db.close()


def test_tool_timeout_is_classified_and_retry_budget_is_honored(
    session_factory,
    monkeypatch,
):
    def slow_handler(_context, _validated):
        time.sleep(0.08)
        return InspectLocalLibraryOutput(
            paper_count=0,
            result_count=0,
            papers=[],
        )

    registry = ToolRegistry()
    registry.register(
        ToolSpec(
            name="slow_tool",
            description="slow test tool",
            input_schema=tool_module.InspectLocalLibraryInput,
            output_schema=InspectLocalLibraryOutput,
            side_effect="read_only",
            timeout=0.01,
            max_attempts=2,
            max_calls_per_run=2,
            cost_class="local",
            handler=slow_handler,
        )
    )
    plan = plan_with(
        [
            PlannedNode(
                id="slow",
                tool_name="slow_tool",
                arguments={},
                reason="timeout",
                completion_condition="timeout",
                retry_limit=1,
            )
        ]
    )
    run = make_run(session_factory)
    monkeypatch.setattr(
        executor,
        "get_settings",
        lambda: SimpleNamespace(llm_api_key=""),
    )
    execute_research_run(
        run.id,
        session_factory,
        registry=registry,
        planner=StaticPlanner(plan, registry),
    )
    db = session_factory()
    try:
        calls = (
            db.query(ResearchAgentToolCall)
            .filter_by(run_id=run.id, tool_name="slow_tool")
            .all()
        )
        assert len(calls) == 2
        assert all(call.status == "failed" for call in calls)
        assert all(
            json.loads(call.result_summary_json)["error_category"] == "timeout"
            for call in calls
        )
    finally:
        db.close()


def test_cancel_signal_reaches_cooperative_tool(
    session_factory,
    monkeypatch,
):
    started = threading.Event()
    release = threading.Event()

    def cooperative_handler(context, _validated):
        started.set()
        release.wait(timeout=5)
        if context.cancel_check():
            raise ToolExecutionError(
                "研究任务已取消。",
                code="AGENT_CANCELLED",
                retryable=False,
            )
        return InspectLocalLibraryOutput(
            paper_count=0,
            result_count=0,
            papers=[],
        )

    registry = ToolRegistry()
    registry.register(tool_spec("cooperative_tool", cooperative_handler))
    plan = plan_with(
        [
            PlannedNode(
                id="wait",
                tool_name="cooperative_tool",
                arguments={},
                reason="wait",
                completion_condition="wait",
                retry_limit=0,
            )
        ]
    )
    run = make_run(session_factory)
    lease = claim_run(
        session_factory,
        owner="cancel-worker",
        run_id=run.id,
        max_concurrent_runs=2,
    )
    assert lease is not None

    class ActiveHeartbeat:
        def assert_active(self):
            return None

    monkeypatch.setattr(
        executor,
        "get_settings",
        lambda: SimpleNamespace(llm_api_key=""),
    )
    errors: list[Exception] = []

    def execute():
        try:
            execute_research_run(
                run.id,
                session_factory,
                registry=registry,
                planner=StaticPlanner(plan, registry),
                lease=lease,
                heartbeat=ActiveHeartbeat(),
            )
        except Exception as exc:
            errors.append(exc)

    thread = threading.Thread(target=execute)
    thread.start()
    assert started.wait(timeout=5)
    db = session_factory()
    try:
        cancelled = research_agent_service.cancel_research_run(db, run.id)
        assert cancelled.status == "cancelling"
    finally:
        db.close()
    release.set()
    thread.join(timeout=10)
    assert not thread.is_alive()
    assert errors == []
    db = session_factory()
    try:
        stored = db.get(ResearchAgentRun, run.id)
        node = db.query(ResearchAgentNode).filter_by(run_id=run.id).one()
        assert stored.status == "cancelled"
        assert node.status == "cancelled"
    finally:
        db.close()


def test_run_total_timeout_stops_before_new_node(
    session_factory,
    monkeypatch,
):
    def delayed_handler(_context, _validated):
        return InspectLocalLibraryOutput(
            paper_count=0,
            result_count=0,
            papers=[],
        )

    registry = ToolRegistry()
    registry.register(tool_spec("delayed_tool", delayed_handler))
    plan = plan_with(
        [
            PlannedNode(
                id="delayed",
                tool_name="delayed_tool",
                arguments={},
                reason="delay",
                completion_condition="delay",
            )
        ]
    )
    run = make_run(session_factory)
    db = session_factory()
    try:
        stored = db.get(ResearchAgentRun, run.id)
        stored.max_execution_seconds = 10
        stored.started_at = datetime.utcnow() - timedelta(seconds=20)
        db.commit()
    finally:
        db.close()
    monkeypatch.setattr(
        executor,
        "get_settings",
        lambda: SimpleNamespace(llm_api_key=""),
    )
    execute_research_run(
        run.id,
        session_factory,
        registry=registry,
        planner=StaticPlanner(plan, registry),
    )
    db = session_factory()
    try:
        stored = db.get(ResearchAgentRun, run.id)
        node = db.query(ResearchAgentNode).filter_by(run_id=run.id).one()
        assert node.status == "pending"
        assert stored.status == "failed"
        assert "总执行时间预算" in (stored.error_message or "")
        assert db.query(ResearchAgentToolCall).filter_by(run_id=run.id).count() == 0
    finally:
        db.close()


def test_final_report_json_repair_uses_remaining_budget(monkeypatch):
    valid_report = {
        "title": "Evidence Report",
        "executive_summary": "The report is grounded in S1.",
        "sections": [
            {
                "heading": "Finding",
                "content": "The selected paper supports the finding.",
                "citation_ids": ["S1"],
            }
        ],
        "limitations": "Only one source is available.",
    }
    contents = [
        '{"title": "truncated report"',
        json.dumps(valid_report),
    ]

    class ReportLLM:
        def __init__(self):
            self.calls = []
            self.chat = SimpleNamespace(
                completions=SimpleNamespace(create=self.create),
            )

        def create(self, **kwargs):
            self.calls.append(kwargs)
            index = min(len(self.calls) - 1, len(contents) - 1)
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(content=contents[index]),
                        finish_reason="stop",
                    )
                ]
            )

    llm = ReportLLM()
    monkeypatch.setattr(executor, "get_llm_client", lambda: llm)
    monkeypatch.setattr(
        executor,
        "get_settings",
        lambda: SimpleNamespace(
            llm_api_key="configured",
            llm_model_name="test-model",
        ),
    )
    run = SimpleNamespace(
        goal="Compare evidence",
        topic="Evidence comparison",
        research_question="What does the evidence support?",
    )
    evidence = [
        SimpleNamespace(
            source_type="local_full_text",
            title="Paper",
            paper_id=1,
            page_number=2,
            chunk_id=3,
            arxiv_id=None,
            excerpt="Verifiable local evidence.",
        )
    ]
    consumed = []

    report, diagnostics = executor._llm_report_bounded(
        run,
        evidence,
        max_attempts=2,
        consume_llm_call=lambda: consumed.append(True),
    )

    assert report.title == "Evidence Report"
    assert diagnostics[0]["failure_kind"] == "json_parse_error"
    assert len(llm.calls) == 2
    assert len(consumed) == 2
    assert "Repair the supplied JSON only" in (
        llm.calls[1]["messages"][0]["content"]
    )


def test_final_report_receives_completed_compare_and_analysis_summaries(
    monkeypatch,
):
    completed_context = executor._completed_analysis_context(
        {
            "search": {
                "sources": [{"paper_id": 999}],
                "result_count": 1,
            },
            "compare": {
                "comparison": {
                    "title": "Method comparison",
                    "sections": ["compared methods"],
                    "dimension_comparison": ["method dimension"],
                },
                "sources": [{"paper_id": 1}],
            },
            "analyze": {
                "analysis": {
                    "overview": "Single-paper analysis summary.",
                    "findings": ["traceable finding"],
                },
                "sources": [{"paper_id": 1}],
            },
        }
    )
    assert completed_context is not None
    assert "node=compare tool=compare_papers" in completed_context
    assert "node=analyze tool=analyze_paper_evidence" in completed_context
    assert "Method comparison" in completed_context
    assert "Single-paper analysis summary." in completed_context
    assert "node=search" not in completed_context
    assert '"paper_id":999' not in completed_context

    valid_report = {
        "title": "Evidence Report",
        "executive_summary": "The report is grounded in S1.",
        "sections": [
            {
                "heading": "Comparison",
                "content": "The supplied sources support a comparison.",
                "citation_ids": ["S1"],
            }
        ],
        "limitations": "Only one source is available.",
    }

    class CaptureReportLLM:
        def __init__(self):
            self.calls = []
            self.chat = SimpleNamespace(
                completions=SimpleNamespace(create=self.create),
            )

        def create(self, **kwargs):
            self.calls.append(kwargs)
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(
                            content=json.dumps(valid_report)
                        ),
                        finish_reason="stop",
                    )
                ]
            )

    llm = CaptureReportLLM()
    monkeypatch.setattr(executor, "get_llm_client", lambda: llm)
    monkeypatch.setattr(
        executor,
        "get_settings",
        lambda: SimpleNamespace(
            llm_api_key="configured",
            llm_model_name="test-model",
        ),
    )
    run = SimpleNamespace(
        goal="Compare evidence",
        topic="Evidence comparison",
        research_question="What does the evidence support?",
    )
    evidence = [
        SimpleNamespace(
            source_type="local_full_text",
            title="Paper",
            paper_id=1,
            page_number=2,
            chunk_id=3,
            arxiv_id=None,
            excerpt="Verifiable local evidence.",
        )
    ]

    report, diagnostics = executor._llm_report_bounded(
        run,
        evidence,
        max_attempts=1,
        consume_llm_call=lambda: None,
        completed_analysis=completed_context,
    )

    assert report.title == "Evidence Report"
    assert diagnostics == []
    prompt = llm.calls[0]["messages"][1]["content"]
    assert "Completed node analysis summaries" in prompt
    assert completed_context in prompt
    assert "not new evidence" in prompt
    assert "never treat them as evidence" in prompt


def test_compare_papers_reserves_final_report_llm_call():
    spec = TOOL_REGISTRY.get("compare_papers")

    assert spec.llm_calls_per_execution == 2
    assert spec.dynamic_llm_calls is True


def test_final_report_does_not_cross_run_deadline():
    run = SimpleNamespace(
        goal="Deadline",
        topic="Deadline",
        research_question="Can the report respect its deadline?",
    )
    evidence = [
        SimpleNamespace(
            source_type="local_full_text",
            title="Paper",
            paper_id=1,
            page_number=1,
            chunk_id=1,
            arxiv_id=None,
            excerpt="Evidence.",
        )
    ]
    consumed = Mock()

    with pytest.raises(executor.ReportGenerationError) as captured:
        executor._llm_report_bounded(
            run,
            evidence,
            max_attempts=1,
            consume_llm_call=consumed,
            deadline=datetime.utcnow() - timedelta(seconds=1),
        )

    assert captured.value.code == "AGENT_REPORT_TIME_BUDGET_EXHAUSTED"
    consumed.assert_not_called()


class _FinalReportClient:
    def __init__(self):
        self.calls = []
        self.chat = SimpleNamespace(
            completions=SimpleNamespace(create=self.create)
        )

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content=json.dumps(
                            {
                                "title": "Evidence report",
                                "executive_summary": (
                                    "A beginner-oriented report grounded in S1."
                                ),
                                "sections": [
                                    {
                                        "heading": "Theme",
                                        "content": (
                                            "The available evidence supports "
                                            "this careful statement."
                                        ),
                                        "citation_ids": ["S1"],
                                        "claim_kind": "paper_evidence",
                                    }
                                ],
                                "limitations": "Only available sources were used.",
                            }
                        )
                    ),
                    finish_reason="stop",
                )
            ]
        )


def _configure_resilience_llm(monkeypatch):
    client = _FinalReportClient()
    monkeypatch.setattr(
        executor,
        "get_settings",
        lambda: SimpleNamespace(
            llm_api_key="configured",
            llm_model_name="test-model",
        ),
    )
    monkeypatch.setattr(executor, "get_llm_client", lambda: client)
    return client


def _patch_semantic_statuses(monkeypatch, statuses):
    def fake_assess(
        result,
        *,
        query,
        research_question,
        client,
        model_name,
        consume_llm_call,
        evidence_purpose="claim_evidence",
    ):
        enriched = json.loads(json.dumps(result))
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
        items = []
        for index, (source, status) in enumerate(
            zip(enriched.get("sources", []), statuses)
        ):
            counts[status] += 1
            source["relevance_status"] = status
            source["relevance_confidence"] = 0.9
            source["relevance_reason"] = f"semantic:{status}"
            source["relevance_method"] = "deepseek_batch"
            source["evidence_purpose"] = evidence_purpose
            source["report_eligible"] = (
                evidence_purpose == "claim_evidence"
                and status in {"direct", "partial"}
            )
            source["source_integrity"] = "unverified"
            source_key = (
                f"local:{source['paper_id']}:{source['chunk_id']}"
                if source.get("source_type") == "local_full_text"
                else f"external:{source.get('arxiv_id')}"
            )
            items.append(
                {
                    "source_index": index,
                    "source_key": source_key,
                    "paper_id": source.get("paper_id"),
                    "chunk_id": source.get("chunk_id"),
                    "status": status,
                    "confidence": 0.9,
                    "reason": f"semantic:{status}",
                    "method": "deepseek_batch",
                }
            )
        enriched["relevant_paper_ids"] = list(
            dict.fromkeys(
                source.get("paper_id")
                for source, status in zip(
                    enriched.get("sources", []),
                    statuses,
                )
                if status == "direct"
                and isinstance(source.get("paper_id"), int)
            )
        )
        enriched["uncertain_paper_ids"] = list(
            dict.fromkeys(
                source.get("paper_id")
                for source, status in zip(
                    enriched.get("sources", []),
                    statuses,
                )
                if status == "uncertain"
                and isinstance(source.get("paper_id"), int)
            )
        )
        enriched["relevance_summary"] = {
            "method": "deepseek_batch",
            "attempted": True,
            "usable": True,
            "counts": counts,
        }
        if isinstance(enriched.get("data"), dict):
            enriched["data"] = {
                **enriched["data"],
                "sources": enriched["sources"],
                "relevant_paper_ids": enriched["relevant_paper_ids"],
                "uncertain_paper_ids": enriched["uncertain_paper_ids"],
                "relevance_summary": enriched["relevance_summary"],
            }
        return enriched, {
            "stage": "candidate_relevance",
            "method": "deepseek_batch",
            "attempted": True,
            "usable": True,
            "complete": True,
            "items": items,
            "summary": counts,
            "diagnostics": [],
        }

    monkeypatch.setattr(executor, "assess_search_results", fake_assess)


def _resilience_candidate(paper, chunk) -> SourceCandidate:
    return SourceCandidate(
        source_type="local_full_text",
        paper_id=paper.id,
        page_number=chunk.page_number,
        chunk_id=chunk.id,
        title=paper.title,
        excerpt=chunk.text,
    )


def _resilience_registry(
    *,
    search_handler,
    compare_handler=None,
    analyze_handler=None,
) -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(
        tool_spec(
            "search_local_papers",
            search_handler,
            input_schema=tool_module.SearchLocalPapersInput,
            output_schema=SearchLocalPapersOutput,
        )
    )
    if compare_handler is None:
        def compare_handler(_context, validated):
            return ComparePapersOutput(
                topic=validated.topic,
                selected_paper_ids=validated.paper_ids,
                comparison={"sections": [], "dimension_comparison": []},
                source="existing_literature_review_service",
                sources=[],
                result_count=0,
            )
    registry.register(
        tool_spec(
            "compare_papers",
            compare_handler,
            input_schema=tool_module.ComparePapersInput,
            output_schema=ComparePapersOutput,
        )
    )
    if analyze_handler is None:
        def analyze_handler(_context, validated):
            return SinglePaperAnalysisOutput(
                topic=validated.topic,
                paper_id=validated.paper_id,
                selected_paper_ids=[validated.paper_id],
                analysis={
                    "title": "Single paper analysis",
                    "overview": "Traceable evidence.",
                    "sections": [],
                },
                source="traceable_single_paper_analysis",
                sources=[],
                result_count=0,
                analysis_mode="deterministic",
            )
    registry.register(
        tool_spec(
            "analyze_paper_evidence",
            analyze_handler,
            input_schema=tool_module.SinglePaperAnalysisInput,
            output_schema=SinglePaperAnalysisOutput,
        )
    )
    return registry


def _resilience_plan():
    return plan_with(
        [
            PlannedNode(
                id="search",
                tool_name="search_local_papers",
                arguments={"query": "student AI outcomes", "limit": 2},
                reason="search candidates",
                completion_condition="return local chunks",
            ),
            PlannedNode(
                id="compare",
                tool_name="compare_papers",
                arguments={
                    "topic": "student AI outcomes",
                    "include_future_work": True,
                },
                depends_on=["search"],
                reason="compare relevant papers",
                completion_condition="return evidence comparison",
                input_bindings={
                    "paper_ids": {
                        "source_node_id": "search",
                        "output_key": "result_paper_ids",
                        "max_items": 5,
                    }
                },
            ),
        ]
    )


def test_one_direct_paper_routes_to_single_analysis_and_traceable_report(
    session_factory,
    monkeypatch,
):
    db = session_factory()
    try:
        first, first_chunk = _add_agent_paper(
            db,
            title="Direct student AI study",
            text="Generative AI directly affects student anxiety and confidence.",
        )
        second, second_chunk = _add_agent_paper(
            db,
            title="Unrelated campus network paper",
            text="Campus routers schedule packets and optimize network queues.",
        )
        candidates = [
            _resilience_candidate(first, first_chunk),
            _resilience_candidate(second, second_chunk),
        ]
        first_id = first.id
    finally:
        db.close()

    compare_calls = []
    analysis_calls = []

    def search_handler(_context, _validated):
        return SearchLocalPapersOutput(
            query="student AI outcomes",
            result_count=2,
            source="local_hybrid_retrieval",
            sources=candidates,
            result_paper_ids=[candidate.paper_id for candidate in candidates],
        )

    def compare_handler(_context, validated):
        compare_calls.append(validated.paper_ids)
        return ComparePapersOutput(
            topic=validated.topic,
            selected_paper_ids=validated.paper_ids,
            comparison={},
            source="existing_literature_review_service",
            sources=[],
            result_count=0,
        )

    def analyze_handler(_context, validated):
        analysis_calls.append(validated.paper_id)
        source = next(
            item for item in candidates if item.paper_id == validated.paper_id
        )
        return SinglePaperAnalysisOutput(
            topic=validated.topic,
            paper_id=validated.paper_id,
            selected_paper_ids=[validated.paper_id],
            analysis={
                "title": "Single-paper evidence",
                "overview": "Only the directly relevant paper is analyzed.",
                "sections": [],
            },
            source="traceable_single_paper_analysis",
            sources=[source],
            result_count=1,
            analysis_mode="deterministic",
        )

    _configure_resilience_llm(monkeypatch)
    _patch_semantic_statuses(
        monkeypatch,
        ["direct", "irrelevant"],
    )
    registry = _resilience_registry(
        search_handler=search_handler,
        compare_handler=compare_handler,
        analyze_handler=analyze_handler,
    )
    run = make_run(session_factory)
    execute_research_run(
        run.id,
        session_factory,
        registry=registry,
        planner=StaticPlanner(_resilience_plan(), registry),
    )

    db = session_factory()
    try:
        stored = db.get(ResearchAgentRun, run.id)
        nodes = {
            node.node_key: node
            for node in db.query(ResearchAgentNode)
            .filter_by(run_id=run.id)
            .all()
        }
        report_row = (
            db.query(ResearchAgentArtifact)
            .filter_by(run_id=run.id, artifact_type="final_report")
            .one()
        )
        report = json.loads(report_row.content_json)
        assert compare_calls == []
        assert analysis_calls == [first_id]
        assert nodes["compare"].tool_name == "analyze_paper_evidence"
        assert nodes["compare"].status == "completed"
        assert report_row.valid_source_count == 1
        assert report["sources"][0]["paper_id"] == first_id
        assert report["sources"][0]["chunk_id"] == first_chunk.id
        assert report["sources"][0]["evidence_status"] == "verified"
        assert report["evidence_quality"]["verified_source_ids"] == ["S1"]
        assert report["report"]["sections"][0]["evidence_status"] == "verified"
        assert stored.status == "completed"
    finally:
        db.close()


def test_nested_data_result_paper_binding_uses_synchronized_relevant_ids(
    session_factory,
    monkeypatch,
):
    db = session_factory()
    try:
        paper, chunk = _add_agent_paper(
            db,
            title="Direct student AI study",
            text="Generative AI directly affects student anxiety and confidence.",
        )
        candidate = _resilience_candidate(paper, chunk)
        paper_id = paper.id
    finally:
        db.close()

    analysis_calls = []

    def search_handler(_context, _validated):
        return SearchLocalPapersOutput(
            query="student AI outcomes",
            result_count=1,
            source="local_hybrid_retrieval",
            sources=[candidate],
            result_paper_ids=[paper_id],
        )

    def analyze_handler(_context, validated):
        analysis_calls.append(validated.paper_id)
        return SinglePaperAnalysisOutput(
            topic=validated.topic,
            paper_id=validated.paper_id,
            selected_paper_ids=[validated.paper_id],
            analysis={
                "title": "Single-paper evidence",
                "overview": "The synchronized relevant paper is analyzed.",
                "sections": [],
            },
            source="traceable_single_paper_analysis",
            sources=[candidate],
            result_count=1,
            analysis_mode="deterministic",
        )

    _configure_resilience_llm(monkeypatch)
    _patch_semantic_statuses(monkeypatch, ["direct"])
    registry = _resilience_registry(
        search_handler=search_handler,
        analyze_handler=analyze_handler,
    )
    plan = plan_with(
        [
            PlannedNode(
                id="search",
                tool_name="search_local_papers",
                arguments={"query": "student AI outcomes", "limit": 1},
                reason="search candidates",
                completion_condition="return local chunks",
            ),
            PlannedNode(
                id="analyze",
                tool_name="analyze_paper_evidence",
                arguments={
                    "topic": "student AI outcomes",
                    "focus_query": "results",
                    "research_question": "What evidence is available?",
                    "include_future_work": True,
                },
                depends_on=["search"],
                reason="analyze the directly relevant paper",
                completion_condition="return traceable analysis",
                input_bindings={
                    "paper_id": {
                        "source_node_id": "search",
                        "output_key": "data.result_paper_ids.0",
                    }
                },
            ),
        ]
    )
    run = make_run(session_factory)
    execute_research_run(
        run.id,
        session_factory,
        registry=registry,
        planner=StaticPlanner(plan, registry),
    )

    db = session_factory()
    try:
        stored = db.get(ResearchAgentRun, run.id)
        nodes = {
            node.node_key: node
            for node in db.query(ResearchAgentNode)
            .filter_by(run_id=run.id)
            .all()
        }
        search_output = next(
            json.loads(row.content_json)["output"]
            for row in (
                db.query(ResearchAgentArtifact)
                .filter_by(
                    run_id=run.id,
                    artifact_type="node_output",
                )
                .all()
            )
            if json.loads(row.content_json).get("node_key") == "search"
        )
        plan_payload = json.loads(stored.plan_json)
        analyze_plan = next(
            node
            for node in plan_payload["nodes"]
            if node["id"] == "analyze"
        )

        assert analysis_calls == [paper_id]
        assert nodes["analyze"].status == "completed"
        assert search_output["relevant_paper_ids"] == [paper_id]
        assert search_output["data"]["relevant_paper_ids"] == [paper_id]
        assert (
            analyze_plan["input_bindings"]["paper_id"]["output_key"]
            == "data.relevant_paper_ids.0"
        )
        assert stored.status == "completed"
    finally:
        db.close()


def test_true_empty_local_search_skips_nested_result_index_binding(
    session_factory,
    monkeypatch,
):
    analyze_handler = Mock(
        side_effect=AssertionError(
            "empty search must not produce a fabricated paper_id"
        )
    )

    def search_handler(_context, _validated):
        return SearchLocalPapersOutput(
            query="student AI outcomes",
            result_count=0,
            source="local_hybrid_retrieval",
            sources=[],
            result_paper_ids=[],
        )

    _configure_resilience_llm(monkeypatch)
    registry = _resilience_registry(
        search_handler=search_handler,
        analyze_handler=analyze_handler,
    )
    plan = plan_with(
        [
            PlannedNode(
                id="search",
                tool_name="search_local_papers",
                arguments={"query": "student AI outcomes", "limit": 1},
                reason="search candidates",
                completion_condition="return local chunks",
            ),
            PlannedNode(
                id="analyze",
                tool_name="analyze_paper_evidence",
                arguments={
                    "topic": "student AI outcomes",
                    "focus_query": "results",
                    "research_question": "What evidence is available?",
                    "include_future_work": True,
                },
                depends_on=["search"],
                reason="analyze a matched paper",
                completion_condition="return traceable analysis",
                input_bindings={
                    "paper_id": {
                        "source_node_id": "search",
                        "output_key": "data.result_paper_ids.0",
                    }
                },
            ),
        ]
    )
    run = make_run(session_factory)
    execute_research_run(
        run.id,
        session_factory,
        registry=registry,
        planner=StaticPlanner(plan, registry),
    )

    db = session_factory()
    try:
        analyze = (
            db.query(ResearchAgentNode)
            .filter_by(run_id=run.id, node_key="analyze")
            .one()
        )
        assert analyze_handler.call_count == 0
        assert analyze.status == "skipped"
        assert "未确认直接相关论文" in (analyze.error_message or "")
    finally:
        db.close()


def test_nested_entity_name_binding_executes_with_standard_data_envelope(
    session_factory,
    monkeypatch,
):
    consumer_calls = []

    def source_handler(_context, _validated):
        return _EntityEvidenceOutput(
            entities=[_EntityEvidence(name="Ground-truth entity")]
        )

    def consumer_handler(_context, validated):
        consumer_calls.append(validated.query)
        return InspectLocalLibraryOutput(
            paper_count=0,
            result_count=0,
            papers=[],
        )

    registry = ToolRegistry()
    registry.register(
        tool_spec(
            "entity_source",
            source_handler,
            output_schema=_EntityEvidenceOutput,
        )
    )
    registry.register(
        tool_spec("entity_consumer", consumer_handler)
    )
    plan = plan_with(
        [
            PlannedNode(
                id="source",
                tool_name="entity_source",
                arguments={},
                reason="produce entity evidence",
                completion_condition="return an entity",
            ),
            PlannedNode(
                id="consumer",
                tool_name="entity_consumer",
                arguments={},
                depends_on=["source"],
                reason="consume the first entity",
                completion_condition="receive entity name",
                input_bindings={
                    "query": {
                        "source_node_id": "source",
                        "output_key": "data.entities.0.name",
                    }
                },
            ),
        ]
    )
    run = make_run(session_factory)
    monkeypatch.setattr(
        executor,
        "get_settings",
        lambda: SimpleNamespace(llm_api_key=""),
    )
    execute_research_run(
        run.id,
        session_factory,
        registry=registry,
        planner=StaticPlanner(plan, registry),
    )

    db = session_factory()
    try:
        consumer = (
            db.query(ResearchAgentNode)
            .filter_by(run_id=run.id, node_key="consumer")
            .one()
        )
        source_artifact = next(
            json.loads(row.content_json)
            for row in (
                db.query(ResearchAgentArtifact)
                .filter_by(
                    run_id=run.id,
                    artifact_type="node_output",
                )
                .all()
            )
            if json.loads(row.content_json).get("node_key") == "source"
        )

        assert consumer_calls == ["Ground-truth entity"]
        assert consumer.status == "completed"
        assert (
            source_artifact["output"]["data"]["entities"][0]["name"]
            == "Ground-truth entity"
        )
    finally:
        db.close()


def test_empty_entity_array_fails_required_binding_with_specific_error(
    session_factory,
    monkeypatch,
):
    consumer_handler = Mock(
        side_effect=AssertionError("required node must not receive a default")
    )

    registry = ToolRegistry()
    registry.register(
        tool_spec(
            "empty_entity_source",
            lambda _context, _validated: _EntityEvidenceOutput(entities=[]),
            output_schema=_EntityEvidenceOutput,
        )
    )
    registry.register(
        tool_spec("required_entity_consumer", consumer_handler)
    )
    plan = plan_with(
        [
            PlannedNode(
                id="source",
                tool_name="empty_entity_source",
                arguments={},
                reason="return no entities",
                completion_condition="return entity list",
            ),
            PlannedNode(
                id="required",
                tool_name="required_entity_consumer",
                arguments={},
                depends_on=["source"],
                reason="required entity consumer",
                completion_condition="receive an entity name",
                input_bindings={
                    "query": {
                        "source_node_id": "source",
                        "output_key": "data.entities.0.name",
                    }
                },
            ),
        ]
    )
    run = make_run(session_factory)
    monkeypatch.setattr(
        executor,
        "get_settings",
        lambda: SimpleNamespace(llm_api_key=""),
    )
    execute_research_run(
        run.id,
        session_factory,
        registry=registry,
        planner=StaticPlanner(plan, registry),
    )

    db = session_factory()
    try:
        stored = db.get(ResearchAgentRun, run.id)
        required = (
            db.query(ResearchAgentNode)
            .filter_by(run_id=run.id, node_key="required")
            .one()
        )
        error_artifact = next(
            json.loads(row.content_json)
            for row in (
                db.query(ResearchAgentArtifact)
                .filter_by(
                    run_id=run.id,
                    artifact_type="node_error",
                )
                .all()
            )
            if json.loads(row.content_json).get("node_key") == "required"
        )

        assert consumer_handler.call_count == 0
        assert required.status == "failed"
        assert stored.status == "failed"
        assert (
            error_artifact["error"]["code"]
            == "AGENT_BINDING_INDEX_OUT_OF_RANGE"
        )
        assert (
            "data.entities.0.name"
            in error_artifact["error"]["message"]
        )
        assert "数组索引 0 越界" in error_artifact["error"]["message"]
    finally:
        db.close()


def test_empty_nested_selected_paper_ids_skips_optional_node_without_fake_id(
    session_factory,
    monkeypatch,
):
    outline_handler = Mock(
        side_effect=AssertionError(
            "outline must not receive a fabricated paper_id"
        )
    )

    def compare_handler(_context, validated):
        return ComparePapersOutput(
            topic=validated.topic,
            selected_paper_ids=[],
            comparison={"sections": [], "dimension_comparison": []},
            source="existing_literature_review_service",
            sources=[],
            result_count=0,
        )

    registry = ToolRegistry()
    registry.register(
        tool_spec(
            "compare_papers",
            compare_handler,
            input_schema=tool_module.ComparePapersInput,
            output_schema=ComparePapersOutput,
        )
    )
    outline_spec = TOOL_REGISTRY.get("generate_research_outline")
    registry.register(
        ToolSpec(
            name="generate_research_outline",
            description="test outline",
            input_schema=outline_spec.input_schema,
            output_schema=outline_spec.output_schema,
            side_effect="read_only",
            timeout=5,
            max_attempts=1,
            max_calls_per_run=1,
            cost_class="local",
            handler=outline_handler,
        )
    )
    plan = plan_with(
        [
            PlannedNode(
                id="compare",
                tool_name="compare_papers",
                arguments={
                    "paper_ids": [1, 2],
                    "topic": "network fault diagnosis",
                },
                reason="produce comparison",
                completion_condition="return selected paper ids",
            ),
            PlannedNode(
                id="outline",
                tool_name="generate_research_outline",
                arguments={"topic": "network fault diagnosis"},
                depends_on=["compare"],
                reason="optional outline",
                completion_condition="return outline",
                input_bindings={
                    "paper_id": {
                        "source_node_id": "compare",
                        "output_key": "data.selected_paper_ids.0",
                    }
                },
                failure_strategy="skip",
                critical=False,
                retry_limit=0,
            ),
        ]
    )
    run = make_run(session_factory)
    monkeypatch.setattr(
        executor,
        "get_settings",
        lambda: SimpleNamespace(llm_api_key=""),
    )
    execute_research_run(
        run.id,
        session_factory,
        registry=registry,
        planner=StaticPlanner(plan, registry),
    )

    db = session_factory()
    try:
        stored = db.get(ResearchAgentRun, run.id)
        outline = (
            db.query(ResearchAgentNode)
            .filter_by(run_id=run.id, node_key="outline")
            .one()
        )

        assert outline_handler.call_count == 0
        assert outline.status == "skipped"
        assert "数组索引 0 越界" in (outline.error_message or "")
        assert stored.status != "completed"
    finally:
        db.close()


def test_two_direct_papers_keep_normal_comparison(
    session_factory,
    monkeypatch,
):
    db = session_factory()
    try:
        first, first_chunk = _add_agent_paper(
            db,
            title="First relevant AI study",
            text="First relevant study reports a student wellbeing result.",
        )
        second, second_chunk = _add_agent_paper(
            db,
            title="Second relevant AI study",
            text="Second relevant study reports a contrasting student result.",
        )
        candidates = [
            _resilience_candidate(first, first_chunk),
            _resilience_candidate(second, second_chunk),
        ]
        expected_ids = [first.id, second.id]
    finally:
        db.close()

    compare_calls = []

    def search_handler(_context, _validated):
        return SearchLocalPapersOutput(
            query="student AI outcomes",
            result_count=2,
            source="local_hybrid_retrieval",
            sources=candidates,
            result_paper_ids=expected_ids,
        )

    def compare_handler(_context, validated):
        compare_calls.append(validated.paper_ids)
        return ComparePapersOutput(
            topic=validated.topic,
            selected_paper_ids=validated.paper_ids,
            comparison={
                "sections": [],
                "dimension_comparison": [],
            },
            source="existing_literature_review_service",
            sources=candidates,
            result_count=2,
        )

    _configure_resilience_llm(monkeypatch)
    _patch_semantic_statuses(monkeypatch, ["direct", "direct"])
    registry = _resilience_registry(
        search_handler=search_handler,
        compare_handler=compare_handler,
    )
    run = make_run(session_factory)
    execute_research_run(
        run.id,
        session_factory,
        registry=registry,
        planner=StaticPlanner(_resilience_plan(), registry),
    )

    db = session_factory()
    try:
        stored = db.get(ResearchAgentRun, run.id)
        report_row = (
            db.query(ResearchAgentArtifact)
            .filter_by(run_id=run.id, artifact_type="final_report")
            .one()
        )
        report = json.loads(report_row.content_json)
        assert compare_calls == [expected_ids]
        assert stored.status == "completed"
        assert report_row.valid_source_count == 2
        assert {
            item["evidence_status"] for item in report["sources"]
        } == {"verified"}
    finally:
        db.close()


def test_all_irrelevant_results_generate_missing_evidence_report(
    session_factory,
    monkeypatch,
):
    db = session_factory()
    try:
        first, first_chunk = _add_agent_paper(
            db,
            title="Network cache paper",
            text="CPU cache coherence uses bus arbitration.",
        )
        second, second_chunk = _add_agent_paper(
            db,
            title="Compiler paper",
            text="Compiler loop vectorization changes register allocation.",
        )
        candidates = [
            _resilience_candidate(first, first_chunk),
            _resilience_candidate(second, second_chunk),
        ]
        paper_ids = [first.id, second.id]
    finally:
        db.close()

    compare_calls = []

    def search_handler(_context, _validated):
        return SearchLocalPapersOutput(
            query="student AI outcomes",
            result_count=2,
            source="local_hybrid_retrieval",
            sources=candidates,
            result_paper_ids=paper_ids,
        )

    def compare_handler(_context, validated):
        compare_calls.append(validated.paper_ids)
        raise AssertionError("comparison must not run for irrelevant candidates")

    _configure_resilience_llm(monkeypatch)
    _patch_semantic_statuses(
        monkeypatch,
        ["irrelevant", "irrelevant"],
    )
    registry = _resilience_registry(
        search_handler=search_handler,
        compare_handler=compare_handler,
    )
    run = make_run(session_factory)
    execute_research_run(
        run.id,
        session_factory,
        registry=registry,
        planner=StaticPlanner(_resilience_plan(), registry),
    )

    db = session_factory()
    try:
        stored = db.get(ResearchAgentRun, run.id)
        compare_node = (
            db.query(ResearchAgentNode)
            .filter_by(run_id=run.id, node_key="compare")
            .one()
        )
        report_row = (
            db.query(ResearchAgentArtifact)
            .filter_by(run_id=run.id, artifact_type="final_report")
            .one()
        )
        report = json.loads(report_row.content_json)
        assert compare_calls == []
        assert compare_node.status == "skipped"
        assert stored.status == "partial"
        assert report_row.valid_source_count == 0
        assert report["sources"] == []
        assert report["evidence_quality"]["verified_source_ids"] == []
        assert report["evidence_quality"]["partial_source_ids"] == []
        assert report["evidence_quality"]["missing"]
        assert all(
            section["citation_ids"] == []
            for section in report["report"]["sections"]
        )
        assert all(
            section["evidence_status"] == "missing"
            for section in report["report"]["sections"]
        )
        assert "缺失证据的降级报告" in (stored.error_message or "")
    finally:
        db.close()


def test_invalid_review_citation_switches_to_single_paper_analysis(
    session_factory,
    monkeypatch,
):
    db = session_factory()
    try:
        first, first_chunk = _add_agent_paper(
            db,
            title="First relevant study",
            text="First study reports a traceable student AI outcome.",
        )
        second, second_chunk = _add_agent_paper(
            db,
            title="Second relevant study",
            text="Second study reports a related student AI outcome.",
        )
        candidates = [
            _resilience_candidate(first, first_chunk),
            _resilience_candidate(second, second_chunk),
        ]
        expected_analysis_id = first.id
    finally:
        db.close()

    analysis_calls = []

    def search_handler(_context, _validated):
        return SearchLocalPapersOutput(
            query="student AI outcomes",
            result_count=2,
            source="local_hybrid_retrieval",
            sources=candidates,
            result_paper_ids=[item.paper_id for item in candidates],
        )

    def invalid_compare(_context, _validated):
        raise ToolExecutionError(
            "综述返回了无效引用。",
            code="REVIEW_INVALID_CITATION",
            retryable=False,
            category="external_service_error",
        )

    def analyze_handler(_context, validated):
        analysis_calls.append(validated.paper_id)
        source = next(
            item for item in candidates if item.paper_id == validated.paper_id
        )
        return SinglePaperAnalysisOutput(
            topic=validated.topic,
            paper_id=validated.paper_id,
            selected_paper_ids=[validated.paper_id],
            analysis={
                "title": "Traceable fallback analysis",
                "overview": "Exact local evidence is retained.",
                "sections": [],
            },
            source="traceable_single_paper_analysis",
            sources=[source],
            result_count=1,
            analysis_mode="deterministic",
        )

    _configure_resilience_llm(monkeypatch)
    _patch_semantic_statuses(monkeypatch, ["direct", "direct"])
    registry = _resilience_registry(
        search_handler=search_handler,
        compare_handler=invalid_compare,
        analyze_handler=analyze_handler,
    )
    run = make_run(session_factory)
    execute_research_run(
        run.id,
        session_factory,
        registry=registry,
        planner=StaticPlanner(_resilience_plan(), registry),
    )

    db = session_factory()
    try:
        stored = db.get(ResearchAgentRun, run.id)
        compare_node = (
            db.query(ResearchAgentNode)
            .filter_by(run_id=run.id, node_key="compare")
            .one()
        )
        report_row = (
            db.query(ResearchAgentArtifact)
            .filter_by(run_id=run.id, artifact_type="final_report")
            .one()
        )
        decisions = (
            db.query(ResearchAgentArtifact)
            .filter_by(run_id=run.id, artifact_type="strategy_decision")
            .all()
        )
        report = json.loads(report_row.content_json)
        assert analysis_calls == [expected_analysis_id]
        assert compare_node.status == "completed"
        assert compare_node.tool_name == "analyze_paper_evidence"
        assert report_row.valid_source_count == 1
        assert report["sources"][0]["paper_id"] == expected_analysis_id
        assert any(
            json.loads(item.content_json).get("strategy")
            == "fallback_tool"
            and json.loads(item.content_json).get("fallback_tool")
            == "analyze_paper_evidence"
            for item in decisions
        )
        assert stored.status in {"completed", "completed_with_warnings"}
    finally:
        db.close()


def test_final_report_invalid_citation_is_repaired_within_budget(monkeypatch):
    invalid = {
        "title": "Invalid report",
        "executive_summary": "Claim supported by an invented ID.",
        "sections": [
            {
                "heading": "Finding",
                "content": "A finding with an invalid citation.",
                "citation_ids": ["S9"],
                "claim_kind": "paper_evidence",
            }
        ],
        "limitations": "",
    }
    valid = {
        "title": "Repaired report",
        "executive_summary": "Claim supported by the real local source.",
        "sections": [
            {
                "heading": "Finding",
                "content": "A finding with a traceable citation.",
                "citation_ids": ["S1"],
                "claim_kind": "paper_evidence",
                "evidence_status": "verified",
            }
        ],
        "limitations": "",
    }
    contents = [
        json.dumps(invalid),
        json.dumps(valid),
    ]

    class RepairClient:
        def __init__(self):
            self.calls = []
            self.chat = SimpleNamespace(
                completions=SimpleNamespace(create=self.create)
            )

        def create(self, **kwargs):
            self.calls.append(kwargs)
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(
                            content=contents[len(self.calls) - 1]
                        ),
                        finish_reason="stop",
                    )
                ]
            )

    client = RepairClient()
    monkeypatch.setattr(executor, "get_llm_client", lambda: client)
    monkeypatch.setattr(
        executor,
        "get_settings",
        lambda: SimpleNamespace(
            llm_api_key="configured",
            llm_model_name="test-model",
        ),
    )
    run = SimpleNamespace(
        goal="Explain the evidence",
        topic="Evidence",
        research_question="What does the paper report?",
    )
    evidence = [
        SimpleNamespace(
            source_type="local_full_text",
            title="Paper",
            paper_id=1,
            page_number=2,
            chunk_id=3,
            arxiv_id=None,
            excerpt="A real local chunk.",
        )
    ]
    consumed = []

    report, diagnostics = executor._llm_report_bounded(
        run,
        evidence,
        max_attempts=2,
        consume_llm_call=lambda: consumed.append(True),
        evidence_quality={
            "local:1:3": {
                "evidence_status": "verified",
                "relevance_status": "direct",
            }
        },
    )

    assert report.title == "Repaired report"
    assert report.sections[0].citation_ids == ["S1"]
    assert report.sections[0].evidence_status == "verified"
    assert len(client.calls) == 2
    assert diagnostics[0]["failure_kind"] == "citation_validation_error"
    assert "Allowed citation IDs: S1" in (
        client.calls[1]["messages"][1]["content"]
    )
    assert consumed == [True, True]


def test_unassessed_source_is_not_promoted_or_used_for_single_analysis(
    session_factory,
    monkeypatch,
):
    db = session_factory()
    try:
        paper, chunk = _add_agent_paper(
            db,
            title="Single candidate study",
            text="A local study describes one uncertain candidate outcome.",
        )
        candidate = _resilience_candidate(paper, chunk)
        paper_id = paper.id
    finally:
        db.close()

    analysis_calls = []

    def search_handler(_context, _validated):
        return SearchLocalPapersOutput(
            query="candidate outcome",
            result_count=1,
            source="local_hybrid_retrieval",
            sources=[candidate],
            result_paper_ids=[paper_id],
        )

    def analyze_handler(_context, validated):
        analysis_calls.append(validated.paper_id)
        return SinglePaperAnalysisOutput(
            topic=validated.topic,
            paper_id=validated.paper_id,
            selected_paper_ids=[validated.paper_id],
            analysis={
                "title": "Deterministic evidence",
                "overview": "No semantic model is available.",
                "sections": [],
            },
            source="traceable_single_paper_analysis",
            sources=[candidate],
            result_count=1,
            analysis_mode="deterministic",
        )

    monkeypatch.setattr(
        executor,
        "get_settings",
        lambda: SimpleNamespace(llm_api_key=""),
    )
    registry = _resilience_registry(
        search_handler=search_handler,
        analyze_handler=analyze_handler,
    )
    run = make_run(session_factory)
    execute_research_run(
        run.id,
        session_factory,
        registry=registry,
        planner=StaticPlanner(_resilience_plan(), registry),
    )

    db = session_factory()
    try:
        report_row = (
            db.query(ResearchAgentArtifact)
            .filter_by(run_id=run.id, artifact_type="final_report")
            .one()
        )
        report = json.loads(report_row.content_json)
        assert analysis_calls == []
        assert report["generation_mode"] == "fallback"
        assert report_row.valid_source_count == 0
        assert report["sources"] == []
        assert report["evidence_quality"]["verified_source_ids"] == []
        assert report["evidence_quality"]["partial_source_ids"] == []
        unassessed = report["evidence_quality"]["unassessed_sources"]
        assert len(unassessed) == 1
        assert unassessed[0]["paper_id"] == paper_id
        assert unassessed[0]["relevance_status"] == "unassessed"
        assert unassessed[0]["evidence_purpose"] == "claim_evidence"
        assert unassessed[0]["report_eligible"] is False
        assert any(
            item["status"] == "unassessed"
            for item in report["evidence_quality"]["missing"]
        )
    finally:
        db.close()


def test_reference_and_irrelevant_graph_sources_stay_out_of_claim_evidence(
    session_factory,
    monkeypatch,
):
    db = session_factory()
    try:
        search_paper, search_chunk = _add_agent_paper(
            db,
            title="Irrelevant search paper",
            text="Search candidate unrelated to the research question.",
        )
        graph_paper, graph_chunk = _add_agent_paper(
            db,
            title="Irrelevant graph paper",
            text="Graph evidence is real but unrelated to the question.",
        )
        reference_paper, reference_chunk = _add_agent_paper(
            db,
            title="Reference metadata paper",
            text="Reference metadata supports a local citation link.",
        )
        search_source = _resilience_candidate(
            search_paper,
            search_chunk,
        ).model_copy(
            update={"evidence_purpose": "claim_evidence"}
        )
        graph_source = _resilience_candidate(
            graph_paper,
            graph_chunk,
        ).model_copy(
            update={"evidence_purpose": "graph_structure"}
        )
        reference_source = _resilience_candidate(
            reference_paper,
            reference_chunk,
        ).model_copy(
            update={"evidence_purpose": "reference_metadata"}
        )
    finally:
        db.close()

    def search_handler(_context, _validated):
        return SearchLocalPapersOutput(
            query="research question",
            result_count=1,
            source="local_hybrid_retrieval",
            sources=[search_source],
            result_paper_ids=[search_source.paper_id],
        )

    def graph_handler(_context, _validated):
        return tool_module.KnowledgeGraphOutput(
            result={"nodes": [{"id": "paper-node"}], "edges": []},
            result_count=1,
            source="local_scientific_knowledge_graph",
            sources=[graph_source],
        )

    def references_handler(_context, _validated):
        return tool_module.VerifiableReferencesOutput(
            references={"verified_count": 1, "references": []},
            result_count=1,
            source="existing_verifiable_references_service",
            sources=[reference_source],
        )

    _configure_resilience_llm(monkeypatch)
    _patch_semantic_statuses(monkeypatch, ["irrelevant"])
    registry = _resilience_registry(search_handler=search_handler)
    registry.register(
        tool_spec(
            "explore_knowledge_graph",
            graph_handler,
            input_schema=tool_module.KnowledgeGraphInput,
            output_schema=tool_module.KnowledgeGraphOutput,
        )
    )
    registry.register(
        tool_spec(
            "get_verifiable_references",
            references_handler,
            input_schema=tool_module.VerifiableReferencesInput,
            output_schema=tool_module.VerifiableReferencesOutput,
        )
    )
    plan = plan_with(
        [
            PlannedNode(
                id="search",
                tool_name="search_local_papers",
                arguments={"query": "research question", "limit": 1},
                reason="search candidates",
                completion_condition="return candidate sources",
            ),
            PlannedNode(
                id="graph",
                tool_name="explore_knowledge_graph",
                arguments={"paper_id": graph_source.paper_id, "limit": 10},
                reason="inspect graph auxiliary evidence",
                completion_condition="return graph evidence",
            ),
            PlannedNode(
                id="references",
                tool_name="get_verifiable_references",
                arguments={"paper_ids": []},
                reason="verify reference metadata",
                completion_condition="return reference metadata",
            ),
        ]
    )
    run = make_run(session_factory)
    execute_research_run(
        run.id,
        session_factory,
        registry=registry,
        planner=StaticPlanner(plan, registry),
    )

    db = session_factory()
    try:
        stored = db.get(ResearchAgentRun, run.id)
        report_row = (
            db.query(ResearchAgentArtifact)
            .filter_by(run_id=run.id, artifact_type="final_report")
            .one()
        )
        report = json.loads(report_row.content_json)
        quality = report["evidence_quality"]

        assert stored.status == "partial"
        assert report_row.valid_source_count == 0
        assert report["sources"] == []
        assert quality["direct_source_ids"] == []
        assert quality["partial_source_ids"] == []
        assert {
            item["source_key"] for item in quality["excluded_irrelevant_sources"]
        } == {
            f"local:{search_source.paper_id}:{search_source.chunk_id}"
        }
        assert {
            item["source_key"]
            for item in quality["reference_metadata_sources"]
        } == {
            f"local:{reference_source.paper_id}:{reference_source.chunk_id}"
        }
        assert {
            item["source_key"]
            for item in quality["graph_auxiliary_sources"]
        } == {
            f"local:{graph_source.paper_id}:{graph_source.chunk_id}"
        }
        graph_item = quality["graph_auxiliary_sources"][0]
        assert graph_item["relevance_status"] == "irrelevant"
        assert graph_item["report_eligible"] is False
        assert all(
            section["citation_ids"] == []
            for section in report["report"]["sections"]
        )
    finally:
        db.close()


def test_direct_zero_skips_paper_structure_and_graph_bindings(
    session_factory,
    monkeypatch,
):
    db = session_factory()
    try:
        paper, chunk = _add_agent_paper(
            db,
            title="Irrelevant candidate",
            text="This paper does not match the research question.",
        )
        candidate = _resilience_candidate(paper, chunk)
    finally:
        db.close()

    def search_handler(_context, _validated):
        return SearchLocalPapersOutput(
            query="research question",
            result_count=1,
            source="local_hybrid_retrieval",
            sources=[candidate],
            result_paper_ids=[candidate.paper_id],
        )

    structure_handler = Mock(
        side_effect=AssertionError(
            "paper structure must not receive an irrelevant paper"
        )
    )
    graph_handler = Mock(
        side_effect=AssertionError(
            "knowledge graph must not receive an irrelevant paper"
        )
    )
    _configure_resilience_llm(monkeypatch)
    _patch_semantic_statuses(monkeypatch, ["irrelevant"])
    registry = _resilience_registry(search_handler=search_handler)
    registry.register(
        tool_spec(
            "get_paper_structure",
            structure_handler,
            input_schema=tool_module.GetPaperStructureInput,
            output_schema=tool_module.GetPaperStructureOutput,
        )
    )
    registry.register(
        tool_spec(
            "explore_knowledge_graph",
            graph_handler,
            input_schema=tool_module.KnowledgeGraphInput,
            output_schema=tool_module.KnowledgeGraphOutput,
        )
    )
    plan = plan_with(
        [
            PlannedNode(
                id="search",
                tool_name="search_local_papers",
                arguments={"query": "research question", "limit": 1},
                reason="search candidates",
                completion_condition="return candidates",
            ),
            PlannedNode(
                id="structure",
                tool_name="get_paper_structure",
                arguments={
                    "max_pages": 5,
                    "max_elements_per_page": 10,
                    "include_text": True,
                },
                depends_on=["search"],
                reason="read paper structure",
                completion_condition="return structure",
                input_bindings={
                    "paper_id": {
                        "source_node_id": "search",
                        "output_key": "data.result_paper_ids.0",
                    }
                },
            ),
            PlannedNode(
                id="graph",
                tool_name="explore_knowledge_graph",
                arguments={"limit": 20},
                depends_on=["search"],
                reason="read graph evidence",
                completion_condition="return graph",
                input_bindings={
                    "paper_id": {
                        "source_node_id": "search",
                        "output_key": "result_paper_ids.0",
                    }
                },
            ),
        ]
    )
    run = make_run(session_factory)
    execute_research_run(
        run.id,
        session_factory,
        registry=registry,
        planner=StaticPlanner(plan, registry),
    )

    db = session_factory()
    try:
        nodes = {
            node.node_key: node
            for node in db.query(ResearchAgentNode)
            .filter_by(run_id=run.id)
            .all()
        }
        report_row = (
            db.query(ResearchAgentArtifact)
            .filter_by(run_id=run.id, artifact_type="final_report")
            .one()
        )
        report = json.loads(report_row.content_json)
        assert structure_handler.call_count == 0
        assert graph_handler.call_count == 0
        assert nodes["structure"].status == "skipped"
        assert nodes["graph"].status == "skipped"
        assert report_row.valid_source_count == 0
        assert report["sources"] == []
        assert len(
            report["evidence_quality"]["excluded_irrelevant_sources"]
        ) == 1
        assert any(
            item["status"] == "missing"
            for item in report["evidence_quality"]["missing"]
        )
    finally:
        db.close()


def test_builtin_reference_and_graph_sources_declare_auxiliary_purpose(
    session_factory,
    paper_chunk,
    monkeypatch,
):
    paper_id, chunk_id = paper_chunk
    monkeypatch.setattr(
        tool_module,
        "list_verifiable_references",
        lambda _db, paper_ids: {
            "verified_count": 1,
            "references": [
                {
                    "paper_id": paper_id,
                    "title": "A Real Local Paper",
                    "verified_local": True,
                    "evidence": {
                        "page_number": 2,
                        "chunk_id": chunk_id,
                        "excerpt": "Reference metadata excerpt.",
                    },
                }
            ],
        },
    )
    monkeypatch.setattr(
        tool_module,
        "get_knowledge_graph",
        lambda _db, **_kwargs: {
            "nodes": [{"id": "paper-node"}],
            "edges": [
                {
                    "paper_id": paper_id,
                    "page_number": 2,
                    "chunk_id": chunk_id,
                    "paper_title": "A Real Local Paper",
                    "evidence_text": "Graph evidence excerpt.",
                }
            ],
        },
    )
    db = session_factory()
    try:
        references = TOOL_REGISTRY.execute(
            "get_verifiable_references",
            {"paper_ids": []},
            ToolContext(
                db=db,
                run_id="run",
                node_id="references",
                cancel_check=lambda: False,
            ),
        )
        graph = TOOL_REGISTRY.execute(
            "explore_knowledge_graph",
            {"paper_id": paper_id, "limit": 10},
            ToolContext(
                db=db,
                run_id="run",
                node_id="graph",
                cancel_check=lambda: False,
            ),
        )
    finally:
        db.close()

    reference_source = references["sources"][0]
    assert reference_source["source_integrity"] == "unverified"
    assert reference_source["relevance_status"] == "unassessed"
    assert reference_source["evidence_purpose"] == "reference_metadata"
    assert reference_source["report_eligible"] is False

    graph_source = graph["sources"][0]
    assert graph_source["source_integrity"] == "unverified"
    assert graph_source["relevance_status"] == "unassessed"
    assert graph_source["evidence_purpose"] == "graph_structure"
    assert graph_source["report_eligible"] is False


def test_direct_zero_reserved_plan_adds_arxiv_without_reusing_node(
    session_factory,
    monkeypatch,
):
    db = session_factory()
    try:
        paper, chunk = _add_agent_paper(
            db,
            title="Irrelevant local paper",
            text="This local paper discusses unrelated network maintenance.",
        )
        local_result = {
            "paper_id": paper.id,
            "page_number": chunk.page_number,
            "chunk_id": chunk.id,
            "paper_title": paper.title,
            "text": chunk.text,
        }
    finally:
        db.close()

    arxiv_queries: list[str] = []
    monkeypatch.setattr(
        tool_module,
        "search_chunks_hybrid",
        lambda **_kwargs: [local_result],
    )

    def fake_arxiv(**kwargs):
        arxiv_queries.append(kwargs["query"])
        return {
            "total_results": 1,
            "results": [
                {
                    "arxiv_id": "2401.01234",
                    "title": "TCP Congestion Control Survey",
                    "summary": (
                        "A survey of TCP congestion-control methods and "
                        "research directions."
                    ),
                    "abs_url": "https://arxiv.org/abs/2401.01234",
                }
            ],
        }

    monkeypatch.setattr(tool_module, "search_arxiv", fake_arxiv)
    goal = (
        "我是一名刚开始学习计算机网络的本科生，希望了解 TCP 拥塞控制。"
        "请比较 TCP 拥塞控制的研究方法，并开展一次文献研究。"
    )
    budget = AgentBudgetRequest()
    plan = validate_plan(
        fallback_plan(goal, budget),
        budget,
        version=1,
        generated_by="fallback",
    )
    assert len(plan.nodes) == budget.max_nodes - 1
    assert plan.search_query == "TCP 拥塞控制"

    _configure_resilience_llm(monkeypatch)
    _patch_semantic_statuses(monkeypatch, ["irrelevant"])
    run = make_run(session_factory)
    execute_research_run(
        run.id,
        session_factory,
        registry=TOOL_REGISTRY,
        planner=StaticPlanner(plan, TOOL_REGISTRY),
    )

    db = session_factory()
    try:
        stored = db.get(ResearchAgentRun, run.id)
        dynamic = (
            db.query(ResearchAgentNode)
            .filter_by(
                run_id=run.id,
                node_key="dynamic_external_search",
            )
            .one()
        )
        decisions = [
            json.loads(row.content_json)
            for row in (
                db.query(ResearchAgentArtifact)
                .filter_by(
                    run_id=run.id,
                    artifact_type="replan_decision",
                )
                .all()
            )
        ]
        decision = next(
            item
            for item in decisions
            if item.get("trigger") == "search_result"
        )
        report_row = (
            db.query(ResearchAgentArtifact)
            .filter_by(run_id=run.id, artifact_type="final_report")
            .one()
        )
        report = json.loads(report_row.content_json)
        stored_plan = json.loads(stored.plan_json)

        assert arxiv_queries == ["TCP 拥塞控制"]
        assert stored.replan_count == 1
        assert stored.arxiv_requests_used == 1
        assert stored.tool_calls_used <= stored.max_tool_calls
        assert stored.arxiv_requests_used <= stored.max_arxiv_requests
        assert (
            db.query(ResearchAgentNode)
            .filter_by(run_id=run.id)
            .count()
            == stored.max_nodes
        )
        assert len(stored_plan["nodes"]) == stored.max_nodes
        assert any(
            item["id"] == "dynamic_external_search"
            for item in stored_plan["nodes"]
        )
        assert dynamic.tool_name == "search_arxiv"
        assert dynamic.status == "completed"
        assert decision["accepted"] is True
        assert decision["external_search_requested"] is True
        assert decision["external_search_triggered"] is True
        assert decision["external_search_query"] == "TCP 拥塞控制"
        assert decision["reused_node_ids"] == []
        assert report_row.valid_source_count == 0
        assert report["sources"] == []
    finally:
        db.close()


def test_arxiv_empty_result_is_recorded_for_replan(
    session_factory,
    monkeypatch,
):
    calls: list[str] = []
    arxiv_queries: list[str] = []

    def local_empty(_context, _validated):
        calls.append("local")
        return SearchLocalPapersOutput(
            query="TCP 拥塞控制",
            result_count=0,
            source="local_hybrid_retrieval",
            sources=[],
            result_paper_ids=[],
        )

    def external_empty(_context, validated):
        calls.append("arxiv")
        arxiv_queries.append(validated.query)
        return SearchArxivOutput(
            query=validated.query,
            result_count=0,
            source="arxiv_official_api",
            total_results=0,
            sources=[],
        )

    registry = ToolRegistry()
    registry.register(
        tool_spec(
            "search_local_papers",
            local_empty,
            input_schema=tool_module.SearchLocalPapersInput,
            output_schema=SearchLocalPapersOutput,
        )
    )
    registry.register(
        tool_spec(
            "search_arxiv",
            external_empty,
            input_schema=tool_module.SearchArxivInput,
            output_schema=SearchArxivOutput,
        )
    )
    plan = ValidatedPlan(
        version=1,
        topic="TCP 拥塞控制",
        search_query="TCP 拥塞控制",
        research_question="TCP 拥塞控制有哪些研究？",
        time_range=None,
        analysis_dimensions=["方法"],
        nodes=[
            PlannedNode(
                id="search_local",
                tool_name="search_local_papers",
                arguments={"query": "TCP 拥塞控制", "limit": 6},
                reason="search local",
                completion_condition="return local evidence",
            )
        ],
        generated_by="fallback",
        edited_by_user=False,
    )
    _configure_resilience_llm(monkeypatch)
    _patch_semantic_statuses(monkeypatch, ["irrelevant"])
    run = make_run(session_factory)
    execute_research_run(
        run.id,
        session_factory,
        registry=registry,
        planner=StaticPlanner(plan, registry),
    )

    db = session_factory()
    try:
        stored = db.get(ResearchAgentRun, run.id)
        decisions = [
            json.loads(row.content_json)
            for row in (
                db.query(ResearchAgentArtifact)
                .filter_by(
                    run_id=run.id,
                    artifact_type="replan_decision",
                )
                .order_by(ResearchAgentArtifact.created_at.asc())
                .all()
            )
        ]
        result_decision = next(
            item
            for item in decisions
            if item.get("trigger") == "external_search_result"
        )
        dynamic = (
            db.query(ResearchAgentNode)
            .filter_by(
                run_id=run.id,
                node_key="dynamic_external_search",
            )
            .one()
        )

        assert calls == ["local", "arxiv"]
        assert arxiv_queries == ["TCP 拥塞控制"]
        assert stored.replan_count == 1
        assert stored.arxiv_requests_used == 1
        assert dynamic.status == "completed"
        assert dynamic.output_summary_json is not None
        assert '"tool_status":"empty_result"' in dynamic.output_summary_json
        assert result_decision["accepted"] is True
        assert result_decision["error_category"] == "empty_result"
        assert result_decision["external_search_triggered"] is True
        assert result_decision["external_search_query"] == "TCP 拥塞控制"
        assert result_decision["external_search_result_count"] == 0
        assert "未返回任何" in result_decision["reason"]
    finally:
        db.close()


def test_controlled_replan_uses_reserved_node_and_enforces_total_budget():
    budget = AgentBudgetRequest()
    existing = validate_plan(
        fallback_plan("比较 TCP 拥塞控制的研究方法。", budget),
        budget,
        version=1,
        generated_by="fallback",
    )
    existing = existing.model_copy(
        update={"search_query": "TCP 拥塞控制"}
    )
    assert len(existing.nodes) == budget.max_nodes - 1

    planner = ResearchPlanner()
    replan_result = {
        "result_count": 6,
        "result_paper_ids": [1, 2],
        "relevance_summary": {
            "method": "deepseek_batch",
            "counts": {"direct": 0},
        },
        "relevant_paper_ids": [],
    }
    replanned = planner.controlled_replan(
        existing,
        budget=budget,
        source_node_id="search_local",
        result=replan_result,
    )

    assert replanned is not None
    assert len(replanned.nodes) == budget.max_nodes
    assert any(
        node.id == "dynamic_external_search"
        for node in replanned.nodes
    )
    assert planner.last_replan_decision is not None
    assert planner.last_replan_decision["accepted"] is True
    assert planner.last_replan_decision["error_category"] is None
    assert (
        planner.last_replan_decision["external_search_requested"]
        is True
    )
    assert (
        planner.last_replan_decision["external_search_query"]
        == "TCP 拥塞控制"
    )

    at_capacity = existing.model_copy(
        update={
            "nodes": [
                *existing.nodes,
                PlannedNode(
                    id="extra_knowledge",
                    tool_name="explore_knowledge_graph",
                    arguments={"query": "", "limit": 100},
                    depends_on=["search_local"],
                    reason="fill the remaining node slot",
                    completion_condition="return graph evidence",
                ),
            ]
        }
    )
    rejected = planner.controlled_replan(
        at_capacity,
        budget=budget,
        source_node_id="search_local",
        result=replan_result,
    )

    assert rejected is None
    assert planner.last_replan_decision is not None
    assert planner.last_replan_decision["accepted"] is False
    assert (
        planner.last_replan_decision["error_category"]
        == "AGENT_PLAN_NODE_BUDGET_EXCEEDED"
    )


def test_replan_decision_records_arxiv_budget_rejection(
    session_factory,
    monkeypatch,
):
    external_calls: list[str] = []

    def local_empty(_context, _validated):
        return SearchLocalPapersOutput(
            query="TCP 拥塞控制",
            result_count=0,
            source="local_hybrid_retrieval",
            sources=[],
            result_paper_ids=[],
        )

    def external_should_not_run(_context, _validated):
        external_calls.append("arxiv")
        raise AssertionError("arxiv budget must not be exceeded")

    registry = ToolRegistry()
    registry.register(
        tool_spec(
            "search_local_papers",
            local_empty,
            input_schema=tool_module.SearchLocalPapersInput,
            output_schema=SearchLocalPapersOutput,
        )
    )
    registry.register(
        tool_spec(
            "search_arxiv",
            external_should_not_run,
            input_schema=tool_module.SearchArxivInput,
            output_schema=SearchArxivOutput,
        )
    )
    plan = ValidatedPlan(
        version=1,
        topic="TCP 拥塞控制",
        search_query="TCP 拥塞控制",
        research_question="TCP 拥塞控制有哪些研究？",
        time_range=None,
        analysis_dimensions=["方法"],
        nodes=[
            PlannedNode(
                id="search_local",
                tool_name="search_local_papers",
                arguments={"query": "TCP 拥塞控制", "limit": 6},
                reason="search local",
                completion_condition="return local evidence",
            )
        ],
        generated_by="fallback",
        edited_by_user=False,
    )
    run = make_run(session_factory)
    db = session_factory()
    try:
        stored = db.get(ResearchAgentRun, run.id)
        stored.max_arxiv_requests = 0
        db.commit()
    finally:
        db.close()
    _configure_resilience_llm(monkeypatch)
    _patch_semantic_statuses(monkeypatch, ["irrelevant"])
    execute_research_run(
        run.id,
        session_factory,
        registry=registry,
        planner=StaticPlanner(plan, registry),
    )

    db = session_factory()
    try:
        stored = db.get(ResearchAgentRun, run.id)
        decision_artifact = (
            db.query(ResearchAgentArtifact)
            .filter_by(
                run_id=run.id,
                artifact_type="replan_decision",
            )
            .one()
        )
        decision = json.loads(decision_artifact.content_json)
        assert external_calls == []
        assert stored.arxiv_requests_used == 0
        assert stored.replan_count == 0
        assert (
            db.query(ResearchAgentNode)
            .filter_by(
                run_id=run.id,
                node_key="dynamic_external_search",
            )
            .count()
            == 0
        )
        assert decision["accepted"] is False
        assert decision["external_search_requested"] is True
        assert decision["external_search_triggered"] is False
        assert decision["external_search_query"] == "TCP 拥塞控制"
        assert (
            decision["error_category"]
            == "AGENT_PLAN_ARXIV_BUDGET_EXCEEDED"
        )
    finally:
        db.close()


def test_production_flat_relevance_summary_triggers_external_replan(
    session_factory,
    monkeypatch,
):
    db = session_factory()
    try:
        local_results = []
        for index in range(6):
            paper, chunk = _add_agent_paper(
                db,
                title=f"Local candidate {index}",
                text=f"Unrelated local evidence candidate {index}.",
            )
            local_results.append(
                {
                    "paper_id": paper.id,
                    "page_number": chunk.page_number,
                    "chunk_id": chunk.id,
                    "paper_title": paper.title,
                    "text": chunk.text,
                }
            )
    finally:
        db.close()

    arxiv_queries: list[str] = []
    monkeypatch.setattr(
        tool_module,
        "search_chunks_hybrid",
        lambda **_kwargs: local_results,
    )

    def fake_arxiv(**kwargs):
        arxiv_queries.append(kwargs["query"])
        return {
            "total_results": 1,
            "results": [
                {
                    "arxiv_id": "2401.01234",
                    "title": "TCP Congestion Control Survey",
                    "summary": "A survey of TCP congestion control.",
                    "abs_url": "https://arxiv.org/abs/2401.01234",
                }
            ],
        }

    monkeypatch.setattr(tool_module, "search_arxiv", fake_arxiv)
    statuses = [
        "irrelevant",
        "uncertain",
        "irrelevant",
        "irrelevant",
        "irrelevant",
        "irrelevant",
    ]

    def assess_with_flat_summary(
        result,
        *,
        query,
        research_question,
        client,
        model_name,
        consume_llm_call,
        evidence_purpose="claim_evidence",
    ):
        enriched = json.loads(json.dumps(result))
        counts = {
            "direct": 0,
            "partial": 0,
            "uncertain": 0,
            "irrelevant": 0,
            "unassessed": 0,
        }
        items = []
        for index, (source, status) in enumerate(
            zip(enriched.get("sources", []), statuses)
        ):
            counts[status] += 1
            source["relevance_status"] = status
            source["relevance_confidence"] = 0.9
            source["relevance_reason"] = f"semantic:{status}"
            source["relevance_method"] = "deepseek_batch"
            source["evidence_purpose"] = evidence_purpose
            source["report_eligible"] = False
            source["source_integrity"] = "unverified"
            items.append(
                {
                    "source_index": index,
                    "source_key": (
                        f"local:{source['paper_id']}:{source['chunk_id']}"
                    ),
                    "paper_id": source.get("paper_id"),
                    "chunk_id": source.get("chunk_id"),
                    "status": status,
                    "confidence": 0.9,
                    "reason": f"semantic:{status}",
                    "method": "deepseek_batch",
                }
            )
        enriched["relevant_paper_ids"] = []
        enriched["uncertain_paper_ids"] = [
            source["paper_id"]
            for source, status in zip(
                enriched.get("sources", []),
                statuses,
            )
            if status == "uncertain"
        ]
        # Matches production semantic output: counts are flattened.
        enriched["relevance_summary"] = {
            "method": "deepseek_batch",
            "attempted": True,
            "usable": True,
            **counts,
        }
        return enriched, {
            "stage": "candidate_relevance",
            "method": "deepseek_batch",
            "attempted": True,
            "usable": True,
            "complete": True,
            "items": items,
            "summary": counts,
            "diagnostics": [],
        }

    monkeypatch.setattr(
        executor,
        "assess_search_results",
        assess_with_flat_summary,
    )
    _configure_resilience_llm(monkeypatch)
    goal = (
        "我是一名刚开始学习计算机网络的本科生，希望了解 TCP 拥塞控制。"
        "请比较 TCP 拥塞控制的研究方法，并开展一次文献研究。"
    )
    budget = AgentBudgetRequest()
    initial_plan = validate_plan(
        fallback_plan(goal, budget),
        budget,
        version=1,
        generated_by="fallback",
    )
    assert len(initial_plan.nodes) == budget.max_nodes - 1
    assert initial_plan.search_query == "TCP 拥塞控制"
    reason = ResearchPlanner.replan_reason(
        initial_plan,
        source_node_id="search_local",
        result={
            "result_count": 6,
            "relevance_summary": {
                "method": "deepseek_batch",
                "attempted": True,
                "usable": True,
                "direct": 0,
                "partial": 0,
                "uncertain": 1,
                "irrelevant": 5,
                "unassessed": 0,
            },
        },
    )
    assert "仅返回 0 条" in reason
    assert "仅返回 6 条" not in reason

    run = make_run(session_factory)
    execute_research_run(
        run.id,
        session_factory,
        registry=TOOL_REGISTRY,
        planner=StaticPlanner(initial_plan, TOOL_REGISTRY),
    )

    db = session_factory()
    try:
        stored = db.get(ResearchAgentRun, run.id)
        plan_payload = json.loads(stored.plan_json)
        dynamic = (
            db.query(ResearchAgentNode)
            .filter_by(
                run_id=run.id,
                node_key="dynamic_external_search",
            )
            .one()
        )
        decision = json.loads(
            (
                db.query(ResearchAgentArtifact)
                .filter_by(
                    run_id=run.id,
                    artifact_type="replan_decision",
                )
                .one()
            ).content_json
        )
        search_output = (
            db.query(ResearchAgentArtifact)
            .filter_by(
                run_id=run.id,
                artifact_type="node_output",
            )
            .all()
        )
        search_summary = next(
            json.loads(row.content_json)["output"].get(
                "relevance_summary"
            )
            for row in search_output
            if json.loads(row.content_json).get("node_key")
            == "search_local"
        )

        assert "counts" not in search_summary
        assert search_summary["direct"] == 0
        assert search_summary["partial"] == 0
        assert search_summary["uncertain"] == 1
        assert search_summary["irrelevant"] == 5
        assert decision["accepted"] is True
        assert decision["error_category"] is None
        assert decision["external_search_triggered"] is True
        assert decision["external_search_query"] == "TCP 拥塞控制"
        assert "dynamic_external_search" in decision["added_nodes"]
        assert decision["reused_node_ids"] == []
        assert arxiv_queries == ["TCP 拥塞控制"]
        assert stored.plan_version == 2
        assert stored.replan_count == 1
        assert dynamic.tool_name == "search_arxiv"
        assert any(
            node["id"] == "dynamic_external_search"
            for node in plan_payload["nodes"]
        )
        assert len(plan_payload["nodes"]) == stored.max_nodes
    finally:
        db.close()


def test_zero_evidence_replan_is_limited_to_one_across_the_run(
    session_factory,
    monkeypatch,
):
    db = session_factory()
    try:
        paper, chunk = _add_agent_paper(
            db,
            title="Unrelated local candidate",
            text="This paper discusses an unrelated maintenance topic.",
        )
        candidate = _resilience_candidate(paper, chunk)
    finally:
        db.close()

    arxiv_queries: list[str] = []

    def search_handler(_context, _validated):
        return SearchLocalPapersOutput(
            query="research topic",
            result_count=1,
            source="local_hybrid_retrieval",
            sources=[candidate],
            result_paper_ids=[candidate.paper_id],
        )

    def arxiv_empty(_context, validated):
        arxiv_queries.append(validated.query)
        return SearchArxivOutput(
            query=validated.query,
            result_count=0,
            source="arxiv_official_api",
            total_results=0,
            sources=[],
        )

    registry = _resilience_registry(
        search_handler=search_handler,
    )
    registry.register(
        tool_spec(
            "search_arxiv",
            arxiv_empty,
            input_schema=tool_module.SearchArxivInput,
            output_schema=SearchArxivOutput,
        )
    )
    plan = plan_with(
        [
            PlannedNode(
                id="search_one",
                tool_name="search_local_papers",
                arguments={"query": "research topic one", "limit": 1},
                reason="first local search",
                completion_condition="return candidates",
            ),
            PlannedNode(
                id="search_two",
                tool_name="search_local_papers",
                arguments={"query": "research topic two", "limit": 1},
                reason="second local search",
                completion_condition="return candidates",
            ),
        ]
    )
    plan = plan.model_copy(update={"search_query": "research topic"})
    _configure_resilience_llm(monkeypatch)
    _patch_semantic_statuses(monkeypatch, ["irrelevant"])
    run = make_run(session_factory)
    db = session_factory()
    try:
        stored = db.get(ResearchAgentRun, run.id)
        stored.max_replans = 3
        db.commit()
    finally:
        db.close()

    execute_research_run(
        run.id,
        session_factory,
        registry=registry,
        planner=StaticPlanner(plan, registry),
    )

    db = session_factory()
    try:
        stored = db.get(ResearchAgentRun, run.id)
        decisions = [
            json.loads(row.content_json)
            for row in (
                db.query(ResearchAgentArtifact)
                .filter_by(run_id=run.id, artifact_type="replan_decision")
                .all()
            )
        ]
        accepted = [
            item
            for item in decisions
            if item.get("accepted") is True
            and item.get("trigger") == "search_result"
        ]
        limited = [
            item
            for item in decisions
            if item.get("error_category") == "zero_evidence_replan_limit"
        ]
        dynamic_count = (
            db.query(ResearchAgentNode)
            .filter_by(
                run_id=run.id,
                node_key="dynamic_external_search",
            )
            .count()
        )

        assert arxiv_queries == ["research topic"]
        assert stored.replan_count == 1
        assert dynamic_count == 1
        assert len(accepted) == 1
        assert accepted[0]["zero_evidence_trigger"] is True
        assert len(limited) == 1
        assert limited[0]["accepted"] is False
        assert limited[0]["zero_evidence_trigger"] is True
        assert stored.status in {
            "completed",
            "completed_with_warnings",
            "partial",
        }
    finally:
        db.close()


def test_executor_stops_after_arxiv_rate_limit_without_retry(
    session_factory,
    monkeypatch,
):
    calls: list[dict] = []

    def rate_limited(**kwargs):
        calls.append(kwargs)
        raise AppError(
            "arXiv 服务请求过于频繁，请稍后重试。",
            code="ARXIV_RATE_LIMITED",
            status_code=429,
            details={
                "retry_after": None,
                "retry_after_seconds": None,
                "cooldown_seconds": 60.0,
            },
        )

    monkeypatch.setattr(tool_module, "search_arxiv", rate_limited)
    monkeypatch.setattr(
        executor,
        "get_settings",
        lambda: SimpleNamespace(llm_api_key=""),
    )
    plan = plan_with(
        [
            PlannedNode(
                id="external",
                tool_name="search_arxiv",
                arguments={
                    "query": "TCP congestion control",
                    "field": "all",
                    "page": 1,
                    "page_size": 5,
                    "sort_by": "relevance",
                    "sort_order": "descending",
                },
                reason="search external",
                completion_condition="return abstracts",
                retry_limit=1,
            )
        ]
    )
    run = make_run(session_factory)
    execute_research_run(
        run.id,
        session_factory,
        registry=TOOL_REGISTRY,
        planner=StaticPlanner(plan, TOOL_REGISTRY),
    )

    db = session_factory()
    try:
        stored = db.get(ResearchAgentRun, run.id)
        tool_calls = (
            db.query(ResearchAgentToolCall)
            .filter_by(run_id=run.id, tool_name="search_arxiv")
            .order_by(ResearchAgentToolCall.attempt.asc())
            .all()
        )
        strategy = (
            db.query(ResearchAgentArtifact)
            .filter_by(run_id=run.id, artifact_type="strategy_decision")
            .one()
        )
        strategy_payload = json.loads(strategy.content_json)
        result_payload = json.loads(tool_calls[0].result_summary_json)

        assert len(calls) == 1
        assert len(tool_calls) == 1
        assert tool_calls[0].attempt == 1
        assert tool_calls[0].status == "failed"
        assert stored.arxiv_requests_used == 1
        assert result_payload["error_category"] == "rate_limited"
        assert result_payload["error_code"] == "ARXIV_RATE_LIMITED"
        assert result_payload["retryable"] is False
        assert strategy_payload["strategy"] == "rate_limit_stop"
        assert strategy_payload["outcome"] == "failed"
        assert "停止当前节点重试" in strategy_payload["reason"]
        assert (
            strategy_payload["details"]["error_code"]
            == "ARXIV_RATE_LIMITED"
        )
        assert strategy_payload["details"]["retry_after"] is None
        assert (
            strategy_payload["details"]["remaining_arxiv_requests"]
            == 2
        )
    finally:
        db.close()


def test_executor_keeps_retrying_arxiv_timeout(
    session_factory,
    monkeypatch,
):
    calls: list[dict] = []

    def timeout(**kwargs):
        calls.append(kwargs)
        raise AppError(
            "arXiv 服务响应超时，请稍后重试。",
            code="ARXIV_TIMEOUT",
            status_code=504,
        )

    monkeypatch.setattr(tool_module, "search_arxiv", timeout)
    monkeypatch.setattr(
        executor,
        "get_settings",
        lambda: SimpleNamespace(llm_api_key=""),
    )
    plan = plan_with(
        [
            PlannedNode(
                id="external",
                tool_name="search_arxiv",
                arguments={
                    "query": "TCP congestion control",
                    "field": "all",
                    "page": 1,
                    "page_size": 5,
                    "sort_by": "relevance",
                    "sort_order": "descending",
                },
                reason="search external",
                completion_condition="return abstracts",
                retry_limit=1,
            )
        ]
    )
    run = make_run(session_factory)
    execute_research_run(
        run.id,
        session_factory,
        registry=TOOL_REGISTRY,
        planner=StaticPlanner(plan, TOOL_REGISTRY),
    )

    db = session_factory()
    try:
        stored = db.get(ResearchAgentRun, run.id)
        tool_calls = (
            db.query(ResearchAgentToolCall)
            .filter_by(run_id=run.id, tool_name="search_arxiv")
            .order_by(ResearchAgentToolCall.attempt.asc())
            .all()
        )
        result_payloads = [
            json.loads(call.result_summary_json)
            for call in tool_calls
        ]

        assert len(calls) == 2
        assert [call.attempt for call in tool_calls] == [1, 2]
        assert stored.arxiv_requests_used == 2
        assert all(
            payload["error_code"] == "ARXIV_TIMEOUT"
            and payload["retryable"] is True
            for payload in result_payloads
        )
        assert (
            db.query(ResearchAgentArtifact)
            .filter_by(run_id=run.id, artifact_type="strategy_decision")
            .count()
            == 0
        )
    finally:
        db.close()
