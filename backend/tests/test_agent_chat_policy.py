import hashlib
import json
import logging
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.models.paper import Paper
from app.services import llm_service


def _create_paper(
    session_factory,
    label: str = "enumeration-test",
) -> int:
    db = session_factory()
    try:
        file_hash = hashlib.sha256(label.encode("utf-8")).hexdigest()
        stored_filename = f"{file_hash[:16]}.pdf"
        paper = Paper(
            title=(
                "Enumeration Test Paper"
                if label == "enumeration-test"
                else f"Paper {label}"
            ),
            file_hash=file_hash,
            original_filename=f"{label}.pdf",
            stored_filename=stored_filename,
            file_path=f"unused-{stored_filename}",
            file_size=100,
            content_type="application/pdf",
            page_count=1,
            char_count=100,
            parse_status="parsed",
            index_status="indexed",
        )
        db.add(paper)
        db.commit()
        return paper.id
    finally:
        db.close()


def _comparison_context(paper_id: int, chunk_id: int) -> dict:
    return {
        "chunk_id": chunk_id,
        "paper_id": paper_id,
        "paper_title": f"Paper {paper_id}",
        "page_number": 1,
        "page_chunk_index": 0,
        "text": f"Evidence for paper {paper_id}.",
        "content_type": "paragraph",
        "element_id": None,
        "retrieval_method": "hybrid",
        "retrieval_score": 0.03,
        "retrieval_sources": ["bm25", "vector"],
        "bm25_rank": 1,
        "vector_rank": 1,
        "bm25_score": 1.0,
        "vector_score": 0.8,
    }


def _mock_comparison_postprocessing(monkeypatch, papers_api):
    def fuse_results(
        dimension_results,
        *,
        limit,
        max_per_paper,
    ):
        return [
            item
            for _, results in dimension_results
            for item in results
        ]

    fuse = Mock(
        side_effect=fuse_results
    )
    monkeypatch.setattr(
        papers_api,
        "fuse_comparison_results",
        fuse,
    )
    monkeypatch.setattr(
        papers_api,
        "filter_relevant_contexts",
        lambda **kwargs: kwargs["contexts"],
    )
    monkeypatch.setattr(
        papers_api,
        "generate_rag_answer",
        lambda **kwargs: "mock comparison answer",
    )
    return fuse


def _comparison_dimension_index(query: str) -> int:
    if "comparison methods evaluation results trade-offs" in query:
        return 0
    if "评估方式" in query:
        return 2
    if "实验设计" in query:
        return 1
    if "研究方法" in query:
        return 0
    raise AssertionError(f"无法识别比较维度：{query}")


@pytest.mark.parametrize(
    ("query", "single_paper", "expected_limit"),
    [
        (
            "请列出这篇论文中 Ping 命令的常见错误提示及其含义。",
            True,
            8,
        ),
        ("解释这篇论文的研究主题。", True, 5),
        ("这篇论文中有哪些错误提示？", False, 5),
    ],
    ids=["single-paper-enumeration", "single-paper-ordinary", "library-enumeration"],
)
def test_agent_chat_uses_expected_retrieval_limit(
    isolated_environment,
    monkeypatch,
    query,
    single_paper,
    expected_limit,
):
    import app.api.papers as papers_api

    client = isolated_environment["client"]
    search = Mock(return_value=[])
    monkeypatch.setattr(papers_api, "search_chunks_hybrid", search)

    params = {"query": query}
    if single_paper:
        params["paper_id"] = _create_paper(
            isolated_environment["session_factory"]
        )

    response = client.post("/api/papers/agent/chat", params=params)

    assert response.status_code == 200
    assert response.json()["success"] is True
    assert search.call_args_list[0].kwargs["limit"] == expected_limit
    assert search.call_args_list[1].kwargs["limit"] == max(
        10,
        min(16, expected_limit * 2),
    )
    assert search.call_count == 2


def test_general_knowledge_question_does_not_require_local_evidence(
    isolated_environment,
    monkeypatch,
):
    import app.api.papers as papers_api

    client = isolated_environment["client"]
    search = Mock(
        side_effect=AssertionError(
            "通用知识问题不应触发本地论文检索"
        )
    )
    generate_general = Mock(
        return_value="TCP 拥塞控制通过调节发送速率避免网络拥塞。"
    )
    monkeypatch.setattr(papers_api, "search_chunks_hybrid", search)
    monkeypatch.setattr(
        papers_api,
        "generate_general_knowledge_answer",
        generate_general,
    )

    response = client.post(
        "/api/papers/agent/chat",
        params={"query": "什么是 TCP 拥塞控制？"},
    )

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["knowledge_source"] == "generic_knowledge"
    assert data["contexts"] == []
    assert data["answer"].startswith("【通用知识解释（非论文证据）】")
    assert "第 " not in data["answer"]
    assert search.call_count == 0
    assert generate_general.call_count == 1


def test_explicit_general_mode_skips_local_retrieval_and_filtering(
    isolated_environment,
    monkeypatch,
):
    import app.api.papers as papers_api

    client = isolated_environment["client"]
    paper_id = _create_paper(
        isolated_environment["session_factory"],
        label="explicit-general-fallback",
    )
    search = Mock(
        side_effect=AssertionError("通用知识回答不应执行本地检索")
    )
    relevance_filter = Mock(
        side_effect=AssertionError("通用知识回答不应执行证据过滤")
    )
    generate_general = Mock(
        return_value="该论文的实验结论应结合原始实验条件理解。"
    )
    monkeypatch.setattr(papers_api, "search_chunks_hybrid", search)
    monkeypatch.setattr(
        papers_api,
        "filter_relevant_contexts",
        relevance_filter,
    )
    monkeypatch.setattr(
        papers_api,
        "generate_general_knowledge_answer",
        generate_general,
    )

    response = client.post(
        "/api/papers/agent/chat",
        params={
            "query": "什么是 TCP 拥塞控制？",
            "paper_id": paper_id,
            "answer_mode": "general_knowledge",
        },
    )

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["knowledge_source"] == "generic_knowledge"
    assert data["contexts"] == []
    assert data["is_relevant"] is False
    assert data["answer"].startswith("【通用知识解释（非论文证据）】")
    assert data["answer"].count("【通用知识解释（非论文证据）】") == 1
    assert any(
        "跳过本地论文检索" in step
        for step in data["steps"]
    )
    assert search.call_count == 0
    assert relevance_filter.call_count == 0
    assert generate_general.call_count == 1
    assert generate_general.call_args.kwargs["query"] == (
        "什么是 TCP 拥塞控制？"
    )
    assert generate_general.call_args.kwargs["material_context"] == []
    assert (
        generate_general.call_args.kwargs["local_materials_requested"]
        is False
    )


def test_general_material_mode_uses_candidates_without_strict_filter(
    isolated_environment,
    monkeypatch,
):
    import app.api.papers as papers_api

    client = isolated_environment["client"]
    first = _comparison_context(14, 1401)
    first["paper_title"] = "Host-to-Host Congestion Control for TCP"
    second = _comparison_context(18, 1801)
    second["paper_title"] = "BBR"
    search = Mock(return_value=[first, second])
    relevance_filter = Mock(
        side_effect=AssertionError("通用材料模式不得调用严格相关性过滤")
    )
    generate_general = Mock(
        return_value="两篇论文分别采用综述归纳和拥塞模型控制方法。"
    )
    monkeypatch.setattr(papers_api, "search_chunks_hybrid", search)
    monkeypatch.setattr(
        papers_api,
        "filter_relevant_contexts",
        relevance_filter,
    )
    monkeypatch.setattr(
        papers_api,
        "generate_general_knowledge_answer",
        generate_general,
    )
    query = "比较本地论文库中 TCP 拥塞控制相关论文的研究方法。"

    response = client.post(
        "/api/papers/agent/chat",
        params={
            "query": query,
            "answer_mode": "general_knowledge",
        },
    )

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["knowledge_source"] == "generic_knowledge"
    assert data["contexts"] == []
    assert data["is_relevant"] is False
    assert search.call_count == 1
    assert relevance_filter.call_count == 0
    assert generate_general.call_count == 1
    call = generate_general.call_args.kwargs
    assert call["query"] == query
    assert call["local_materials_requested"] is True
    assert [item["chunk_id"] for item in call["material_context"]] == [
        1401,
        1801,
    ]
    assert [item["paper_title"] for item in call["material_context"]] == [
        "Host-to-Host Congestion Control for TCP",
        "BBR",
    ]
    assert "候选论文材料" in " ".join(data["steps"])


def test_general_material_mode_reports_missing_local_materials(
    isolated_environment,
    monkeypatch,
):
    import app.api.papers as papers_api

    client = isolated_environment["client"]
    search = Mock(return_value=[])
    generate_general = Mock(
        side_effect=AssertionError("没有候选材料时不得伪称已总结论文")
    )
    monkeypatch.setattr(papers_api, "search_chunks_hybrid", search)
    monkeypatch.setattr(
        papers_api,
        "generate_general_knowledge_answer",
        generate_general,
    )

    response = client.post(
        "/api/papers/agent/chat",
        params={
            "query": "总结本地论文库中当前相关论文的核心观点。",
            "answer_mode": "general_knowledge",
        },
    )

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["knowledge_source"] == "generic_knowledge"
    assert data["contexts"] == []
    assert data["is_relevant"] is False
    assert "没有找到可用于分析" in data["answer"]
    assert "调整研究问题或检索范围" in data["answer"]
    assert search.call_count == 1
    assert generate_general.call_count == 0


def test_general_answer_prompt_uses_complete_question_and_candidate_materials(
    monkeypatch,
):
    client = Mock()
    client.chat.completions.create.return_value = SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(
                    content="候选材料显示该论文采用拥塞控制模型；"
                    "仅有一篇论文，无法完成跨论文比较。"
                )
            )
        ]
    )
    monkeypatch.setattr(
        llm_service,
        "get_settings",
        lambda: SimpleNamespace(llm_model_name="test-model"),
    )
    monkeypatch.setattr(
        llm_service,
        "get_llm_client",
        lambda: client,
    )
    question = "比较本地论文库中 TCP 拥塞控制相关论文的研究方法。"
    materials = [
        {
            "paper_id": 18,
            "paper_title": "BBR: Congestion-Based Congestion Control",
            "page_number": 5,
            "text": "BBR estimates bottleneck bandwidth and minimum RTT.",
        }
    ]

    answer = llm_service.generate_general_knowledge_answer(
        question,
        material_context=materials,
        local_materials_requested=True,
    )

    prompt = client.chat.completions.create.call_args.kwargs["messages"][1][
        "content"
    ]
    assert answer.startswith("【通用知识解释（非论文证据）】")
    assert question in prompt
    assert "BBR: Congestion-Based Congestion Control" in prompt
    assert "BBR estimates bottleneck bandwidth" in prompt
    assert "不要要求用户重新提供文章、段落或论文文本" in prompt
    assert "只涉及一篇论文时" in prompt
    assert "不得伪造论文内容、页码、编号引用" in prompt


def test_ordinary_general_prompt_does_not_ask_for_extra_material(monkeypatch):
    client = Mock()
    client.chat.completions.create.return_value = SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(
                    content="TCP 拥塞控制通过限制发送速率避免网络过载。"
                )
            )
        ]
    )
    monkeypatch.setattr(
        llm_service,
        "get_settings",
        lambda: SimpleNamespace(llm_model_name="test-model"),
    )
    monkeypatch.setattr(
        llm_service,
        "get_llm_client",
        lambda: client,
    )

    llm_service.generate_general_knowledge_answer(
        "什么是 TCP 拥塞控制？它主要解决什么问题？",
    )

    prompt = client.chat.completions.create.call_args.kwargs["messages"][1][
        "content"
    ]
    assert "什么是 TCP 拥塞控制？它主要解决什么问题？" in prompt
    assert "用户问题已经足够明确" in prompt
    assert "不要要求用户补充论文、文章、段落或额外文本" in prompt
    assert "候选论文材料" not in prompt


def test_default_mode_does_not_automatically_switch_to_general(
    isolated_environment,
    monkeypatch,
):
    import app.api.papers as papers_api

    client = isolated_environment["client"]
    search = Mock(return_value=[])
    generate_general = Mock(
        side_effect=AssertionError("默认模式不得自动切换通用知识")
    )
    monkeypatch.setattr(papers_api, "search_chunks_hybrid", search)
    monkeypatch.setattr(
        papers_api,
        "generate_general_knowledge_answer",
        generate_general,
    )

    response = client.post(
        "/api/papers/agent/chat",
        params={"query": "请总结该实验的准确率和指标。"},
    )

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["knowledge_source"] == "paper_evidence"
    assert data["contexts"] == []
    assert data["is_relevant"] is False
    assert search.call_count == 2
    assert generate_general.call_count == 0


def test_filter_zero_can_retry_with_explicit_general_mode(
    isolated_environment,
    monkeypatch,
):
    import app.api.papers as papers_api

    client = isolated_environment["client"]
    context = _comparison_context(14, 1401)
    search = Mock(return_value=[context])
    relevance_filter = Mock(return_value=[])
    generate_general = Mock(
        return_value="无需本地论文证据的通用解释。"
    )
    generate_rag = Mock(
        side_effect=AssertionError("证据被过滤后不得生成 RAG 回答")
    )
    monkeypatch.setattr(papers_api, "search_chunks_hybrid", search)
    monkeypatch.setattr(
        papers_api,
        "filter_relevant_contexts",
        relevance_filter,
    )
    monkeypatch.setattr(
        papers_api,
        "generate_general_knowledge_answer",
        generate_general,
    )
    monkeypatch.setattr(papers_api, "generate_rag_answer", generate_rag)
    query = "请分析 TCP 拥塞控制的实验结论。"

    rejected = client.post(
        "/api/papers/agent/chat",
        params={"query": query},
    )
    assert rejected.status_code == 200
    rejected_data = rejected.json()["data"]
    assert rejected_data["knowledge_source"] == "paper_evidence"
    assert rejected_data["contexts"] == []
    assert rejected_data["is_relevant"] is False

    fallback = client.post(
        "/api/papers/agent/chat",
        params={
            "query": query,
            "answer_mode": "general_knowledge",
        },
    )
    assert fallback.status_code == 200
    fallback_data = fallback.json()["data"]
    assert fallback_data["knowledge_source"] == "generic_knowledge"
    assert fallback_data["contexts"] == []
    assert fallback_data["answer"].startswith(
        "【通用知识解释（非论文证据）】"
    )
    assert search.call_count == 2
    assert relevance_filter.call_count == 1
    assert generate_general.call_count == 1
    assert generate_rag.call_count == 0


def test_insufficient_evidence_automatically_retries_with_expanded_query(
    isolated_environment,
    monkeypatch,
):
    import app.api.papers as papers_api

    client = isolated_environment["client"]
    first = _comparison_context(14, 1401)
    expanded = _comparison_context(18, 1801)
    search = Mock(side_effect=[[first], [expanded]])
    relevance_filter = Mock(
        side_effect=lambda **kwargs: [
            item
            for item in kwargs["contexts"]
            if item["chunk_id"] == 1801
        ]
    )
    generate_rag = Mock(return_value="扩大检索后找到 BBR 的研究方法证据。")
    monkeypatch.setattr(papers_api, "search_chunks_hybrid", search)
    monkeypatch.setattr(
        papers_api,
        "filter_relevant_contexts",
        relevance_filter,
    )
    monkeypatch.setattr(papers_api, "generate_rag_answer", generate_rag)

    response = client.post(
        "/api/papers/agent/chat",
        params={"query": "TCP 呢？"},
    )

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["is_relevant"] is True
    assert data["contexts"] == [expanded]
    assert search.call_count == 2
    assert relevance_filter.call_count == 2
    assert "congestion control" in search.call_args_list[1].kwargs["query"]
    assert any(
        "自动执行一次扩大本地检索" in step
        for step in data["steps"]
    )
    assert generate_rag.call_count == 1


def test_wide_search_performs_one_larger_mixed_retrieval(
    isolated_environment,
    monkeypatch,
):
    import app.api.papers as papers_api

    client = isolated_environment["client"]
    search = Mock(return_value=[])
    relevance_filter = Mock(
        side_effect=AssertionError("无候选时不应调用相关性过滤")
    )
    monkeypatch.setattr(papers_api, "search_chunks_hybrid", search)
    monkeypatch.setattr(
        papers_api,
        "filter_relevant_contexts",
        relevance_filter,
    )

    response = client.post(
        "/api/papers/agent/chat",
        params={
            "query": "现在的研究是不是还有问题？",
            "search_depth": "wide",
        },
    )

    assert response.status_code == 200
    data = response.json()["data"]
    assert search.call_count == 1
    call = search.call_args.kwargs
    assert call["limit"] == 12
    assert "limitations challenges open problems" in call["query"]
    assert "abstract introduction discussion conclusion" in call["query"]
    assert any("扩大检索" in step for step in data["steps"])
    assert data["contexts"] == []


def test_short_follow_up_uses_conversation_context_and_expands(
    isolated_environment,
    monkeypatch,
):
    import app.api.papers as papers_api

    client = isolated_environment["client"]
    search = Mock(return_value=[])
    monkeypatch.setattr(papers_api, "search_chunks_hybrid", search)

    response = client.post(
        "/api/papers/agent/chat",
        params={"query": "有什么不足？"},
        json=[
            {
                "role": "user",
                "content": "有哪些网络故障诊断论文？",
            },
            {
                "role": "assistant",
                "content": "MSADM 和 SADE 研究了网络故障诊断。",
            },
        ],
    )

    assert response.status_code == 200
    assert search.call_count == 2
    first_query = search.call_args_list[0].kwargs["query"]
    second_query = search.call_args_list[1].kwargs["query"]
    assert "有什么不足？" in first_query
    assert (
        "MSADM" in first_query
        or "网络故障诊断" in first_query
    )
    assert "limitations challenges open problems" in second_query


def test_agent_chat_emits_structured_retrieval_and_mode_logs(
    isolated_environment,
    monkeypatch,
    caplog,
):
    import app.api.papers as papers_api

    client = isolated_environment["client"]
    context = _comparison_context(14, 1401)
    monkeypatch.setattr(
        papers_api,
        "search_chunks_hybrid",
        Mock(return_value=[context]),
    )
    monkeypatch.setattr(
        papers_api,
        "filter_relevant_contexts",
        lambda **kwargs: kwargs["contexts"],
    )
    monkeypatch.setattr(
        papers_api,
        "generate_rag_answer",
        Mock(return_value="可核验回答"),
    )
    caplog.set_level(logging.INFO, logger="app.api.papers")

    response = client.post(
        "/api/papers/agent/chat",
        params={"query": "分析 TCP 拥塞控制的建模方法。"},
    )

    assert response.status_code == 200
    logs = "\n".join(
        record.getMessage()
        for record in caplog.records
    )
    assert "stage=request" in logs
    assert "分析 TCP 拥塞控制的建模方法" in logs
    assert "stage=local_retrieval" in logs
    assert "executed=True" in logs
    assert "candidate_papers=1" in logs
    assert "candidate_chunks=1" in logs
    assert "stage=local_filter" in logs
    assert "accepted_chunks=1" in logs
    assert "stage=retrieval_summary" in logs
    assert "stage=deepseek_call" in logs
    assert "purpose='local_evidence_rag'" in logs
    assert "stage=response" in logs
    assert "final_mode='local_evidence'" in logs


def test_answer_mode_rejects_unknown_values(
    isolated_environment,
):
    client = isolated_environment["client"]

    response = client.post(
        "/api/papers/agent/chat",
        params={
            "query": "解释 TCP 拥塞控制。",
            "answer_mode": "another-provider",
        },
    )

    assert response.status_code == 422

    invalid_depth = client.post(
        "/api/papers/agent/chat",
        params={
            "query": "解释 TCP 拥塞控制。",
            "search_depth": "unbounded",
        },
    )
    assert invalid_depth.status_code == 422


def test_general_answer_failure_propagates_real_error(
    isolated_environment,
    monkeypatch,
):
    import app.api.papers as papers_api
    from app.core.exceptions import AppError

    client = isolated_environment["client"]
    monkeypatch.setattr(
        papers_api,
        "generate_general_knowledge_answer",
        Mock(
            side_effect=AppError(
                "DeepSeek 通用知识回答暂时不可用。",
                code="LLM_ERROR",
                status_code=503,
            )
        ),
    )

    response = client.post(
        "/api/papers/agent/chat",
        params={
            "query": "解释 TCP 拥塞控制。",
            "answer_mode": "general_knowledge",
        },
    )

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "LLM_ERROR"
    assert "暂时不可用" in response.json()["error"]["message"]


def test_summary_question_uses_partial_local_evidence_without_general_switch(
    isolated_environment,
    monkeypatch,
):
    import app.api.papers as papers_api

    client = isolated_environment["client"]
    first = _comparison_context(1, 101)
    first["paper_title"] = "First Related Paper"
    second = _comparison_context(2, 201)
    second["paper_title"] = "Second Related Paper"
    search = Mock(return_value=[first, second])
    relevance_filter = Mock(return_value=[first])
    generate_rag = Mock(
        return_value=(
            "当前证据确认第一篇论文研究了网络拥塞问题；"
            "其余研究问题当前证据不足。"
        )
    )
    generate_general = Mock(
        side_effect=AssertionError("存在有效本地证据时不得切换通用知识")
    )
    monkeypatch.setattr(papers_api, "search_chunks_hybrid", search)
    monkeypatch.setattr(
        papers_api,
        "filter_relevant_contexts",
        relevance_filter,
    )
    monkeypatch.setattr(papers_api, "generate_rag_answer", generate_rag)
    monkeypatch.setattr(
        papers_api,
        "generate_general_knowledge_answer",
        generate_general,
    )

    response = client.post(
        "/api/papers/agent/chat",
        params={
            "query": (
                "请概括本地论文库中当前检索到的相关论文分别研究了"
                "什么问题、采用了什么方法，并总结能够从论文证据中"
                "确认的主要观点。"
            )
        },
    )

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["knowledge_source"] == "paper_evidence"
    assert data["is_relevant"] is True
    assert data["contexts"] == [first]
    assert "第一篇论文" in data["answer"]
    assert generate_rag.call_count == 1
    assert generate_general.call_count == 0


def test_single_paper_comparison_cannot_claim_cross_paper_synthesis(
    isolated_environment,
    monkeypatch,
):
    import app.api.papers as papers_api

    client = isolated_environment["client"]
    context = _comparison_context(10, 1001)
    context["paper_title"] = "B2G-Agent"
    context["text"] = "The paper reports an ablation experiment and latency."
    search = Mock(return_value=[context])
    monkeypatch.setattr(papers_api, "search_chunks_hybrid", search)
    monkeypatch.setattr(
        papers_api,
        "filter_relevant_contexts",
        lambda **kwargs: kwargs["contexts"],
    )
    generate_rag = Mock(return_value="该论文采用多智能体方法并报告性能指标。")
    monkeypatch.setattr(papers_api, "generate_rag_answer", generate_rag)

    response = client.post(
        "/api/papers/agent/chat",
        params={"query": "比较研究方法"},
    )

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["intent"] == "comparative_analysis"
    assert data["contexts"] == [context]
    assert data["is_relevant"] is True
    assert "只有《B2G-Agent》一篇论文" in data["answer"]
    assert "当前证据不足以进行跨论文比较" in data["answer"]
    assert generate_rag.call_args.kwargs["intent"] == "comparative_analysis"
    assert generate_rag.call_args.kwargs["contexts"] == [context]
    assert any(
        "跳过跨论文比较" in step
        and "跨论文比较检索" not in step
        for step in data["steps"]
    )


def test_comparison_prompt_names_papers_and_keeps_metric_and_source_boundaries():
    contexts = [
        _comparison_context(14, 1401),
        _comparison_context(18, 1801),
    ]
    contexts[0]["paper_title"] = "Host-to-Host Congestion Control for TCP"
    contexts[1]["paper_title"] = "BBR"
    contexts[0]["comparison_dimensions"] = ["研究方法"]
    contexts[1]["comparison_dimensions"] = ["研究方法"]

    comparison_prompt = llm_service.build_rag_prompt(
        "比较这两篇论文的研究方法",
        contexts,
        intent="comparative_analysis",
    )
    single_context = {
        key: value
        for key, value in contexts[0].items()
        if key != "comparison_dimensions"
    }
    single_paper_prompt = llm_service.build_rag_prompt(
        "比较研究方法",
        [single_context],
        intent="comparative_analysis",
    )

    assert "Host-to-Host Congestion Control for TCP" in comparison_prompt
    assert "BBR" in comparison_prompt
    assert "不得只凭单篇论文的消融实验" in comparison_prompt
    assert "当前仅检索到一篇论文的有效证据，无法完成跨论文比较" in (
        single_paper_prompt
    )
    assert "必须区分论文实际使用的评价指标、优化目标、机制变量" in (
        single_paper_prompt
    )
    assert "不得把综述引用的其他" in single_paper_prompt
    assert "区分作者原文提出的局限或未来方向" in single_paper_prompt
    assert "先直接回答能够确认的内容" in single_paper_prompt


def test_summary_filter_prompt_allows_complementary_evidence(monkeypatch):
    contexts = [
        {
            "chunk_id": 101,
            "paper_id": 1,
            "paper_title": "Paper One",
            "page_number": 2,
            "text": "The paper studies network congestion and proposes a method.",
        },
        {
            "chunk_id": 102,
            "paper_id": 1,
            "paper_title": "Paper One",
            "page_number": 5,
            "text": "Experiments show lower latency than the baseline.",
        },
    ]
    client = _mock_structured_filter_client(
        monkeypatch,
        [
            {
                "index": 0,
                "relevant": True,
                "reason": "Supports the research problem and method.",
                "supported_dimensions": ["研究问题", "研究方法"],
            },
            {
                "index": 1,
                "relevant": True,
                "reason": "Supports the reported finding.",
                "supported_dimensions": ["主要观点"],
            },
        ],
    )

    filtered = llm_service.filter_relevant_contexts(
        "总结本地论文库中相关论文的研究问题和主要观点",
        contexts,
    )

    assert [item["chunk_id"] for item in filtered] == [101, 102]
    prompt = client.chat.completions.create.call_args.kwargs["messages"][1][
        "content"
    ]
    assert "总结类问题补充判断" in prompt
    assert "不得要求单条证据独立" in prompt


def test_mixed_question_keeps_general_explanation_and_paper_evidence_separate(
    isolated_environment,
    monkeypatch,
):
    import app.api.papers as papers_api

    client = isolated_environment["client"]
    paper_id = _create_paper(
        isolated_environment["session_factory"],
        label="mixed-tcp",
    )
    context = _comparison_context(paper_id, paper_id * 100 + 1)
    context["paper_title"] = "TCP Congestion Control Study"
    context["text"] = (
        "The local paper evaluates a loss-based TCP congestion control method."
    )
    search = Mock(return_value=[context])
    filter_contexts = Mock(return_value=[context])
    generate_general = Mock(
        return_value="TCP 拥塞控制是调节发送速率的一种传输层机制。"
    )
    generate_rag = Mock(
        return_value=(
            "【通用知识解释（非论文证据）】\n"
            "TCP 拥塞控制是调节发送速率的一种传输层机制。\n\n"
            "【本地论文研究情况（仅依据本地论文证据）】\n"
            "本地论文评估了一种基于丢包的拥塞控制方法 [1]。"
        )
    )
    monkeypatch.setattr(papers_api, "search_chunks_hybrid", search)
    monkeypatch.setattr(
        papers_api,
        "filter_relevant_contexts",
        filter_contexts,
    )
    monkeypatch.setattr(
        papers_api,
        "generate_general_knowledge_answer",
        generate_general,
    )
    monkeypatch.setattr(papers_api, "generate_rag_answer", generate_rag)

    response = client.post(
        "/api/papers/agent/chat",
        params={
            "query": (
                "请解释什么是 TCP 拥塞控制，"
                "并总结本地论文中的研究情况。"
            )
        },
    )

    assert response.status_code == 200
    data = response.json()["data"]
    general_index = data["answer"].index(
        "【通用知识解释（非论文证据）】"
    )
    paper_index = data["answer"].index(
        "【本地论文研究情况（仅依据本地论文证据）】"
    )
    assert general_index < paper_index
    assert data["knowledge_source"] == "paper_evidence"
    assert data["contexts"] == [context]
    assert generate_general.call_count == 0
    assert generate_rag.call_count == 1
    assert generate_rag.call_args.kwargs["contexts"] == [context]
    assert generate_rag.call_args.kwargs["mixed_knowledge"] is True
    assert generate_rag.call_args.kwargs["query"] == (
        "请解释什么是 TCP 拥塞控制，"
        "并总结本地论文中的研究情况。"
    )
    assert (
        generate_rag.call_args.kwargs["paper_query"]
        == "总结本地论文中的研究情况"
    )
    assert "本地论文" in filter_contexts.call_args.kwargs["query"]


def test_mixed_question_without_local_evidence_answers_concept_and_states_gap(
    isolated_environment,
    monkeypatch,
):
    import app.api.papers as papers_api

    client = isolated_environment["client"]
    monkeypatch.setattr(
        papers_api,
        "search_chunks_hybrid",
        Mock(return_value=[]),
    )
    generate_general = Mock(
        return_value="TCP 拥塞控制用于避免发送速率超过网络承载能力。"
    )
    generate_rag = Mock(
        side_effect=AssertionError("无本地证据时不得生成论文结论")
    )
    monkeypatch.setattr(
        papers_api,
        "generate_general_knowledge_answer",
        generate_general,
    )
    monkeypatch.setattr(papers_api, "generate_rag_answer", generate_rag)

    response = client.post(
        "/api/papers/agent/chat",
        params={
            "query": (
                "请解释什么是 TCP 拥塞控制，"
                "并总结本地论文中的研究情况。"
            )
        },
    )

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["answer"].startswith("【通用知识解释（非论文证据）】")
    assert "【本地论文研究情况（仅依据本地论文证据）】" in data["answer"]
    assert "没有检索到" in data["answer"]
    assert data["contexts"] == []
    assert data["is_relevant"] is False
    assert generate_rag.call_count == 0


def test_single_paper_question_keeps_other_papers_out_of_evidence(
    isolated_environment,
    monkeypatch,
):
    import app.api.papers as papers_api

    client = isolated_environment["client"]
    session_factory = isolated_environment["session_factory"]
    paper_id = _create_paper(session_factory, label="selected-paper")
    other_paper_id = _create_paper(session_factory, label="other-paper")
    selected_context = _comparison_context(paper_id, 701)
    other_context = _comparison_context(other_paper_id, 702)
    search = Mock(return_value=[selected_context, other_context])
    monkeypatch.setattr(papers_api, "search_chunks_hybrid", search)
    monkeypatch.setattr(
        papers_api,
        "filter_relevant_contexts",
        lambda **kwargs: kwargs["contexts"],
    )
    monkeypatch.setattr(
        papers_api,
        "generate_rag_answer",
        lambda **kwargs: "单篇论文回答",
    )

    response = client.post(
        "/api/papers/agent/chat",
        params={
            "query": "请根据这篇论文总结研究方法。",
            "paper_id": paper_id,
        },
    )

    assert response.status_code == 200
    data = response.json()["data"]
    assert search.call_args.kwargs["paper_id"] == paper_id
    assert data["contexts"] == [selected_context]
    assert {
        item["paper_id"] for item in data["contexts"]
    } == {paper_id}


def test_title_in_query_resolves_paper_id_and_scopes_retrieval(
    isolated_environment,
    monkeypatch,
):
    import app.api.papers as papers_api

    client = isolated_environment["client"]
    session_factory = isolated_environment["session_factory"]
    paper_id = _create_paper(
        session_factory,
        label="attention-title",
    )
    other_paper_id = _create_paper(
        session_factory,
        label="other-title",
    )
    db = session_factory()
    try:
        db.get(Paper, paper_id).title = "Attention Is All You Need"
        db.get(Paper, other_paper_id).title = "Unrelated Network Survey"
        db.commit()
    finally:
        db.close()

    selected_context = _comparison_context(paper_id, 711)
    other_context = _comparison_context(other_paper_id, 712)
    search = Mock(return_value=[other_context, selected_context])
    monkeypatch.setattr(papers_api, "search_chunks_hybrid", search)
    monkeypatch.setattr(
        papers_api,
        "filter_relevant_contexts",
        lambda **kwargs: kwargs["contexts"],
    )
    monkeypatch.setattr(
        papers_api,
        "generate_rag_answer",
        lambda **kwargs: "指定论文回答",
    )

    response = client.post(
        "/api/papers/agent/chat",
        params={
            "query": (
                "分析 Attention Is All You Need 内部不同注意力机制的区别"
            )
        },
    )

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["intent"] == "paper_qa"
    assert search.call_count == 1
    assert all(
        call.kwargs["paper_id"] == paper_id
        for call in search.call_args_list
    )
    assert data["contexts"] == [selected_context]
    assert {
        item["paper_id"] for item in data["contexts"]
    } == {paper_id}
    assert any(
        f"paper_id={paper_id}" in step
        and "Attention Is All You Need" in step
        for step in data["steps"]
    )
    assert all(
        "跨论文比较检索" not in step
        for step in data["steps"]
    )


def test_explicit_paper_id_prevents_cross_paper_subqueries(
    isolated_environment,
    monkeypatch,
):
    import app.api.papers as papers_api

    client = isolated_environment["client"]
    paper_id = _create_paper(
        isolated_environment["session_factory"],
        label="explicit-single-scope",
    )
    context = _comparison_context(paper_id, 721)
    search = Mock(return_value=[context])
    monkeypatch.setattr(papers_api, "search_chunks_hybrid", search)
    monkeypatch.setattr(
        papers_api,
        "filter_relevant_contexts",
        lambda **kwargs: kwargs["contexts"],
    )
    monkeypatch.setattr(
        papers_api,
        "generate_rag_answer",
        lambda **kwargs: "单篇范围回答",
    )

    response = client.post(
        "/api/papers/agent/chat",
        params={
            "query": "请比较本地论文库中相关研究的方法差异",
            "paper_id": paper_id,
        },
    )

    assert response.status_code == 200
    data = response.json()["data"]
    assert search.call_count == 2
    assert all(
        call.kwargs["paper_id"] == paper_id
        for call in search.call_args_list
    )
    assert data["contexts"] == [context]
    assert all(
        "跨论文比较检索" not in step
        for step in data["steps"]
    )


def test_attention_paper_multidimensional_question_uses_broad_page_coverage(
    isolated_environment,
    monkeypatch,
):
    import app.api.papers as papers_api

    client = isolated_environment["client"]
    paper_id = _create_paper(
        isolated_environment["session_factory"],
        label="attention-dimensions",
    )
    db = isolated_environment["session_factory"]()
    try:
        db.get(Paper, paper_id).title = "Attention Is All You Need"
        db.commit()
    finally:
        db.close()
    by_dimension = []

    def search_by_dimension(**kwargs):
        query = kwargs["query"]
        if "评估指标" in query:
            dimension, dimension_index = "评估指标", 4
        elif "实验设置" in query:
            dimension, dimension_index = "实验设置", 3
        elif "核心机制" in query:
            dimension, dimension_index = "核心机制", 2
        elif "模型架构" in query:
            dimension, dimension_index = "模型架构", 1
        else:
            dimension, dimension_index = "研究方法", 0
        by_dimension.append(dimension)
        contexts = []
        for rank in range(2):
            context = _comparison_context(
                paper_id,
                (dimension_index + 1) * 100 + rank,
            )
            context["page_number"] = dimension_index * 2 + rank + 1
            contexts.append(context)
        return contexts

    search = Mock(side_effect=search_by_dimension)
    monkeypatch.setattr(papers_api, "search_chunks_hybrid", search)
    monkeypatch.setattr(
        papers_api,
        "filter_relevant_contexts",
        lambda **kwargs: kwargs["contexts"],
    )
    generated_contexts = []

    def fake_rag(**kwargs):
        generated_contexts.extend(kwargs["contexts"])
        return "多维度论文回答"

    monkeypatch.setattr(papers_api, "generate_rag_answer", fake_rag)

    response = client.post(
        "/api/papers/agent/chat",
        params={
            "query": (
                "请介绍 Attention Is All You Need 的方法、架构、"
                "核心机制、实验和指标。"
            ),
            "paper_id": paper_id,
        },
    )

    assert response.status_code == 200
    assert search.call_count == 5
    assert all(
        call.kwargs["paper_id"] == paper_id
        for call in search.call_args_list
    )
    assert set(by_dimension) == {
        "研究方法",
        "模型架构",
        "核心机制",
        "实验设置",
        "评估指标",
    }
    assert all(
        "Attention Is All You Need" in call.kwargs["query"]
        for call in search.call_args_list
    )
    assert len(response.json()["data"]["contexts"]) == 10
    assert len(generated_contexts) == 10
    assert len({
        item["page_number"] for item in response.json()["data"]["contexts"]
    }) == 10
    assert generated_contexts == response.json()["data"]["contexts"]


@pytest.mark.parametrize(
    "query",
    [
        "列出常见问题",
        "列举主要方法",
        "有哪些错误提示",
        "列出全部类型",
        "列出所有原因",
        "常见类型是什么",
    ],
)
def test_enumeration_query_markers(query):
    assert llm_service.is_enumeration_query(query)


def _mock_filter_client(monkeypatch, relevant_indices):
    client = Mock()
    response = SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(
                    content=json.dumps(
                        {"relevant_indices": relevant_indices}
                    )
                )
            )
        ]
    )
    client.chat.completions.create.return_value = response
    monkeypatch.setattr(
        llm_service,
        "get_settings",
        lambda: SimpleNamespace(llm_model_name="test-model"),
    )
    monkeypatch.setattr(llm_service, "get_llm_client", lambda: client)
    return client


def _mock_structured_filter_client(monkeypatch, judgments):
    client = Mock()
    response = SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(
                    content=json.dumps(
                        {"judgments": judgments},
                        ensure_ascii=False,
                    )
                )
            )
        ]
    )
    client.chat.completions.create.return_value = response
    monkeypatch.setattr(
        llm_service,
        "get_settings",
        lambda: SimpleNamespace(llm_model_name="test-model"),
    )
    monkeypatch.setattr(llm_service, "get_llm_client", lambda: client)
    return client


@pytest.mark.parametrize("retain_bbr", [True, False])
def test_comparison_filter_keeps_partial_dimension_evidence(
    monkeypatch,
    retain_bbr,
):
    contexts = [
        {
            "chunk_id": 1119,
            "paper_id": 13,
            "paper_title": "TCP Congestion Control Evaluation",
            "page_number": 8,
            "text": (
                "gories according to their feedbacks: loss-based, "
                "delay-based, loss-delay-based (hybrid-based) and "
                "Bandwidth-Delay-Product-based (BDP-based). Loss-based CC "
                "protocols, such as NewReno and CUBIC, take packet loss as "
                "the signal of network congestion."
            ),
        },
        {
            "chunk_id": 1333,
            "paper_id": 14,
            "paper_title": "Host-to-Host Congestion Control for TCP",
            "page_number": 2,
            "text": (
                "The indirect approaches combine various loss-based and "
                "delay-based ideas to create"
            ),
        },
        {
            "chunk_id": 926,
            "paper_id": 11,
            "paper_title": "BBR: Congestion-Based Congestion Control",
            "page_number": 1,
            "text": (
                "These problems result from a design choice made when TCP "
                "congestion control was created in the 1980s— interpreting "
                "packet loss as “congestion.” Today TCP’s loss-based "
                "congestion control—even with"
            ),
        },
        {
            "chunk_id": 1068,
            "paper_id": 12,
            "paper_title": "CUBIC TCP",
            "page_number": 2,
            "text": (
                "which relies primarily on packet loss as a congestion "
                "signal, BBR uses a model-based approach that estimates "
                "the available bandwidth and minimum RTT of the network "
                "path."
            ),
        },
        {
            "chunk_id": 246,
            "paper_id": 5,
            "paper_title": "Integrated Terrestrial and Non-Terrestrial Networks",
            "page_number": 10,
            "text": (
                "Based on the Lyapunov drift-plus-penalty theory, the "
                "proposed delay-based workload allocation (DBWA) algorithm "
                "was used to define the optimal workload allocation "
                "decision between the local edge server, neighboring "
                "servers, and cloud servers."
            ),
        },
    ]
    judgments = [
        {
            "index": 0,
            "relevant": True,
            "reason": "Defines loss-based and delay-based TCP categories.",
            "supported_dimensions": ["loss-based", "delay-based"],
        },
        {
            "index": 1,
            "relevant": True,
            "reason": "Combines loss-based and delay-based TCP approaches.",
            "supported_dimensions": ["loss-based", "delay-based"],
        },
        {
            "index": 2,
            "relevant": retain_bbr,
            "reason": (
                "Discusses BBR and the limitation of loss-based control."
                if retain_bbr
                else "The truncated chunk does not state BBR's model."
            ),
            "supported_dimensions": (
                ["loss-based", "BBR"] if retain_bbr else []
            ),
        },
        {
            "index": 3,
            "relevant": True,
            "reason": "Explicitly identifies BBR as model-based.",
            "supported_dimensions": ["model-based", "BBR"],
        },
        {
            "index": 4,
            "relevant": False,
            "reason": "Delay-based workload allocation is not TCP congestion control.",
            "supported_dimensions": [],
        },
    ]
    client = _mock_structured_filter_client(monkeypatch, judgments)

    filtered, audited = llm_service.filter_relevant_contexts(
        (
            "Compare loss-based, delay-based, and model-based TCP congestion "
            "control methods, including principles, representative algorithms, "
            "trade-offs, and suitable environments."
        ),
        contexts,
        return_judgments=True,
    )

    expected_ids = [1119, 1333, 1068]
    if retain_bbr:
        expected_ids.insert(2, 926)
    assert [item["chunk_id"] for item in filtered] == expected_ids
    assert 246 not in {item["chunk_id"] for item in filtered}
    assert len(audited) == len(contexts)
    assert all(
        set(item)
        == {
            "chunk_id",
            "paper_id",
            "relevant",
            "reason",
            "supported_dimensions",
        }
        for item in audited
    )
    assert audited[0]["supported_dimensions"] == [
        "loss-based",
        "delay-based",
    ]
    assert audited[3]["supported_dimensions"] == [
        "model-based",
        "BBR",
    ]
    assert audited[4]["relevant"] is False
    prompt = client.chat.completions.create.call_args.kwargs["messages"][1][
        "content"
    ]
    assert "多维比较问题补充判断" in prompt
    assert "不要要求单条证据独立回答整个问题" in prompt
    assert "研究对象不属于用户所问领域的假阳性仍必须排除" in prompt


def test_agent_chat_decomposes_broad_cross_paper_comparison(
    isolated_environment,
    monkeypatch,
):
    import app.api.papers as papers_api

    client = isolated_environment["client"]
    context = {
        "chunk_id": 1313,
        "paper_id": 14,
        "paper_title": "Host-to-Host Congestion Control for TCP",
        "page_number": 1,
        "text": (
            "The proposed algorithms introduce a wide variety of techniques "
            "that allow senders to detect loss events, congestion state, and "
            "route changes."
        ),
        "retrieval_method": "hybrid",
        "retrieval_score": 0.03,
        "retrieval_sources": ["bm25", "vector"],
        "bm25_rank": 1,
        "vector_rank": 2,
        "bm25_score": 2.0,
        "vector_score": 0.6,
    }
    search = Mock(return_value=[context])
    monkeypatch.setattr(papers_api, "search_chunks_hybrid", search)

    response = client.post(
        "/api/papers/agent/chat",
        params={"query": "比较这些论文使用的主要方法和实验设置"},
    )

    assert response.status_code == 200
    assert response.json()["success"] is True
    assert search.call_count == 4
    queries = [
        call.kwargs["query"] for call in search.call_args_list
    ]
    assert all(
        query.startswith("比较这些论文使用的主要方法和实验设置")
        for query in queries
    )
    assert any("研究方法" in query for query in queries)
    assert any("实验设置" in query for query in queries)
    assert any("评估方式" in query for query in queries)
    assert all(call.kwargs["paper_id"] is None for call in search.call_args_list)


def test_automatic_comparison_does_not_combine_unrelated_papers(
    isolated_environment,
    monkeypatch,
):
    import app.api.papers as papers_api

    client = isolated_environment["client"]
    session_factory = isolated_environment["session_factory"]
    transformer_id = _create_paper(
        session_factory,
        label="comparison-transformer",
    )
    tcp_id = _create_paper(
        session_factory,
        label="comparison-tcp",
    )
    db = session_factory()
    try:
        db.get(Paper, transformer_id).title = (
            "Transformer Sequence Translation"
        )
        db.get(Paper, tcp_id).title = "TCP Congestion Control Evaluation"
        db.commit()
    finally:
        db.close()

    transformer_context = _comparison_context(
        transformer_id,
        9001,
    )
    transformer_context["paper_title"] = (
        "Transformer Sequence Translation"
    )
    transformer_context["text"] = (
        "The Transformer performs sequence translation."
    )
    tcp_context = _comparison_context(tcp_id, 9002)
    tcp_context["paper_title"] = "TCP Congestion Control Evaluation"
    tcp_context["text"] = (
        "The paper evaluates TCP congestion control under packet loss."
    )
    contexts = [transformer_context, tcp_context]
    monkeypatch.setattr(
        papers_api,
        "search_chunks_hybrid",
        Mock(return_value=contexts),
    )
    monkeypatch.setattr(
        papers_api,
        "filter_relevant_contexts",
        lambda **kwargs: kwargs["contexts"],
    )
    generate_rag = Mock(return_value="不应生成比较")
    monkeypatch.setattr(papers_api, "generate_rag_answer", generate_rag)

    response = client.post(
        "/api/papers/agent/chat",
        params={"query": "比较这些论文使用的主要方法和实验设置"},
    )

    assert response.status_code == 200
    data = response.json()["data"]
    assert generate_rag.call_count == 0
    assert data["contexts"] == []
    assert data["is_relevant"] is False
    assert "当前证据不足以进行论文间比较" in data["answer"]


def test_comparison_filter_zero_stops_before_grouping_and_explains_gap(
    isolated_environment,
    monkeypatch,
):
    import app.api.papers as papers_api

    client = isolated_environment["client"]
    candidates = [
        _comparison_context(index, 9300 + index)
        for index in range(1, 6)
    ]
    search = Mock(return_value=candidates)
    monkeypatch.setattr(
        papers_api,
        "search_chunks_hybrid",
        search,
    )
    monkeypatch.setattr(
        papers_api,
        "filter_relevant_contexts",
        Mock(return_value=[]),
    )
    grouping = Mock(
        side_effect=AssertionError(
            "零有效证据时不应绕过过滤执行主题分组"
        )
    )
    monkeypatch.setattr(
        papers_api,
        "load_comparison_paper_profiles",
        grouping,
    )
    generate_rag = Mock(
        side_effect=AssertionError("零有效证据时不得生成比较")
    )
    monkeypatch.setattr(papers_api, "generate_rag_answer", generate_rag)

    response = client.post(
        "/api/papers/agent/chat",
        params={
            "query": (
                "请比较本地论文库中相关研究在技术方法和实验评价方面的差异，"
                "并指出各自的局限。"
            )
        },
    )

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["intent"] == "comparative_analysis"
    assert search.call_count == 4
    assert all(
        call.kwargs["paper_id"] is None
        for call in search.call_args_list
    )
    assert any("跨论文比较检索" in step for step in data["steps"])
    assert data["contexts"] == []
    assert data["is_relevant"] is False
    assert "5 条候选证据" in data["answer"]
    assert "均未通过相关性过滤" in data["answer"]
    assert "当前证据不足" in data["answer"]
    assert grouping.call_count == 0
    assert generate_rag.call_count == 0


def test_automatic_comparison_requires_two_related_effective_papers(
    isolated_environment,
    monkeypatch,
):
    import app.api.papers as papers_api

    client = isolated_environment["client"]
    session_factory = isolated_environment["session_factory"]
    first_id = _create_paper(
        session_factory,
        label="tcp-comparison-one",
    )
    second_id = _create_paper(
        session_factory,
        label="tcp-comparison-two",
    )
    db = session_factory()
    try:
        db.get(Paper, first_id).title = (
            "TCP Congestion Control Evaluation"
        )
        db.get(Paper, second_id).title = (
            "TCP Congestion Control Survey"
        )
        db.commit()
    finally:
        db.close()

    first_context = _comparison_context(first_id, 9101)
    first_context["paper_title"] = (
        "TCP Congestion Control Evaluation"
    )
    first_context["text"] = (
        "This paper evaluates TCP congestion control methods."
    )
    second_context = _comparison_context(second_id, 9102)
    second_context["paper_title"] = "TCP Congestion Control Survey"
    second_context["text"] = (
        "This survey compares TCP congestion control methods."
    )
    monkeypatch.setattr(
        papers_api,
        "search_chunks_hybrid",
        Mock(return_value=[first_context, second_context]),
    )
    monkeypatch.setattr(
        papers_api,
        "filter_relevant_contexts",
        lambda **kwargs: kwargs["contexts"],
    )
    generate_rag = Mock(return_value="同主题跨论文比较")
    monkeypatch.setattr(papers_api, "generate_rag_answer", generate_rag)

    response = client.post(
        "/api/papers/agent/chat",
        params={"query": "比较这些论文使用的主要方法和实验设置"},
    )

    assert response.status_code == 200
    data = response.json()["data"]
    assert generate_rag.call_count == 1
    assert data["is_relevant"] is True
    assert {
        item["paper_id"] for item in data["contexts"]
    } == {first_id, second_id}
    assert data["answer"].startswith("【本地论文证据】")
    assert any(
        context["comparison_dimensions"]
        for context in generate_rag.call_args.kwargs["contexts"]
    )


def test_automatic_comparison_with_one_valid_paper_reports_single_evidence(
    isolated_environment,
    monkeypatch,
):
    import app.api.papers as papers_api

    client = isolated_environment["client"]
    session_factory = isolated_environment["session_factory"]
    first_id = _create_paper(
        session_factory,
        label="single-valid-tcp-one",
    )
    second_id = _create_paper(
        session_factory,
        label="single-valid-tcp-two",
    )
    db = session_factory()
    try:
        db.get(Paper, first_id).title = (
            "TCP Congestion Control Evaluation"
        )
        db.get(Paper, second_id).title = (
            "TCP Congestion Control Survey"
        )
        db.commit()
    finally:
        db.close()

    context = _comparison_context(first_id, 9201)
    context["paper_title"] = (
        "TCP Congestion Control Evaluation"
    )
    context["text"] = "This paper evaluates TCP congestion control."
    monkeypatch.setattr(
        papers_api,
        "search_chunks_hybrid",
        Mock(return_value=[context]),
    )
    monkeypatch.setattr(
        papers_api,
        "filter_relevant_contexts",
        lambda **kwargs: kwargs["contexts"],
    )
    generate_rag = Mock(return_value="仅总结这一篇论文。")
    monkeypatch.setattr(papers_api, "generate_rag_answer", generate_rag)

    response = client.post(
        "/api/papers/agent/chat",
        params={"query": "比较这些论文使用的主要方法和实验设置"},
    )

    assert response.status_code == 200
    data = response.json()["data"]
    assert generate_rag.call_count == 1
    assert {
        item["paper_id"] for item in data["contexts"]
    } == {first_id}
    assert "只有" in data["answer"]
    assert "当前证据不足以进行跨论文比较" in data["answer"]
    assert all(
        not context.get("comparison_dimensions")
        for context in generate_rag.call_args.kwargs["contexts"]
    )


def test_full_library_comparison_supplements_uncovered_papers_with_rotating_budget(
    isolated_environment,
    monkeypatch,
):
    import app.api.papers as papers_api

    client = isolated_environment["client"]
    session_factory = isolated_environment["session_factory"]
    paper_ids = sorted(
        _create_paper(session_factory, label=f"comparison-{index}")
        for index in range(10)
    )
    covered_paper_id = paper_ids[0]
    uncovered_paper_ids = paper_ids[1:]

    def search_side_effect(**kwargs):
        dimension_index = _comparison_dimension_index(kwargs["query"])
        paper_id = kwargs["paper_id"]
        if paper_id is None:
            paper_id = covered_paper_id
        return [
            _comparison_context(
                paper_id=paper_id,
                chunk_id=paper_id * 100 + dimension_index,
            )
        ]

    search = Mock(side_effect=search_side_effect)
    monkeypatch.setattr(
        papers_api,
        "search_chunks_hybrid",
        search,
    )
    fuse = _mock_comparison_postprocessing(
        monkeypatch,
        papers_api,
    )

    response = client.post(
        "/api/papers/agent/chat",
        params={"query": "比较这些论文使用的主要方法和实验设置"},
    )

    assert response.status_code == 200
    assert response.json()["success"] is True

    global_calls = [
        call
        for call in search.call_args_list
        if call.kwargs["paper_id"] is None
    ]
    assert len(global_calls) == 3
    assert all(
        call.kwargs["limit"] == papers_api.COMPARISON_RESULTS_PER_SUBQUERY
        for call in global_calls
    )

    expected_supplement_ids_by_dimension = [
        [
            uncovered_paper_ids[
                (dimension_index * 3 + offset) % len(uncovered_paper_ids)
            ]
            for offset in range(papers_api.MAX_FULL_LIBRARY_SUPPLEMENT_PAPERS_PER_SUBQUERY)
        ]
        for dimension_index in range(3)
    ]
    supplemental_calls_by_dimension = []
    for dimension_index in range(3):
        calls = [
            call
            for call in search.call_args_list
            if call.kwargs["paper_id"] is not None
            and _comparison_dimension_index(call.kwargs["query"])
            == dimension_index
        ]
        assert len(calls) == papers_api.MAX_FULL_LIBRARY_SUPPLEMENT_PAPERS_PER_SUBQUERY
        assert all(call.kwargs["limit"] == 2 for call in calls)
        supplemental_calls_by_dimension.append(
            [call.kwargs["paper_id"] for call in calls]
        )

    assert supplemental_calls_by_dimension == expected_supplement_ids_by_dimension
    assert len({
        tuple(paper_ids)
        for paper_ids in supplemental_calls_by_dimension
    }) == 3
    assert all(
        covered_paper_id not in paper_ids
        for paper_ids in supplemental_calls_by_dimension
    )

    dimension_results = fuse.call_args.args[0]
    for (_, results), expected_ids in zip(
        dimension_results,
        expected_supplement_ids_by_dimension,
    ):
        assert [item["paper_id"] for item in results] == [
            covered_paper_id,
            *expected_ids,
        ]
    assert fuse.call_args.kwargs["limit"] == papers_api.MAX_COMPARISON_CANDIDATES
    assert fuse.call_args.kwargs["max_per_paper"] == 2


def test_full_library_comparison_allows_empty_supplement_results(
    isolated_environment,
    monkeypatch,
):
    import app.api.papers as papers_api

    client = isolated_environment["client"]
    session_factory = isolated_environment["session_factory"]
    paper_ids = sorted(
        _create_paper(session_factory, label=f"empty-supplement-{index}")
        for index in range(2)
    )
    covered_paper_id = paper_ids[0]
    uncovered_paper_id = paper_ids[1]

    def search_side_effect(**kwargs):
        dimension_index = _comparison_dimension_index(kwargs["query"])
        if kwargs["paper_id"] is None:
            return [
                _comparison_context(
                    paper_id=covered_paper_id,
                    chunk_id=covered_paper_id * 100 + dimension_index,
                )
            ]
        return []

    search = Mock(side_effect=search_side_effect)
    monkeypatch.setattr(
        papers_api,
        "search_chunks_hybrid",
        search,
    )
    fuse = _mock_comparison_postprocessing(
        monkeypatch,
        papers_api,
    )

    response = client.post(
        "/api/papers/agent/chat",
        params={"query": "比较这些论文使用的主要方法和实验设置"},
    )

    assert response.status_code == 200
    assert response.json()["success"] is True
    supplemental_calls = [
        call
        for call in search.call_args_list
        if call.kwargs["paper_id"] is not None
    ]
    assert len(supplemental_calls) == 3
    assert all(
        call.kwargs["paper_id"] == uncovered_paper_id
        for call in supplemental_calls
    )
    dimension_results = fuse.call_args.args[0]
    assert all(
        [item["paper_id"] for item in results] == [covered_paper_id]
        for _, results in dimension_results
    )
    assert all(
        item["paper_id"] != uncovered_paper_id
        for _, results in dimension_results
        for item in results
    )


def test_selected_multi_paper_comparison_keeps_existing_path(
    isolated_environment,
    monkeypatch,
):
    import app.api.papers as papers_api

    client = isolated_environment["client"]
    session_factory = isolated_environment["session_factory"]
    paper_ids = sorted(
        _create_paper(session_factory, label=f"selected-{index}")
        for index in range(2)
    )

    def search_side_effect(**kwargs):
        paper_id = kwargs["paper_id"]
        dimension_index = _comparison_dimension_index(kwargs["query"])
        return [
            _comparison_context(
                paper_id=paper_id,
                chunk_id=paper_id * 100 + dimension_index,
            )
        ]

    search = Mock(side_effect=search_side_effect)
    monkeypatch.setattr(
        papers_api,
        "search_chunks_hybrid",
        search,
    )
    fuse = _mock_comparison_postprocessing(
        monkeypatch,
        papers_api,
    )

    response = client.post(
        "/api/papers/agent/chat",
        params=[
            ("query", "比较这些论文使用的主要方法和实验设置"),
            ("paper_ids", paper_ids[0]),
            ("paper_ids", paper_ids[1]),
        ],
    )

    assert response.status_code == 200
    assert response.json()["success"] is True
    assert len(search.call_args_list) == 6
    assert all(
        call.kwargs["paper_id"] in paper_ids
        for call in search.call_args_list
    )
    assert all(
        call.kwargs["paper_id"] is not None
        for call in search.call_args_list
    )
    dimension_results = fuse.call_args.args[0]
    assert [
        [item["paper_id"] for item in results]
        for _, results in dimension_results
    ] == [paper_ids, paper_ids, paper_ids]


def test_normal_full_library_question_does_not_supplement_papers(
    isolated_environment,
    monkeypatch,
):
    import app.api.papers as papers_api

    client = isolated_environment["client"]
    session_factory = isolated_environment["session_factory"]
    for index in range(4):
        _create_paper(
            session_factory,
            label=f"ordinary-{index}",
        )
    search = Mock(return_value=[])
    monkeypatch.setattr(
        papers_api,
        "search_chunks_hybrid",
        search,
    )

    response = client.post(
        "/api/papers/agent/chat",
        params={"query": "请分别说明这些论文研究了什么主题"},
    )

    assert response.status_code == 200
    assert response.json()["success"] is True
    assert search.call_count == 2
    assert all(
        call.kwargs["paper_id"] is None
        for call in search.call_args_list
    )
    assert search.call_args_list[0].kwargs["limit"] == 5


def test_comparison_answer_handles_partial_dimension_coverage():
    prompt = llm_service.build_rag_prompt(
        "比较这些论文使用的主要方法和实验设置",
        [
            {
                "chunk_id": 1313,
                "paper_id": 14,
                "paper_title": "Host-to-Host Congestion Control for TCP",
                "page_number": 1,
                "text": (
                    "The proposed algorithms introduce a wide variety of "
                    "techniques that allow senders to detect loss events."
                ),
                "comparison_dimensions": ["研究方法"],
            }
        ],
    )

    assert "先按论文分别整理" in prompt
    assert "当前证据未说明" in prompt
    assert "不得放弃其他维度已经获得的证据" in prompt
    assert "不得把综合推断表述成单篇论文原文结论" in prompt


def test_mixed_rag_prompt_isolates_general_and_local_paper_sources():
    prompt = llm_service.build_rag_prompt(
        "请解释什么是 TCP 拥塞控制，并总结本地论文中的研究情况。",
        [_comparison_context(1, 101)],
        mixed_knowledge=True,
        paper_query="总结本地论文中的研究情况",
    )

    assert "【通用知识解释（非论文证据）】" in prompt
    assert "【本地论文研究情况（仅依据本地论文证据）】" in prompt
    assert "不得用通用知识补充论文事实、方法、实验数据或原文结论" in prompt
    assert "【其中需要本地论文回答的子问题】" in prompt


def test_single_paper_dimension_filter_allows_complementary_evidence(monkeypatch):
    contexts = [
        {
            "chunk_id": 201,
            "paper_id": 1,
            "paper_title": "Attention Is All You Need",
            "page_number": 2,
            "text": "The model uses multi-head self-attention.",
            "retrieval_dimensions": ["模型架构", "核心机制"],
        },
        {
            "chunk_id": 202,
            "paper_id": 1,
            "paper_title": "Attention Is All You Need",
            "page_number": 7,
            "text": "BLEU scores and training experiments are reported.",
            "retrieval_dimensions": ["实验设置", "评估指标"],
        },
    ]
    client = _mock_structured_filter_client(
        monkeypatch,
        [
            {
                "index": 0,
                "relevant": True,
                "reason": "Supports architecture and mechanism.",
                "supported_dimensions": ["模型架构", "核心机制"],
            },
            {
                "index": 1,
                "relevant": True,
                "reason": "Supports experiment and metrics.",
                "supported_dimensions": ["实验设置", "评估指标"],
            },
        ],
    )

    filtered = llm_service.filter_relevant_contexts(
        "请介绍方法、架构、核心机制、实验和指标。",
        contexts,
    )

    assert [item["chunk_id"] for item in filtered] == [201, 202]
    prompt = client.chat.completions.create.call_args.kwargs["messages"][1][
        "content"
    ]
    assert "单篇论文多维度检索的证据补充判断" in prompt
    assert "不得要求它覆盖全部维度" in prompt


def test_corpus_overview_prompt_declares_evidence_and_paper_scope():
    prompt = llm_service.build_rag_prompt(
        (
            "请概括本地论文库目前收录的研究方向，并说明其中有哪些"
            "值得进一步研究的主题。"
        ),
        [
            _comparison_context(1, 101),
            _comparison_context(2, 201),
            _comparison_context(3, 301),
        ],
    )

    assert (
        "以下分析仅基于当前检索到的 3 条证据，涉及 3 篇论文，"
        "不代表整个本地论文库的完整覆盖。"
    ) in prompt
    assert "当前证据明确显示的研究方向" in prompt
    assert "值得进一步核查的研究线索" in prompt
    assert "不得根据未进入当前 contexts 的论文推断其研究方向" in prompt


def test_corpus_overview_prompt_counts_distinct_papers_not_evidence():
    prompt = llm_service.build_rag_prompt(
        "整个论文库的研究主题分布是什么？",
        [
            _comparison_context(1, 101),
            _comparison_context(1, 102),
            _comparison_context(1, 103),
            _comparison_context(2, 201),
            _comparison_context(2, 202),
        ],
    )

    assert "当前检索到的 5 条证据" in prompt
    assert "涉及 2 篇论文" in prompt
    assert "涉及 5 篇论文" not in prompt


def test_ordinary_fact_prompt_keeps_existing_boundaries():
    prompt = llm_service.build_rag_prompt(
        "Transformer 的核心机制是什么？",
        [_comparison_context(1, 101)],
    )

    assert "全库概括类问题的额外范围约束" not in prompt
    assert "不代表整个本地论文库的完整覆盖" not in prompt


def test_single_paper_prompt_does_not_add_corpus_overview_constraints():
    prompt = llm_service.build_rag_prompt(
        "解释这篇论文的研究主题。",
        [_comparison_context(1, 101)],
    )

    assert "全库概括类问题的额外范围约束" not in prompt
    assert "不代表整个本地论文库的完整覆盖" not in prompt


def test_comparison_prompt_does_not_add_corpus_overview_constraints():
    context = _comparison_context(1, 101)
    context["comparison_dimensions"] = ["研究方法"]
    prompt = llm_service.build_rag_prompt(
        "比较整个论文库中这些论文的研究方向",
        [context],
    )

    assert "先按论文分别整理" in prompt
    assert "全库概括类问题的额外范围约束" not in prompt
    assert "不代表整个本地论文库的完整覆盖" not in prompt


def test_corpus_overview_with_empty_evidence_does_not_invent_counts():
    prompt = llm_service.build_rag_prompt(
        "请概括整个论文库有哪些研究方向。",
        [],
    )

    assert "当前未提供任何证据，无法确认涉及的论文数量" in prompt
    assert "不得编造研究方向、论文数量或全库主题统计" in prompt
    assert "涉及 0 篇论文" not in prompt


def test_corpus_overview_with_missing_paper_titles_does_not_invent_count():
    prompt = llm_service.build_rag_prompt(
        "请概括整个论文库的研究主题分布。",
        [
            {
                "chunk_id": 101,
                "page_number": 1,
                "text": "A retrieved evidence fragment.",
            },
        ],
    )

    assert "当前分析仅基于检索到的 1 条证据" in prompt
    assert "另有 1 条证据缺少可识别的论文标识" in prompt
    assert "无法确认实际论文总数" in prompt
    assert "涉及 1 篇论文" not in prompt


def test_enumeration_filter_keeps_complementary_evidence(monkeypatch):
    client = _mock_filter_client(monkeypatch, [1, 3])
    contexts = [
        {"chunk_id": 141, "text": "本文介绍 Ping 命令的用途。"},
        {"chunk_id": 144, "text": "Request timed out：网卡安装或配置有问题。"},
        {"chunk_id": 148, "text": "网络测试时应确保网关配置正确。"},
        {
            "chunk_id": 146,
            "text": "Destination host Unreachable：目标主机不可达。",
        },
    ]

    filtered = llm_service.filter_relevant_contexts(
        "请列出 Ping 命令的常见错误提示及其含义。",
        contexts,
    )

    assert [item["chunk_id"] for item in filtered] == [144, 146]
    prompt = client.chat.completions.create.call_args.kwargs["messages"][1][
        "content"
    ]
    assert "枚举问题补充判断" in prompt
    assert "互补关系" in prompt


def test_ordinary_filter_keeps_strict_background_exclusion(monkeypatch):
    client = _mock_filter_client(monkeypatch, [1])
    contexts = [
        {"chunk_id": 141, "text": "本文研究计算机网络，背景介绍如下。"},
        {"chunk_id": 144, "text": "Request timed out 表示请求超时。"},
    ]

    filtered = llm_service.filter_relevant_contexts(
        "Request timed out 表示什么？",
        contexts,
    )

    assert [item["chunk_id"] for item in filtered] == [144]
    prompt = client.chat.completions.create.call_args.kwargs["messages"][1][
        "content"
    ]
    assert "枚举问题补充判断" not in prompt
    assert "仅有关键词、术语或研究领域相似" in prompt
