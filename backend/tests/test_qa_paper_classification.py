from app.services.retrieval_service import (
    ComparisonPaperProfile,
    PaperComparisonGrouping,
    classify_comparison_contexts,
    is_explicit_cross_topic_comparison,
    select_comparison_answer_contexts,
    should_classify_automatic_comparison_papers,
)


def _context(
    paper_id: int,
    chunk_id: int,
    title: str,
    text: str = "",
    *,
    score: float = 1.0,
) -> dict:
    return {
        "paper_id": paper_id,
        "paper_title": title,
        "chunk_id": chunk_id,
        "page_number": 1,
        "text": text,
        "retrieval_score": score,
    }


def _classify(
    papers: list[tuple[int, str, str]],
    contexts: list[dict],
) -> PaperComparisonGrouping:
    profiles = {
        paper_id: ComparisonPaperProfile(
            paper_id=paper_id,
            title=title,
            page_text=page_text,
        )
        for paper_id, title, page_text in papers
    }
    return classify_comparison_contexts(contexts, profiles)


def test_tcp_papers_form_primary_comparison_group():
    titles = {
        13: (
            "Extensive Evaluation on the Performance and Behaviour of TCP "
            "Congestion Control Protocols under Varied Network Scenarios"
        ),
        14: "Host-to-Host Congestion Control for TCP",
    }
    grouping = _classify(
        [
            (
                13,
                titles[13],
                "This measurement study evaluates TCP congestion control "
                "protocols and packet retransmission under varied networks.",
            ),
            (
                14,
                titles[14],
                "This survey compares TCP congestion control methods and "
                "their behaviour in wired and wireless networks.",
            ),
        ],
        [
            _context(13, 1301, titles[13], "TCP protocol evaluation evidence."),
            _context(14, 1401, titles[14], "TCP congestion control survey."),
        ],
    )

    assert grouping.primary_paper_ids == (13, 14)
    assert len(grouping.primary_contexts) == 2
    assert grouping.bridge_paper_ids == ()
    assert grouping.insufficient_paper_ids == ()


def test_congestion_word_does_not_merge_tcp_and_power_papers():
    titles = {
        10: (
            "B2G-Agent: An LLM-Based Multi-Agent Tool for End-to-End "
            "Building-Grid Interactions"
        ),
        13: (
            "Extensive Evaluation on the Performance and Behaviour of TCP "
            "Congestion Control Protocols under Varied Network Scenarios"
        ),
    }
    grouping = _classify(
        [
            (
                10,
                titles[10],
                "The building-grid tool supports distribution-network "
                "congestion management and electricity scheduling.",
            ),
            (
                13,
                titles[13],
                "The study evaluates TCP congestion control, packet loss, "
                "retransmission and RTT.",
            ),
        ],
        [
            _context(10, 1001, titles[10], "Power-grid congestion management."),
            _context(13, 1301, titles[13], "TCP congestion control evaluation."),
        ],
    )

    assert grouping.primary_paper_ids == ()
    assert grouping.bridge_paper_ids == ()
    assert grouping.insufficient_paper_ids == (10, 13)


def test_broad_ai_terms_do_not_create_method_bridge():
    titles = {
        5: (
            "Computing in Integrated Terrestrial and Non-Terrestrial "
            "Networks: A Comprehensive Survey"
        ),
        10: (
            "B2G-Agent: An LLM-Based Multi-Agent Tool for End-to-End "
            "Building-Grid Interactions"
        ),
    }
    shared_text = (
        "This work uses GPT, LLM, RAG, Transformer and reinforcement learning."
    )
    grouping = _classify(
        [
            (5, titles[5], "A survey of integrated network computing."),
            (10, titles[10], "A building-grid multi-agent tool."),
        ],
        [
            _context(5, 501, titles[5], shared_text),
            _context(10, 1001, titles[10], shared_text),
        ],
    )

    assert grouping.primary_paper_ids == ()
    assert grouping.bridge_paper_ids == ()
    assert grouping.insufficient_paper_ids == (5, 10)


def test_transformer_paper_is_not_primary_with_tcp_papers():
    titles = {
        1: "Attention Is All You Need",
        13: (
            "Extensive Evaluation on the Performance and Behaviour of TCP "
            "Congestion Control Protocols under Varied Network Scenarios"
        ),
    }
    grouping = _classify(
        [
            (
                1,
                titles[1],
                "We propose the Transformer for sequence transduction and "
                "machine translation.",
            ),
            (
                13,
                titles[13],
                "We evaluate TCP congestion control protocols under varied "
                "network scenarios.",
            ),
        ],
        [
            _context(1, 101, titles[1], "Transformer translation results."),
            _context(13, 1301, titles[13], "TCP evaluation results."),
        ],
    )

    assert grouping.primary_paper_ids == ()
    assert grouping.insufficient_paper_ids == (1, 13)


def test_explicitly_used_same_specific_method_forms_bridge():
    titles = {
        2: "Document Ranking for Technical Reports",
        3: "Scientific Literature Search",
    }
    grouping = _classify(
        [
            (2, titles[2], "A document ranking study."),
            (3, titles[3], "A literature search study."),
        ],
        [
            _context(
                2,
                201,
                titles[2],
                "Our ranking system employs BM25 for candidate retrieval.",
            ),
            _context(
                3,
                301,
                titles[3],
                "The search pipeline adopts BM25 before reranking.",
            ),
        ],
    )

    assert grouping.primary_paper_ids == ()
    assert grouping.bridge_paper_ids == (2, 3)
    assert grouping.insufficient_paper_ids == ()
    assert grouping.bridge_matches[0]["method"] == "bm25"
    assert {
        (item["paper_id"], item["chunk_id"])
        for item in grouping.bridge_matches[0]["evidence"]
    } == {(2, 201), (3, 301)}


def test_background_method_mention_does_not_form_bridge():
    titles = {
        2: "Document Ranking for Technical Reports",
        3: "Scientific Literature Search",
    }
    grouping = _classify(
        [
            (2, titles[2], "A document ranking study."),
            (3, titles[3], "A literature search study."),
        ],
        [
            _context(
                2,
                201,
                titles[2],
                "Our ranking system employs BM25 for candidate retrieval.",
            ),
            _context(
                3,
                301,
                titles[3],
                "Previous work uses BM25 for candidate retrieval.",
            ),
        ],
    )

    assert grouping.bridge_paper_ids == ()
    assert grouping.insufficient_paper_ids == (2, 3)


def test_primary_and_bridge_paper_sets_remain_disjoint():
    tcp_titles = {
        13: (
            "Extensive Evaluation on the Performance and Behaviour of TCP "
            "Congestion Control Protocols under Varied Network Scenarios"
        ),
        14: "Host-to-Host Congestion Control for TCP",
    }
    paper_10_title = (
        "B2G-Agent: An LLM-Based Multi-Agent Tool for End-to-End "
        "Building-Grid Interactions"
    )
    grouping = _classify(
        [
            (
                13,
                tcp_titles[13],
                "This measurement study evaluates TCP congestion control.",
            ),
            (
                14,
                tcp_titles[14],
                "This survey compares TCP congestion control methods.",
            ),
            (
                10,
                paper_10_title,
                "This building-grid tool coordinates power-system tasks.",
            ),
        ],
        [
            _context(
                13,
                1301,
                tcp_titles[13],
                "Our protocol evaluation uses BM25 for candidate ranking.",
            ),
            _context(
                14,
                1401,
                tcp_titles[14],
                "This survey discusses TCP congestion control.",
            ),
            _context(
                10,
                1001,
                paper_10_title,
                "The agent workflow employs BM25 for retrieval.",
            ),
        ],
    )

    assert grouping.primary_paper_ids == (13, 14)
    assert grouping.bridge_paper_ids == (10,)
    assert grouping.insufficient_paper_ids == ()
    assert not set(grouping.primary_paper_ids).intersection(
        grouping.bridge_paper_ids
    )


def test_explicit_paper_selection_bypasses_automatic_classification():
    subqueries = [{"dimension": "研究方法", "query": "compare methods"}]

    assert should_classify_automatic_comparison_papers(
        comparison_subqueries=subqueries,
        paper_id=None,
        paper_ids=None,
    )
    assert not should_classify_automatic_comparison_papers(
        comparison_subqueries=subqueries,
        paper_id=None,
        paper_ids=[13, 14],
    )
    assert not should_classify_automatic_comparison_papers(
        comparison_subqueries=[],
        paper_id=None,
        paper_ids=None,
    )
    assert not should_classify_automatic_comparison_papers(
        comparison_subqueries=[],
        paper_id=13,
        paper_ids=None,
    )
    assert is_explicit_cross_topic_comparison(
        "请进行跨主题方法比较。"
    )


def test_single_primary_paper_keeps_only_related_paper_contexts():
    contexts = [
        _context(13, 1301, "TCP congestion control"),
        _context(10, 1001, "Building-grid interactions"),
    ]
    grouping = PaperComparisonGrouping(
        primary_contexts=[contexts[0]],
        bridge_contexts=[],
        insufficient_contexts=[contexts[1]],
        primary_paper_ids=(13,),
        bridge_paper_ids=(),
        insufficient_paper_ids=(10,),
        bridge_matches=[],
    )

    selection = select_comparison_answer_contexts(contexts, grouping)

    assert selection.contexts == [contexts[0]]
    assert selection.fallback_to_filtered
    assert selection.comparison_allowed is False
    assert selection.reason == "single_related_paper"
    assert selection.selected_paper_ids == (13,)


def test_empty_primary_does_not_force_unrelated_papers_into_comparison():
    contexts = [
        _context(1, 101, "Attention Is All You Need"),
        _context(13, 1301, "TCP congestion control"),
    ]
    grouping = PaperComparisonGrouping(
        primary_contexts=[],
        bridge_contexts=[],
        insufficient_contexts=contexts,
        primary_paper_ids=(),
        bridge_paper_ids=(),
        insufficient_paper_ids=(1, 13),
        bridge_matches=[],
    )

    selection = select_comparison_answer_contexts(contexts, grouping)

    assert selection.contexts == []
    assert selection.comparison_allowed is False
    assert selection.reason == "no_shared_topic_for_comparison"


def test_missing_page_text_preserves_contexts_without_guessing():
    title = "Sparsely Indexed Paper"
    contexts = [_context(99, 9901, title, "Available filtered evidence.")]
    grouping = _classify([(99, title, "")], contexts)

    assert grouping.primary_contexts == []
    assert grouping.insufficient_contexts == contexts
    assert grouping.insufficient_paper_ids == (99,)


def test_primary_clustering_does_not_chain_unrelated_papers():
    titles = {
        1: "Alpha Beta Task",
        2: "Alpha Beta Gamma Delta Study",
        3: "Gamma Delta Task",
    }
    grouping = _classify(
        [
            (1, titles[1], "Alpha beta problem."),
            (2, titles[2], "Alpha beta gamma delta methods."),
            (3, titles[3], "Gamma delta problem."),
        ],
        [
            _context(1, 101, titles[1], score=10.0),
            _context(2, 201, titles[2], score=10.0),
            _context(3, 301, titles[3], score=1.0),
        ],
    )

    assert grouping.primary_paper_ids == (1, 2)
    assert 3 not in grouping.primary_paper_ids
    assert 3 in grouping.insufficient_paper_ids
