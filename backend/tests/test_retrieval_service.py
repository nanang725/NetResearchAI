import hashlib
import json
import logging
from unittest.mock import Mock

import pytest
from rank_bm25 import BM25Okapi
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.models.paper import Paper, PaperChunk
from app.services import retrieval_service
from app.api import papers as papers_api


@pytest.fixture()
def db(tmp_path):
    database_path = tmp_path / "retrieval-test.db"
    engine = create_engine(
        f"sqlite:///{database_path.as_posix()}",
        connect_args={"check_same_thread": False},
    )

    Base.metadata.create_all(bind=engine)
    test_session = sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
        future=True,
    )
    session = test_session()

    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _add_paper(db, title: str, texts: list[str]):
    file_hash = hashlib.sha256(title.encode("utf-8")).hexdigest()
    filename = f"{file_hash[:16]}.pdf"
    paper = Paper(
        title=title,
        file_hash=file_hash,
        original_filename=filename,
        stored_filename=filename,
        file_path=f"unused-{filename}",
        file_size=100,
        content_type="application/pdf",
        page_count=len(texts),
        char_count=sum(len(text) for text in texts),
        parse_status="parsed",
        index_status="indexed",
    )
    db.add(paper)
    db.flush()

    chunks = []
    for index, text in enumerate(texts):
        chunk = PaperChunk(
            paper_id=paper.id,
            page_number=index + 1,
            chunk_index=index,
            text=text,
        )
        db.add(chunk)
        chunks.append(chunk)

    db.commit()
    return paper, chunks


def _result(paper: Paper, chunk: PaperChunk, method: str, score: float = 1.0):
    return {
        "chunk_id": chunk.id,
        "paper_id": paper.id,
        "paper_title": paper.title,
        "page_number": chunk.page_number,
        "text": chunk.text,
        "retrieval_method": method,
        "retrieval_score": score,
    }


def _ranked_result(
    *,
    paper_id: int,
    chunk_id: int,
    page_number: int,
    score: float,
    bm25_score: float | None = None,
    vector_score: float | None = None,
):
    return {
        "chunk_id": chunk_id,
        "paper_id": paper_id,
        "paper_title": f"Paper {paper_id}",
        "page_number": page_number,
        "page_chunk_index": 0,
        "text": f"Evidence text for chunk {chunk_id}.",
        "content_type": "paragraph",
        "element_id": None,
        "retrieval_method": (
            "hybrid"
            if bm25_score is not None and vector_score is not None
            else "bm25"
            if bm25_score is not None
            else "vector"
        ),
        "retrieval_score": score,
        "retrieval_sources": (
            ["bm25", "vector"]
            if bm25_score is not None and vector_score is not None
            else ["bm25"]
            if bm25_score is not None
            else ["vector"]
        ),
        "bm25_rank": 1 if bm25_score is not None else None,
        "vector_rank": 1 if vector_score is not None else None,
        "bm25_score": bm25_score,
        "vector_score": vector_score,
    }


def test_tokenize_preserves_frequencies_without_word_bigram_double_count():
    english_tokens = retrieval_service.tokenize("network packet network")
    assert english_tokens.count("network") == 2

    chinese_tokens = retrieval_service.tokenize("拥塞控制")
    assert chinese_tokens.count("拥塞") == 1
    assert chinese_tokens.count("控制") == 1

    repeated_tokens = retrieval_service.tokenize("拥塞控制 拥塞控制")
    assert repeated_tokens.count("拥塞") == 2
    assert repeated_tokens.count("控制") == 2


def test_bm25_uses_repeated_query_term_frequency(db):
    single_use = (
        "The quasar protocol evaluates reliable network delivery and "
        "performance benchmarks in large distributed systems."
    )
    repeated_use = (
        "The quasar quasar quasar protocol evaluates reliable network "
        "delivery and performance in large systems."
    )
    distractors = [
        (
            "Optical scheduling improves storage throughput and reduces "
            "latency in distributed data centers."
        ),
        (
            "Database recovery preserves transaction consistency after "
            "failures in distributed storage systems."
        ),
        (
            "Compiler optimization vectorizes loops across independent "
            "registers in numeric kernels."
        ),
        (
            "Cache coherence coordinates writes between processor cores "
            "and memory controllers."
        ),
    ]
    paper, chunks = _add_paper(
        db,
        "Network Study",
        [
            distractors[0],
            single_use,
            distractors[1],
            repeated_use,
            distractors[2],
            distractors[3],
        ],
    )

    results = retrieval_service.search_chunks_bm25(
        db,
        "quasar",
        limit=2,
        paper_id=paper.id,
    )

    assert [item["chunk_id"] for item in results] == [
        chunks[3].id,
        chunks[1].id,
    ]


def test_select_results_globally_sorts_and_allows_multiple_from_same_paper():
    paper_results = {
        1: [
            _ranked_result(
                paper_id=1,
                chunk_id=101,
                page_number=7,
                score=0.9,
                bm25_score=8.0,
                vector_score=0.8,
            ),
            _ranked_result(
                paper_id=1,
                chunk_id=102,
                page_number=8,
                score=0.8,
                bm25_score=6.0,
                vector_score=0.7,
            ),
        ],
        2: [
            _ranked_result(
                paper_id=2,
                chunk_id=201,
                page_number=3,
                score=0.5,
                vector_score=0.4,
            )
        ],
        3: [
            _ranked_result(
                paper_id=3,
                chunk_id=301,
                page_number=9,
                score=0.1,
                bm25_score=1.0,
            )
        ],
    }

    selected = retrieval_service.select_diverse_paper_results(
        paper_results,
        limit=3,
    )

    assert [item["chunk_id"] for item in selected] == [101, 102, 201]
    assert [item["paper_id"] for item in selected] == [1, 1, 2]
    assert [item["retrieval_score"] for item in selected] == [0.9, 0.8, 0.5]
    assert selected[0]["page_number"] == 7
    assert selected[0]["bm25_score"] == 8.0
    assert selected[0]["vector_score"] == 0.8
    assert selected[1]["retrieval_sources"] == ["bm25", "vector"]


def test_select_results_deduplicates_chunk_and_returns_empty_when_no_candidates():
    lower = _ranked_result(
        paper_id=1,
        chunk_id=101,
        page_number=4,
        score=0.4,
        vector_score=0.2,
    )
    higher = {
        **lower,
        "retrieval_score": 0.8,
        "retrieval_method": "hybrid",
        "retrieval_sources": ["bm25", "vector"],
        "bm25_score": 3.0,
        "vector_score": 0.6,
    }

    selected = retrieval_service.select_diverse_paper_results(
        {
            1: [lower, higher],
            2: [],
        },
        limit=5,
    )

    assert len(selected) == 1
    assert selected[0]["chunk_id"] == 101
    assert selected[0]["page_number"] == 4
    assert selected[0]["retrieval_score"] == 0.8
    assert selected[0]["bm25_score"] == 3.0
    assert selected[0]["vector_score"] == 0.6
    assert retrieval_service.select_diverse_paper_results({}, limit=5) == []
    assert retrieval_service.select_diverse_paper_results(
        {1: [], 2: []},
        limit=5,
    ) == []


def test_all_paper_hybrid_search_uses_global_selection(
    db,
    monkeypatch,
):
    first, first_chunks = _add_paper(
        db,
        "First Paper",
        ["First paper sufficiently long body evidence text."],
    )
    second, second_chunks = _add_paper(
        db,
        "Second Paper",
        ["Second paper sufficiently long body evidence text."],
    )
    third, third_chunks = _add_paper(
        db,
        "Third Paper",
        ["Third paper sufficiently long body evidence text."],
    )
    first_chunk = first_chunks[0]
    second_chunk = second_chunks[0]
    third_chunk = third_chunks[0]

    bm25_mock = Mock(return_value=[
        _result(first, first_chunk, "bm25", 0.8),
        _result(second, second_chunk, "bm25", 0.7),
        _result(third, third_chunk, "bm25", 0.1),
    ])
    vector_mock = Mock(return_value=[
        _result(second, second_chunk, "vector", 0.91),
        _result(first, first_chunk, "vector", 0.72),
    ])

    monkeypatch.setattr(retrieval_service, "search_chunks_bm25", bm25_mock)
    monkeypatch.setattr(retrieval_service, "search_similar_chunks", vector_mock)

    results = retrieval_service.search_chunks_hybrid(
        db,
        "network evidence",
        limit=3,
    )

    assert bm25_mock.call_count == 1
    assert bm25_mock.call_args.kwargs["paper_id"] is None
    assert vector_mock.call_count == 1
    assert vector_mock.call_args.kwargs["paper_id"] is None
    assert [item["paper_id"] for item in results] == [
        second.id,
        first.id,
        third.id,
    ]
    assert results[0]["retrieval_score"] == results[1]["retrieval_score"]
    assert results[0]["vector_score"] > results[1]["vector_score"]
    assert set(results[0]) == {
        "chunk_id",
        "paper_id",
        "paper_title",
        "page_number",
        "page_chunk_index",
        "text",
        "content_type",
        "element_id",
        "retrieval_method",
        "retrieval_score",
        "retrieval_sources",
        "bm25_rank",
        "vector_rank",
        "bm25_score",
        "vector_score",
    }


def test_select_diverse_ranked_results_prefers_papers_then_fills_to_two():
    candidates = [
        _ranked_result(
            paper_id=1,
            chunk_id=11,
            page_number=1,
            score=0.9,
            vector_score=0.9,
        ),
        _ranked_result(
            paper_id=1,
            chunk_id=12,
            page_number=2,
            score=0.8,
            vector_score=0.8,
        ),
        _ranked_result(
            paper_id=1,
            chunk_id=13,
            page_number=3,
            score=0.7,
            vector_score=0.7,
        ),
        _ranked_result(
            paper_id=2,
            chunk_id=21,
            page_number=1,
            score=0.6,
            vector_score=0.6,
        ),
        _ranked_result(
            paper_id=2,
            chunk_id=22,
            page_number=2,
            score=0.5,
            vector_score=0.5,
        ),
    ]

    selected = retrieval_service.select_diverse_ranked_results(
        candidates,
        limit=10,
        max_per_paper=2,
    )

    assert [item["chunk_id"] for item in selected] == [11, 21, 12, 22]
    assert sum(item["paper_id"] == 1 for item in selected) == 2
    assert sum(item["paper_id"] == 2 for item in selected) == 2


def test_cross_paper_comparison_query_is_bounded_and_dimension_specific():
    subqueries = (
        retrieval_service.build_cross_paper_comparison_subqueries(
            "比较这些论文使用的主要方法和实验设置",
        )
    )

    assert len(subqueries) == retrieval_service.MAX_COMPARISON_SUBQUERIES
    assert [item["dimension"] for item in subqueries] == [
        "研究方法",
        "实验设置",
        "评估方式",
    ]
    assert all(
        item["query"].startswith("比较这些论文使用的主要方法和实验设置")
        for item in subqueries
    )
    assert len({item["query"] for item in subqueries}) == len(subqueries)
    assert retrieval_service.build_cross_paper_comparison_subqueries(
        "这篇论文使用了什么方法？"
    ) == []


def test_natural_language_local_library_comparison_builds_dimension_queries():
    query = (
        "请比较本地论文库中相关研究在技术方法和实验评价方面的差异，"
        "并指出各自的局限。"
    )

    subqueries = retrieval_service.build_cross_paper_comparison_subqueries(
        query,
        intent="comparative_analysis",
    )

    assert len(subqueries) == retrieval_service.MAX_COMPARISON_SUBQUERIES
    assert [item["dimension"] for item in subqueries] == [
        "研究方法",
        "实验设置",
        "评估方式",
    ]
    assert all(item["query"].startswith(query) for item in subqueries)
    assert retrieval_service.build_cross_paper_comparison_subqueries(
        "比较 TCP 和 UDP 的差异"
    ) == []
    assert retrieval_service.build_cross_paper_comparison_subqueries(
        "分析 Attention Is All You Need 内部不同注意力机制的区别"
    ) == []


def test_comparison_fusion_keeps_dimensions_and_deduplicates_chunks():
    method_text = (
        "The proposed algorithms introduce a wide variety of techniques "
        "that allow senders to detect loss events, congestion state, and "
        "route changes."
    )
    experiment_text = (
        "4. Methodology and evaluation setup In this section, we describe "
        "our experimental setup and methodologies used to conduct "
        "experiments. 4.1. Data collection In this paper, iperf3 (version "
        "3.2) is adopted as the main evaluation tool."
    )
    method = {
        "chunk_id": 1313,
        "paper_id": 14,
        "page_number": 1,
        "paper_title": "Host-to-Host Congestion Control for TCP",
        "text": method_text,
        "retrieval_method": "hybrid",
        "retrieval_score": 0.031,
        "retrieval_sources": ["bm25", "vector"],
        "bm25_rank": 2,
        "vector_rank": 3,
        "bm25_score": 3.0,
        "vector_score": 0.64,
    }
    experiment = {
        "chunk_id": 1126,
        "paper_id": 13,
        "page_number": 10,
        "paper_title": (
            "Extensive Evaluation on the Performance and Behaviour of TCP "
            "Congestion Control Protocols under Varied Network Scenarios"
        ),
        "text": experiment_text,
        "retrieval_method": "hybrid",
        "retrieval_score": 0.029,
        "retrieval_sources": ["bm25", "vector"],
        "bm25_rank": 1,
        "vector_rank": 2,
        "bm25_score": 4.0,
        "vector_score": 0.67,
    }

    fused = retrieval_service.fuse_comparison_results(
        [
            ("研究方法", [method, experiment]),
            ("实验设置", [experiment]),
        ],
        limit=retrieval_service.MAX_COMPARISON_CANDIDATES,
        max_per_paper=2,
    )

    assert {item["chunk_id"] for item in fused} == {1126, 1313}
    by_id = {item["chunk_id"]: item for item in fused}
    assert by_id[1313]["comparison_dimensions"] == [
        "研究方法",
    ]
    assert by_id[1126]["comparison_dimensions"] == [
        "研究方法",
        "实验设置",
    ]
    assert by_id[1313]["text"] == method_text
    assert by_id[1126]["page_number"] == 10
    assert by_id[1313]["retrieval_sources"] == ["bm25", "vector"]
    assert by_id[1126]["comparison_score"] > (
        by_id[1313]["comparison_score"]
    )


def test_search_api_keeps_result_contract(db, monkeypatch):
    paper, chunks = _add_paper(
        db,
        "API Contract Paper",
        ["Network evidence text long enough for retrieval output."],
    )
    payload = _ranked_result(
        paper_id=paper.id,
        chunk_id=chunks[0].id,
        page_number=1,
        score=0.03278689,
        bm25_score=0.8,
        vector_score=0.91,
    )
    monkeypatch.setattr(
        papers_api,
        "search_chunks_hybrid",
        Mock(return_value=[payload]),
    )

    response = papers_api.search_papers(q="network evidence", db=db)

    assert response.status_code == 200
    body = json.loads(response.body)
    assert body == {
        "success": True,
        "data": [payload],
        "error": None,
    }


def test_bm25_returns_single_matching_chunk_with_nonpositive_score(db):
    text = (
        "The quasar protocol improves reliable packet delivery in "
        "large computer networks."
    )
    paper, chunks = _add_paper(db, "Network Study", [text])
    document_tokens = retrieval_service.tokenize(f"{paper.title} {text}")
    query_tokens = retrieval_service.tokenize("quasar")
    bm25_score = float(
        BM25Okapi([document_tokens]).get_scores(query_tokens)[0]
    )

    assert bm25_score <= 0

    results = retrieval_service.search_chunks_bm25(
        db,
        "quasar",
        paper_id=paper.id,
    )

    assert [item["chunk_id"] for item in results] == [chunks[0].id]
    assert results[0]["retrieval_score"] == round(bm25_score, 6)


def test_bm25_keeps_chinese_tokenizer_hits_with_nonpositive_score(db):
    text = (
        "本文研究网络拥塞控制方法，并分析不同网络协议在数据包传输中的"
        "可靠性与性能。"
    )
    paper, chunks = _add_paper(db, "网络研究", [text])
    document_tokens = retrieval_service.tokenize(f"{paper.title} {text}")
    query_tokens = retrieval_service.tokenize("拥塞控制")
    bm25_score = float(
        BM25Okapi([document_tokens]).get_scores(query_tokens)[0]
    )

    assert bm25_score <= 0
    results = retrieval_service.search_chunks_bm25(
        db,
        "拥塞控制",
        paper_id=paper.id,
    )

    assert [item["chunk_id"] for item in results] == [chunks[0].id]
    assert results[0]["retrieval_score"] == round(bm25_score, 6)


def test_bm25_does_not_match_query_present_only_in_paper_title(db):
    text = (
        "This protocol improves reliable packet delivery in "
        "large computer networks."
    )
    paper = _add_paper(db, "Quasar Network Study", [text])[0]

    results = retrieval_service.search_chunks_bm25(
        db,
        "quasar",
        paper_id=paper.id,
    )

    assert results == []


def test_short_table_chunks_remain_retrievable():
    table_text = "A | B\n1 | 2"

    assert retrieval_service.is_non_body_chunk(table_text) is True
    assert retrieval_service.is_non_body_chunk(
        table_text,
        content_type="table",
    ) is False


def test_single_paper_keeps_bm25_results_when_vector_search_fails(
    db,
    monkeypatch,
    caplog,
):
    text = (
        "The quasar protocol improves reliable packet delivery in "
        "large computer networks."
    )
    paper, chunks = _add_paper(db, "Network Study", [text])

    monkeypatch.setattr(
        retrieval_service,
        "search_similar_chunks",
        Mock(side_effect=RuntimeError("simulated vector failure")),
    )
    with caplog.at_level(logging.WARNING):
        results = retrieval_service.search_chunks_hybrid(
            db,
            "quasar",
            paper_id=paper.id,
        )

    assert [item["chunk_id"] for item in results] == [chunks[0].id]
    assert results[0]["retrieval_method"] == "bm25"
    assert results[0]["retrieval_sources"] == ["bm25"]
    assert "Vector retrieval failed" in caplog.text
    assert "available channels=BM25" in caplog.text


def test_all_papers_keeps_bm25_results_when_vector_search_fails(
    db,
    monkeypatch,
):
    text = (
        "The quasar protocol improves reliable packet delivery in "
        "large computer networks."
    )
    paper, chunks = _add_paper(db, "Network Study", [text])

    monkeypatch.setattr(
        retrieval_service,
        "search_similar_chunks",
        Mock(side_effect=RuntimeError("simulated vector failure")),
    )

    results = retrieval_service.search_chunks_hybrid(db, "quasar")

    assert [item["chunk_id"] for item in results] == [chunks[0].id]
    assert results[0]["paper_id"] == paper.id
    assert results[0]["retrieval_method"] == "bm25"


def test_vector_results_survive_bm25_failure(db, monkeypatch, caplog):
    text = (
        "The quasar protocol improves reliable packet delivery in "
        "large computer networks."
    )
    paper, chunks = _add_paper(db, "Network Study", [text])
    vector_result = _result(paper, chunks[0], "vector")

    monkeypatch.setattr(
        retrieval_service,
        "search_chunks_bm25",
        Mock(side_effect=RuntimeError("simulated BM25 failure")),
    )
    monkeypatch.setattr(
        retrieval_service,
        "search_similar_chunks",
        Mock(return_value=[vector_result]),
    )
    with caplog.at_level(logging.WARNING):
        results = retrieval_service.search_chunks_hybrid(
            db,
            "quasar",
            paper_id=paper.id,
        )

    assert [item["chunk_id"] for item in results] == [chunks[0].id]
    assert results[0]["retrieval_method"] == "vector"
    assert results[0]["retrieval_sources"] == ["vector"]
    assert "BM25 retrieval failed" in caplog.text
    assert "available channels=vector" in caplog.text


def test_both_successful_channels_are_fused_with_rrf(db, monkeypatch):
    texts = [
        "The quasar protocol improves reliable packet delivery in networks.",
        "The nebula protocol improves congestion control in computer networks.",
        "The pulsar protocol improves scheduling of packets in large networks.",
    ]
    paper, chunks = _add_paper(db, "Network Study", texts)
    bm25_results = [
        _result(paper, chunks[0], "bm25"),
        _result(paper, chunks[1], "bm25"),
    ]
    vector_results = [
        _result(paper, chunks[0], "vector"),
        _result(paper, chunks[2], "vector"),
    ]
    monkeypatch.setattr(
        retrieval_service,
        "search_chunks_bm25",
        Mock(return_value=bm25_results),
    )
    monkeypatch.setattr(
        retrieval_service,
        "search_similar_chunks",
        Mock(return_value=vector_results),
    )

    results = retrieval_service.search_chunks_hybrid(
        db,
        "quasar",
        paper_id=paper.id,
    )

    assert [item["chunk_id"] for item in results] == [
        chunks[0].id,
        chunks[1].id,
        chunks[2].id,
    ]
    assert results[0]["retrieval_method"] == "hybrid"
    assert results[0]["retrieval_sources"] == ["bm25", "vector"]
    assert results[0]["retrieval_score"] == round(2 / 61, 8)
    assert set(results[0]) == {
        "chunk_id",
        "paper_id",
        "paper_title",
        "page_number",
        "page_chunk_index",
        "text",
        "content_type",
        "element_id",
        "retrieval_method",
        "retrieval_score",
        "retrieval_sources",
        "bm25_rank",
        "vector_rank",
        "bm25_score",
        "vector_score",
    }
    assert results[0]["content_type"] == "paragraph"
    assert results[0]["element_id"] is None
    assert results[1]["retrieval_method"] == "bm25"
    assert results[2]["retrieval_method"] == "vector"


def test_reference_chunks_are_filtered_from_both_channels(db, monkeypatch):
    body_text = (
        "The quasar protocol improves reliable packet delivery in "
        "large computer networks."
    )
    reference_text = (
        "References\n"
        "[1] Doe, A., et al. Quasar Networks, 2022, Journal of Networked "
        "Systems, Vol. 12, pp. 1-12."
    )
    paper, chunks = _add_paper(
        db,
        "Network Study",
        [body_text, reference_text],
    )
    assert retrieval_service.detect_reference_chunk_ids(db, paper.id) == {
        chunks[1].id
    }
    monkeypatch.setattr(
        retrieval_service,
        "search_similar_chunks",
        Mock(return_value=[
            _result(paper, chunks[0], "vector"),
            _result(paper, chunks[1], "vector"),
        ]),
    )

    results = retrieval_service.search_chunks_hybrid(
        db,
        "quasar",
        paper_id=paper.id,
    )

    assert [item["chunk_id"] for item in results] == [chunks[0].id]
    assert results[0]["retrieval_method"] == "hybrid"


def test_returns_empty_results_and_logs_when_both_channels_fail(
    db,
    monkeypatch,
    caplog,
):
    paper = _add_paper(
        db,
        "Network Study",
        [
            "The quasar protocol improves reliable packet delivery in "
            "large computer networks."
        ],
    )[0]

    monkeypatch.setattr(
        retrieval_service,
        "search_chunks_bm25",
        Mock(side_effect=RuntimeError("simulated BM25 failure")),
    )
    monkeypatch.setattr(
        retrieval_service,
        "search_similar_chunks",
        Mock(side_effect=RuntimeError("simulated vector failure")),
    )
    with caplog.at_level(logging.WARNING):
        results = retrieval_service.search_chunks_hybrid(
            db,
            "quasar",
            paper_id=paper.id,
        )

    assert results == []
    assert "BM25 retrieval failed" in caplog.text
    assert "Vector retrieval failed" in caplog.text
    assert "available channels=none" in caplog.text
