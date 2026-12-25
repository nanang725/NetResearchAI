from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import app.services.single_paper_analysis_service as analysis_module
import app.services.research_agent.tools as tools_module
from app.database import Base
from app.models.paper import Paper, PaperChunk
from app.schemas.research_agent import (
    SinglePaperAnalysisInput,
    SinglePaperAnalysisOutput,
)


@pytest.fixture()
def db(tmp_path):
    engine = create_engine(
        f"sqlite:///{(tmp_path / 'single-analysis.db').as_posix()}"
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, future=True)
    session = factory()
    paper = Paper(
        title="A Traceable Student AI Study",
        file_hash="b" * 64,
        original_filename="paper.pdf",
        stored_filename="paper.pdf",
        file_path="paper.pdf",
        file_size=100,
        page_count=1,
        char_count=100,
        parse_status="parsed",
        index_status="indexed",
    )
    session.add(paper)
    session.flush()
    chunk = PaperChunk(
        paper_id=paper.id,
        page_number=3,
        page_chunk_index=0,
        chunk_index=0,
        text=(
            "The paper reports that students experience both improved "
            "confidence and increased anxiety when using generative AI."
        ),
    )
    session.add(chunk)
    session.commit()
    session.info["paper_id"] = paper.id
    session.info["chunk_id"] = chunk.id
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _search_result(db) -> list[dict]:
    return [
        {
            "paper_id": db.info["paper_id"],
            "page_number": 3,
            "chunk_id": db.info["chunk_id"],
            "paper_title": "A Traceable Student AI Study",
            "text": (
                "The paper reports that students experience both improved "
                "confidence and increased anxiety when using generative AI."
            ),
        }
    ]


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
        self.calls = 0
        self.chat = SimpleNamespace(
            completions=SimpleNamespace(create=self.create)
        )

    def create(self, **_kwargs):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.response


def test_single_paper_analysis_keeps_real_citation_binding(db, monkeypatch):
    monkeypatch.setattr(
        analysis_module,
        "search_chunks_hybrid",
        lambda **_kwargs: _search_result(db),
    )
    client = _Client(
        _response(
            {
                "title": "Single-paper evidence analysis",
                "overview": (
                    "This analysis explains the paper using one traceable Chunk."
                ),
                "sections": [
                    {
                        "heading": "Dual psychological effect",
                        "content": (
                            "The paper reports improved confidence alongside "
                            "increased anxiety."
                        ),
                        "citation_ids": ["C1"],
                        "claim_kind": "paper_evidence",
                    }
                ],
                "limitations": "Only one Chunk was available.",
                "future_directions": [
                    {
                        "kind": "explicit",
                        "text": "Study both outcomes together.",
                        "citation_ids": ["C1"],
                    }
                ],
            }
        )
    )
    consumed = []

    result = analysis_module.generate_single_paper_analysis(
        db,
        paper_id=db.info["paper_id"],
        topic="student generative AI outcomes",
        client=client,
        model_name="test-model",
        consume_llm_call=lambda: consumed.append(True),
        max_attempts=1,
    )

    assert result["analysis_mode"] == "llm"
    assert result["selected_paper_ids"] == [db.info["paper_id"]]
    assert result["sources"][0]["chunk_id"] == db.info["chunk_id"]
    assert result["sources"][0]["page_number"] == 3
    assert result["analysis"]["sections"][0]["citation_ids"] == ["C1"]
    assert consumed == [True]


def test_analyze_paper_evidence_tool_preserves_citation_label(db, monkeypatch):
    monkeypatch.setattr(
        analysis_module,
        "search_chunks_hybrid",
        lambda **_kwargs: _search_result(db),
    )
    context = tools_module.ToolContext(
        db=db,
        run_id="single-paper-regression",
        node_id="analyze",
        cancel_check=lambda: False,
    )

    result = tools_module._analyze_paper_evidence(
        context,
        SinglePaperAnalysisInput(
            paper_id=db.info["paper_id"],
            topic="student generative AI outcomes",
            include_future_work=False,
        ),
    )

    assert isinstance(result, SinglePaperAnalysisOutput)
    assert len(result.sources) == 1
    source = result.sources[0]
    assert source.citation_label == "C1"
    assert source.title == "A Traceable Student AI Study"
    assert source.page_number == 3
    assert source.chunk_id == db.info["chunk_id"]
    assert source.excerpt == (
        "The paper reports that students experience both improved "
        "confidence and increased anxiety when using generative AI."
    )
    assert result.analysis["sections"][0]["citation_ids"] == ["C1"]


def test_invalid_single_analysis_citation_degrades_without_fabrication(
    db,
    monkeypatch,
):
    monkeypatch.setattr(
        analysis_module,
        "search_chunks_hybrid",
        lambda **_kwargs: _search_result(db),
    )
    client = _Client(
        _response(
            {
                "title": "Invalid citation analysis",
                "overview": "Overview.",
                "sections": [
                    {
                        "heading": "Unsupported claim",
                        "content": "This cites a nonexistent source.",
                        "citation_ids": ["C9"],
                        "claim_kind": "paper_evidence",
                    }
                ],
            }
        )
    )

    result = analysis_module.generate_single_paper_analysis(
        db,
        paper_id=db.info["paper_id"],
        topic="student generative AI outcomes",
        client=client,
        consume_llm_call=lambda: None,
        max_attempts=1,
    )

    assert result["analysis_mode"] == "deterministic"
    assert result["analysis"]["sections"][0]["citation_ids"] == ["C1"]
    assert result["analysis"]["sections"][0]["claim_kind"] == "paper_evidence"
    assert "原文证据（未改写）" in result["analysis"]["sections"][0]["content"]
    assert result["llm_diagnostics"][0]["failure_kind"] == (
        "citation_validation_error"
    )


def test_single_paper_llm_timeout_keeps_traceable_evidence(
    db,
    monkeypatch,
):
    monkeypatch.setattr(
        analysis_module,
        "search_chunks_hybrid",
        lambda **_kwargs: _search_result(db),
    )
    client = _Client(error=TimeoutError("API request timed out"))

    result = analysis_module.generate_single_paper_analysis(
        db,
        paper_id=db.info["paper_id"],
        topic="student generative AI outcomes",
        client=client,
        consume_llm_call=lambda: None,
        max_attempts=2,
    )

    assert result["analysis_mode"] == "deterministic"
    assert result["sources"][0]["paper_id"] == db.info["paper_id"]
    assert result["sources"][0]["chunk_id"] == db.info["chunk_id"]
    assert result["llm_diagnostics"][0]["failure_kind"] == "timeout"
