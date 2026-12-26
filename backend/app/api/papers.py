
"""
NetResearch AI - 论文管理与智能问答 API

功能：
1. PDF 上传与解析
2. 论文列表、详情和删除
3. BM25 + BGE-M3 混合检索
4. RRF 融合排序
5. 单篇论文问答
6. 全库论文问答
7. 新论文上传后自动建立向量索引
8. 删除论文时同步删除向量数据
9. 增加检索证据相关性判断，隐藏无关证据
"""

import asyncio
import logging
import math
import re
import time
import unicodedata
from pathlib import Path
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Body, Depends, File, Query, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.config import get_settings
from app.core.exceptions import AppError
from app.core.responses import success
from app.database import get_db
from app.models.paper import Paper
from app.schemas.paper import (
    AgentChatResponse,
    AgentChatValidationErrorResponse,
    ChatHistoryMessage,
    PaperTranslationRequest,
    PaperTranslationResponse,
    PaperImportJobListResponse,
    PaperImportJobResponse,
    PaperVersionCreate,
)

from app.services.paper_service import (
    add_paper_version,
    compare_paper_versions,
    create_or_resume_paper,
    delete_paper_with_cleanup,
    get_paper,
    get_paper_parse_completeness,
    list_papers,
    list_paper_versions,
    retain_paper_version,
    serialize_paper,
)
from app.services.ingestion_service import (
    IMPORT_DIRECTORY,
    create_import_job,
    create_index_rebuild_job,
    get_import_job,
    list_import_jobs,
    retry_import_item,
    retry_import_job,
    serialize_import_job,
)

from app.services.llm_service import (
    generate_rag_answer,
    generate_general_knowledge_answer,
    filter_relevant_contexts,
    is_enumeration_query,
)
from app.services.chat_context_service import (
    MAX_CHAT_HISTORY_MESSAGES,
    build_conversation_context,
    build_retrieval_query,
    classify_intent,
    extract_paper_evidence_question,
    is_mixed_knowledge_query,
    resolve_knowledge_source,
)

from app.services.retrieval_service import (
    COMPARISON_RESULTS_PER_SUBQUERY,
    MAX_COMPARISON_CANDIDATES,
    MAX_SINGLE_PAPER_DIMENSION_CANDIDATES,
    build_cross_paper_comparison_subqueries,
    build_single_paper_dimension_subqueries,
    classify_comparison_contexts,
    fuse_comparison_results,
    fuse_single_paper_dimension_results,
    is_explicit_cross_topic_comparison,
    load_comparison_paper_profiles,
    select_comparison_answer_contexts,
    should_classify_automatic_comparison_papers,
    search_chunks_hybrid,
)
from app.services.translation_service import translate_paper_content

from app.services.embedding_service import (
    audit_index_consistency,
    find_similar_papers,
    index_paper,
    delete_paper_vectors,
)


logger = logging.getLogger(__name__)

MAX_FULL_LIBRARY_SUPPLEMENT_PAPERS_PER_SUBQUERY = 3
GENERAL_KNOWLEDGE_LABEL = "【通用知识解释（非论文证据）】"
LOCAL_PAPER_EVIDENCE_LABEL = "【本地论文证据】"
LOCAL_PAPER_SECTION_LABEL = "【本地论文研究情况（仅依据本地论文证据）】"
GENERAL_MATERIAL_MAX_CONTEXTS = 12
_LOCAL_MATERIAL_SCOPE_MARKERS = (
    "本地论文",
    "论文库",
    "知识库",
    "当前检索",
    "相关论文",
    "这些论文",
    "这篇论文",
    "该论文",
    "本文",
    "论文中",
    "文献中",
)
_LOCAL_MATERIAL_ACTION_MARKERS = (
    "总结",
    "概括",
    "核心观点",
    "主要观点",
    "比较研究方法",
    "研究方法",
    "实验",
    "局限",
    "未来",
    "futurework",
)
_LOCAL_MATERIAL_SHORTHAND = (
    "总结核心观点",
    "比较研究方法",
    "查找证据局限",
)
_RETRIEVAL_EXPANSION_RULES = (
    (
        ("故障诊断", "故障定位", "诊断"),
        "network fault diagnosis failure localization troubleshooting "
        "root cause analysis",
    ),
    (
        ("大语言模型", "llm"),
        "large language model LLM",
    ),
    (
        ("检索增强", "rag"),
        "retrieval augmented generation RAG",
    ),
    (
        ("拥塞控制", "tcp"),
        "TCP congestion control",
    ),
    (
        ("比较", "对比", "更好", "区别", "差异"),
        "comparison methods evaluation results trade-offs",
    ),
    (
        ("不足", "局限", "问题", "挑战"),
        "limitations challenges open problems future research",
    ),
    (
        ("总结", "概括", "核心观点", "主要观点", "讲一下", "有什么用"),
        "overview research problem method approach findings conclusions",
    ),
    (
        ("实验", "指标", "评估", "结果"),
        "experiment evaluation metric performance results",
    ),
)
_MIN_UNQUOTED_TITLE_MATCH_LENGTH = 8
_QUOTED_TITLE_PATTERN = re.compile(
    r"[“\"「『《]([^”\"」』》]{2,300})[”\"」』》]"
)
_MULTI_PAPER_QUERY_MARKERS = (
    "两篇论文",
    "多篇论文",
    "这些论文",
    "各篇论文",
    "不同论文",
    "论文之间",
    "几篇论文",
    "these papers",
    "multiple papers",
    "across papers",
)

router = APIRouter(
    prefix="/papers",
    tags=["papers"],
)


def _log_agent_chat_timing(
    request_id: str,
    stage: str,
    started_at: float,
    details: str = "",
) -> None:
    elapsed_ms = (time.perf_counter() - started_at) * 1000
    logger.info(
        "[AgentChatTiming] request_id=%s stage=%s elapsed_ms=%.2f %s",
        request_id,
        stage,
        elapsed_ms,
        details,
    )


def _log_agent_chat_runtime(stage: str, **fields) -> None:
    safe_fields = []
    for key, value in fields.items():
        compact = " ".join(str(value).split())[:1000]
        rendered = (
            compact
            if isinstance(value, (bool, int, float))
            or value is None
            else repr(compact)
        )
        safe_fields.append(f"{key}={rendered}")
    logger.info(
        "[AgentChatRuntime] stage=%s %s",
        stage,
        " ".join(safe_fields),
    )


def _search_selected_papers(
    db: Session,
    *,
    query: str,
    paper_ids: list[int],
    limit: int,
) -> list[dict]:
    per_paper_limit = max(2, math.ceil(limit / len(paper_ids)))
    results_by_paper = []
    for selected_paper_id in paper_ids:
        results = search_chunks_hybrid(
            db=db,
            query=query,
            limit=per_paper_limit,
            paper_id=selected_paper_id,
        )
        results_by_paper.append(
            [
                item
                for item in results
                if int(item.get("paper_id", -1)) == selected_paper_id
            ]
        )
    combined = []
    positions = [0] * len(paper_ids)
    while len(combined) < limit:
        added = False
        for index, results in enumerate(results_by_paper):
            if positions[index] >= len(results):
                continue
            combined.append(results[positions[index]])
            positions[index] += 1
            added = True
            if len(combined) >= limit:
                break
        if not added:
            break
    return combined


def _compact_title_match_text(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value or "")
    normalized = normalized.casefold().replace("&", " and ")
    return "".join(
        character
        for character in normalized
        if character.isalnum()
    )


def _substring_spans(text: str, needle: str) -> list[tuple[int, int]]:
    if not needle:
        return []
    spans: list[tuple[int, int]] = []
    cursor = 0
    while True:
        start = text.find(needle, cursor)
        if start < 0:
            return spans
        spans.append((start, start + len(needle)))
        cursor = start + 1


def _ascii_token_spans(
    text: str,
    needle: str,
) -> list[tuple[int, int]]:
    spans = []
    for start, end in _substring_spans(text, needle):
        before = text[start - 1] if start > 0 else ""
        after = text[end] if end < len(text) else ""
        if (
            (not before or not before.isascii() or not before.isalnum())
            and (not after or not after.isascii() or not after.isalnum())
        ):
            spans.append((start, end))
    return spans


def _resolve_paper_from_query(
    db: Session,
    query: str,
) -> tuple[int, str] | None:
    """Resolve one explicitly named local paper without a model call."""
    query_compact = _compact_title_match_text(query)
    if not query_compact:
        return None
    quoted_compact = [
        _compact_title_match_text(match.group(1))
        for match in _QUOTED_TITLE_PATTERN.finditer(query or "")
    ]

    candidates: list[dict] = []
    seen_paper_ids: set[int] = set()
    for paper in db.query(Paper.id, Paper.title).order_by(Paper.id.asc()):
        paper_id, raw_title = paper
        if paper_id in seen_paper_ids:
            continue
        title_compact = _compact_title_match_text(str(raw_title or ""))
        if not title_compact:
            continue
        is_quoted_match = any(
            quoted and title_compact in quoted
            for quoted in quoted_compact
        )
        is_short_ascii_title = (
            3 <= len(title_compact) < _MIN_UNQUOTED_TITLE_MATCH_LENGTH
            and all(
                character.isascii() and character.isalnum()
                for character in title_compact
            )
        )
        if (
            not is_quoted_match
            and not is_short_ascii_title
            and len(title_compact) < _MIN_UNQUOTED_TITLE_MATCH_LENGTH
        ):
            continue
        spans = (
            _ascii_token_spans(query_compact, title_compact)
            if is_short_ascii_title
            else _substring_spans(query_compact, title_compact)
        )
        if not spans:
            continue
        seen_paper_ids.add(paper_id)
        candidates.append(
            {
                "paper_id": int(paper_id),
                "title": str(raw_title or "").strip(),
                "needle": title_compact,
                "spans": spans,
            }
        )

    if not candidates:
        return None

    independent: dict[int, dict] = {}
    for candidate in candidates:
        uncovered_span_exists = False
        for start, end in candidate["spans"]:
            covered_by_longer_title = any(
                len(other["needle"]) > len(candidate["needle"])
                and any(
                    other_start <= start and end <= other_end
                    for other_start, other_end in other["spans"]
                )
                for other in candidates
                if other["paper_id"] != candidate["paper_id"]
            )
            if not covered_by_longer_title:
                uncovered_span_exists = True
                break
        if uncovered_span_exists:
            independent[candidate["paper_id"]] = candidate

    if len(independent) != 1:
        return None
    resolved = next(iter(independent.values()))
    return resolved["paper_id"], resolved["title"]


def _looks_like_multi_paper_query(query: str) -> bool:
    normalized = " ".join((query or "").split()).casefold()
    return any(
        marker in normalized
        for marker in _MULTI_PAPER_QUERY_MARKERS
    )


def _filter_single_paper_contexts(
    contexts: list[dict],
    paper_id: int,
) -> list[dict]:
    return [
        item
        for item in contexts
        if item.get("paper_id") is not None
        and not isinstance(item.get("paper_id"), bool)
        and int(item["paper_id"]) == paper_id
    ]


def _distinct_paper_ids(contexts: list[dict]) -> list[int]:
    paper_ids: list[int] = []
    for item in contexts:
        paper_id = item.get("paper_id")
        if (
            paper_id is None
            or isinstance(paper_id, bool)
            or int(paper_id) in paper_ids
        ):
            continue
        paper_ids.append(int(paper_id))
    return paper_ids


def _paper_title_from_contexts(
    contexts: list[dict],
    paper_id: int,
) -> str:
    for item in contexts:
        raw_paper_id = item.get("paper_id")
        if (
            raw_paper_id is not None
            and not isinstance(raw_paper_id, bool)
            and int(raw_paper_id) == paper_id
        ):
            title = str(item.get("paper_title") or "").strip()
            if title and title != "未知论文":
                return f"《{title}》"
    return "该论文"


def _without_comparison_dimensions(contexts: list[dict]) -> list[dict]:
    normalized: list[dict] = []
    for item in contexts:
        if "comparison_dimensions" not in item:
            normalized.append(item)
            continue
        record = dict(item)
        record["comparison_dimensions"] = []
        normalized.append(record)
    return normalized


def _with_source_label(answer: str, label: str) -> str:
    stripped = (answer or "").strip()
    if stripped.startswith(label):
        return stripped
    return f"{label}\n{stripped}".strip()


def _compose_mixed_knowledge_answer(
    general_answer: str,
    paper_answer: str,
) -> str:
    general_section = _with_source_label(
        general_answer,
        GENERAL_KNOWLEDGE_LABEL,
    )
    paper_section = _with_source_label(
        paper_answer,
        LOCAL_PAPER_SECTION_LABEL,
    )
    return f"{general_section}\n\n{paper_section}"


def _requires_local_paper_materials(
    query: str,
    *,
    paper_id: int | None,
    paper_ids: list[int] | None,
) -> bool:
    normalized = "".join((query or "").split()).casefold()
    if any(marker in normalized for marker in _LOCAL_MATERIAL_SHORTHAND):
        return True
    has_action = any(
        marker in normalized
        for marker in _LOCAL_MATERIAL_ACTION_MARKERS
    )
    has_scope = (
        paper_id is not None
        or paper_ids is not None
        or any(
            marker in normalized
            for marker in _LOCAL_MATERIAL_SCOPE_MARKERS
        )
    )
    return has_action and has_scope


def _collect_general_paper_materials(
    db: Session,
    *,
    query: str,
    paper_id: int | None,
    paper_ids: list[int] | None,
) -> list[dict]:
    try:
        if paper_id is not None:
            results = search_chunks_hybrid(
                db=db,
                query=query,
                limit=8,
                paper_id=paper_id,
            )
        elif paper_ids is not None:
            results = _search_selected_papers(
                db,
                query=query,
                paper_ids=paper_ids,
                limit=min(
                    GENERAL_MATERIAL_MAX_CONTEXTS,
                    max(6, len(paper_ids) * 3),
                ),
            )
        else:
            results = search_chunks_hybrid(
                db=db,
                query=query,
                limit=10,
                paper_id=None,
            )
    except Exception:
        logger.exception(
            "通用知识回退的候选论文材料检索失败"
        )
        return []

    materials: list[dict] = []
    seen_chunk_ids: set[int] = set()
    for item in results:
        raw_chunk_id = item.get("chunk_id")
        if raw_chunk_id is None or isinstance(raw_chunk_id, bool):
            continue
        chunk_id = int(raw_chunk_id)
        if chunk_id in seen_chunk_ids:
            continue
        seen_chunk_ids.add(chunk_id)
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        materials.append(
            {
                "chunk_id": chunk_id,
                "paper_id": item.get("paper_id"),
                "paper_title": str(
                    item.get("paper_title") or "未知论文"
                ),
                "page_number": item.get("page_number"),
                "text": text[:1400],
            }
        )
        if len(materials) >= GENERAL_MATERIAL_MAX_CONTEXTS:
            break
    return materials


def _dedupe_chat_contexts(
    contexts: list[dict],
    *,
    limit: int | None = None,
) -> list[dict]:
    merged: list[dict] = []
    seen_chunk_ids: set[int] = set()
    for item in contexts:
        raw_chunk_id = item.get("chunk_id")
        if raw_chunk_id is None or isinstance(raw_chunk_id, bool):
            continue
        chunk_id = int(raw_chunk_id)
        if chunk_id in seen_chunk_ids:
            continue
        seen_chunk_ids.add(chunk_id)
        merged.append(item)
        if limit is not None and len(merged) >= limit:
            break
    return merged


def _build_expanded_retrieval_query(
    retrieval_query: str,
    *,
    wide: bool = False,
) -> str:
    normalized = " ".join((retrieval_query or "").split()).casefold()
    additions: list[str] = []
    for markers, expansion in _RETRIEVAL_EXPANSION_RULES:
        if any(marker in normalized for marker in markers):
            additions.append(expansion)
    if not additions:
        additions.append(
            "related research method findings evidence evaluation"
        )
    if wide:
        additions.append(
            "abstract introduction discussion conclusion findings limitations"
        )
    unique_additions = list(dict.fromkeys(additions))
    return (
        f"{' '.join((retrieval_query or '').split())} "
        f"{' '.join(unique_additions)}"
    ).strip()


def _search_expanded_local_contexts(
    db: Session,
    *,
    query: str,
    paper_id: int | None,
    paper_ids: list[int] | None,
    limit: int,
) -> list[dict]:
    if paper_id is not None:
        results = search_chunks_hybrid(
            db=db,
            query=query,
            limit=limit,
            paper_id=paper_id,
        )
        return _filter_single_paper_contexts(results, paper_id)
    if paper_ids is not None:
        return _dedupe_chat_contexts(
            _search_selected_papers(
                db,
                query=query,
                paper_ids=paper_ids,
                limit=limit,
            ),
            limit=limit,
        )
    return _dedupe_chat_contexts(
        search_chunks_hybrid(
            db=db,
            query=query,
            limit=limit,
            paper_id=None,
        ),
        limit=limit,
    )


def _chat_retrieval_insufficient(
    contexts: list[dict],
    filtered_contexts: list[dict],
    *,
    comparison_requested: bool,
) -> bool:
    if not contexts or not filtered_contexts:
        return True
    if comparison_requested:
        return len(_distinct_paper_ids(filtered_contexts)) < 2
    return False


def _stage_upload(
    file_handle,
    destination: Path,
    max_bytes: int,
    limit_message: str,
) -> int:
    destination.parent.mkdir(parents=True, exist_ok=True)
    total_size = 0
    prefix = b""
    created = False
    try:
        file_handle.seek(0)
        with destination.open("xb") as output:
            created = True
            while True:
                chunk = file_handle.read(1024 * 1024)
                if not chunk:
                    break
                if len(prefix) < 4:
                    prefix = (prefix + chunk)[:4]
                total_size += len(chunk)
                if total_size > max_bytes:
                    raise AppError(
                        limit_message,
                        code="FILE_TOO_LARGE",
                        status_code=400,
                    )
                output.write(chunk)
        if not total_size:
            raise AppError("上传文件为空。", code="EMPTY_FILE", status_code=400)
        if not prefix.startswith(b"%PDF"):
            raise AppError("文件内容不是有效的 PDF。", code="INVALID_PDF", status_code=400)
        return total_size
    except Exception:
        if created:
            try:
                destination.unlink(missing_ok=True)
            except OSError:
                logger.exception("Could not remove rejected staged upload %s", destination)
        raise


def _safe_import_filename(filename: str | None, file_number: int) -> str:
    if not filename:
        return f"file-{file_number}.pdf"
    basename = filename.replace("\\", "/").rsplit("/", 1)[-1]
    basename = re.sub(r"[\x00-\x1f\x7f]", "_", basename).strip()
    if basename in {"", ".", ".."}:
        return f"file-{file_number}.pdf"
    return basename[:512]


def _failed_staged_file(filename: str, size: int, message: str) -> dict:
    return {
        "filename": filename,
        "size": size,
        "status": "failed",
        "current_stage": "failed",
        "parse_status": "failed",
        "error_message": message,
    }


@router.post(
    "/import-jobs",
    status_code=202,
    response_model=PaperImportJobResponse,
)
async def create_paper_import_job(
    files: list[UploadFile] = File(...),
    db: Session = Depends(get_db),
):
    settings = get_settings()
    if not files:
        raise AppError("请选择至少一个 PDF 文件。", code="EMPTY_BATCH", status_code=400)
    if len(files) > settings.max_batch_files:
        raise AppError(
            f"单次最多允许导入 {settings.max_batch_files} 个文件。",
            code="BATCH_TOO_LARGE",
            status_code=400,
        )

    staged_files: list[dict] = []
    staged_paths: list[Path] = []
    staged_total = 0
    try:
        for file_number, upload in enumerate(files, start=1):
            filename = _safe_import_filename(upload.filename, file_number)
            reported_size = upload.size or 0
            if not upload.filename:
                staged_files.append(
                    _failed_staged_file(filename, reported_size, "请选择名称有效的 PDF 文件。")
                )
                continue
            if not filename.lower().endswith(".pdf"):
                staged_files.append(
                    _failed_staged_file(filename, reported_size, "仅支持 PDF 文件。")
                )
                continue
            remaining_batch_bytes = settings.max_batch_upload_mb * 1024 * 1024 - staged_total
            if remaining_batch_bytes <= 0:
                staged_files.append(
                    _failed_staged_file(
                        filename,
                        reported_size,
                        f"批次累计大小超过 {settings.max_batch_upload_mb}MB 限制。",
                    )
                )
                continue
            size_limit = min(settings.max_upload_bytes, remaining_batch_bytes)
            size_message = (
                f"文件大小超过 {settings.max_upload_mb}MB 限制。"
                if size_limit == settings.max_upload_bytes
                else f"批次累计大小超过 {settings.max_batch_upload_mb}MB 限制。"
            )
            destination = (
                settings.upload_path
                / IMPORT_DIRECTORY
                / f"{uuid4()}.pdf"
            )
            try:
                size = await asyncio.to_thread(
                    _stage_upload,
                    upload.file,
                    destination,
                    size_limit,
                    size_message,
                )
            except AppError as exc:
                staged_files.append(_failed_staged_file(filename, reported_size, exc.message))
                continue
            except OSError:
                logger.exception("Could not stage batch upload filename=%s", filename)
                staged_files.append(
                    _failed_staged_file(filename, reported_size, "服务器无法暂存此文件，请稍后重试。")
                )
                continue
            staged_paths.append(destination)
            staged_total += size
            staged_files.append(
                {"path": destination, "filename": filename, "size": size}
            )
        job = create_import_job(db, staged_files)
    except Exception:
        for path in staged_paths:
            path.unlink(missing_ok=True)
        raise
    finally:
        for upload in files:
            await upload.close()
    return success(serialize_import_job(job), status_code=202)


@router.get("/import-jobs", response_model=PaperImportJobListResponse)
def get_paper_import_jobs(db: Session = Depends(get_db)):
    return success(
        [serialize_import_job(job) for job in list_import_jobs(db)]
    )


@router.get("/import-jobs/{job_id}", response_model=PaperImportJobResponse)
def get_paper_import_job(job_id: str, db: Session = Depends(get_db)):
    return success(serialize_import_job(get_import_job(db, job_id)))


@router.post("/import-jobs/{job_id}/retry", response_model=PaperImportJobResponse)
def retry_paper_import_job(job_id: str, db: Session = Depends(get_db)):
    return success(serialize_import_job(retry_import_job(db, job_id)))


@router.post(
    "/import-jobs/{job_id}/items/{item_id}/retry",
    response_model=PaperImportJobResponse,
)
def retry_paper_import_item(
    job_id: str,
    item_id: str,
    db: Session = Depends(get_db),
):
    return success(serialize_import_job(retry_import_item(db, job_id, item_id)))


@router.get("/index/consistency")
def get_index_consistency(db: Session = Depends(get_db)):
    try:
        return success(audit_index_consistency(db))
    except Exception as exc:
        raise AppError(
            "无法检查向量索引，请确认 ChromaDB 和本地依赖可用。",
            code="INDEX_AUDIT_UNAVAILABLE",
            status_code=503,
            details=str(exc),
        ) from exc


@router.post(
    "/index/rebuild",
    status_code=202,
    response_model=PaperImportJobResponse,
)
def request_index_rebuild(db: Session = Depends(get_db)):
    try:
        audit = audit_index_consistency(db)
    except Exception as exc:
        raise AppError(
            "无法完成索引审计，未创建修复任务。",
            code="INDEX_AUDIT_UNAVAILABLE",
            status_code=503,
            details=str(exc),
        ) from exc

    if audit["unverifiable_vector_count"]:
        raise AppError(
            "部分向量无法读取，未创建定向修复任务。",
            code="INDEX_AUDIT_INCOMPLETE",
            status_code=503,
            details={
                "unverifiable_vector_count": audit["unverifiable_vector_count"],
                "read_error_count": audit["read_error_count"],
            },
        )

    if audit.get("parse_incomplete_page_count", 0):
        raise AppError(
            "存在未完成解析的 PDF 页面，不能创建完整索引修复任务。",
            code="PDF_PARSE_INCOMPLETE",
            status_code=409,
            details={
                "parse_incomplete_page_count": audit.get(
                    "parse_incomplete_page_count",
                    0,
                ),
                "parse_affected_paper_ids": audit.get(
                    "parse_affected_paper_ids",
                    [],
                ),
                "parse_issue_details": audit.get("parse_issue_details", []),
            },
        )

    job = create_index_rebuild_job(
        db,
        paper_ids=audit["affected_paper_ids"],
        include_reconciliation=bool(audit["orphan_vector_count"]),
    )
    return success(serialize_import_job(job), status_code=202)


@router.post("/upload")
async def upload_paper(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
):
    """
    上传 PDF 论文、解析文本并自动建立向量索引。
    """

    if not file.filename:
        raise AppError(
            "请选择要上传的 PDF 文件。",
            code="EMPTY_FILENAME",
            status_code=400,
        )

    settings = get_settings()
    max_upload_bytes = settings.max_upload_bytes
    content_chunks: list[bytes] = []
    total_size = 0

    try:
        while True:
            remaining = max_upload_bytes - total_size
            chunk = await file.read(min(1024 * 1024, remaining + 1))

            if not chunk:
                break

            total_size += len(chunk)
            if total_size > max_upload_bytes:
                raise AppError(
                    f"文件大小超过 {settings.max_upload_mb}MB 限制。",
                    code="FILE_TOO_LARGE",
                    status_code=400,
                )
            content_chunks.append(chunk)
    finally:
        await file.close()

    content = b"".join(content_chunks)

    paper = await asyncio.to_thread(
        create_or_resume_paper,
        db=db,
        filename=file.filename,
        content=content,
        content_type=file.content_type or "application/pdf",
        reject_if_complete=True,
    )

    completeness = get_paper_parse_completeness(db, paper.id)
    if not completeness.complete:
        paper.index_status = "failed"
        db.commit()
        db.refresh(paper)
        return success(
            serialize_paper(paper, include_pages=True),
            status_code=201,
        )

    # PDF 上传和解析成功后，自动建立向量索引
    try:
        indexed = await asyncio.to_thread(
            index_paper,
            db=db,
            paper_id=paper.id,
            force=False,
        )
    except Exception:
        db.rollback()
        logger.exception("Vector indexing failed for uploaded paper_id=%s", paper.id)
        _mark_index_failed(db, paper.id)
    else:
        if indexed.get("status") == "indexed":
            logger.info("Vector indexing completed for paper_id=%s", paper.id)
        else:
            logger.error(
                "Paper was saved but vector indexing did not complete: "
                "paper_id=%s status=%s reason=%s",
                paper.id,
                indexed.get("status"),
                indexed.get("message", "unknown"),
            )
            _mark_index_failed(db, paper.id)

    db.refresh(paper)

    return success(
        serialize_paper(
            paper,
            include_pages=True,
        ),
        status_code=201,
    )


def _mark_index_failed(db: Session, paper_id: int) -> None:
    try:
        db.rollback()
        paper = db.query(Paper).filter(Paper.id == paper_id).first()
        if paper is None:
            raise ValueError(f"Saved paper disappeared during indexing: {paper_id}")
        paper.index_status = "failed"
        db.commit()
    except Exception as exc:
        db.rollback()
        logger.exception("Could not persist failed indexing state for paper_id=%s", paper_id)
        raise AppError(
            "论文已保存，但无法记录向量索引失败状态。",
            code="INDEX_STATUS_UPDATE_FAILED",
            status_code=500,
        ) from exc


@router.get("")
def list_all_papers(
    db: Session = Depends(get_db),
):
    """
    获取论文库列表。
    """

    papers = list_papers(db)

    return success(
        [
            serialize_paper(
                paper,
                include_pages=False,
            )
            for paper in papers
        ]
    )


@router.get("/search")
def search_papers(
    q: str = "",
    db: Session = Depends(get_db),
):
    """
    使用 BM25 + BGE-M3 + RRF 进行混合检索。
    """

    if not q.strip():
        return success([])

    results = search_chunks_hybrid(
        db=db,
        query=q,
        limit=10,
    )

    return success(results)


@router.post(
    "/agent/chat",
    response_model=AgentChatResponse,
    responses={
        422: {
            "model": AgentChatValidationErrorResponse,
            "description": "请求参数不合法。",
        }
    },
)
def agent_chat(
    query: str,
    paper_id: int | None = None,
    paper_ids: list[int] | None = Query(default=None),
    answer_mode: Literal["auto", "general_knowledge"] = Query(
        default="auto",
    ),
    search_depth: Literal["normal", "wide"] = Query(
        default="normal",
    ),
    history: list[ChatHistoryMessage] | None = Body(
        default=None,
        max_length=MAX_CHAT_HISTORY_MESSAGES,
    ),
    db: Session = Depends(get_db),
):
    """
    论文智能问答。

    paper_id 有值：只检索指定论文。
    paper_id 为空：检索整个论文库。

    检索流程：
    BM25 + BGE-M3 -> RRF -> 证据相关性判断 -> DeepSeek
    """

    request_started_at = time.perf_counter()
    query = (query or "").strip()

    if not query:
        raise AppError(
            "问题不能为空。",
            code="EMPTY_QUERY",
            status_code=400,
        )
    if paper_id is not None and paper_ids is not None:
        raise AppError(
            "paper_id 与 paper_ids 不能同时使用。",
            code="INVALID_PAPER_SELECTION",
            status_code=422,
        )
    if paper_ids is not None:
        if len(paper_ids) < 2 or len(paper_ids) > 5:
            raise AppError(
                "多论文联合分析必须选择 2 至 5 篇论文。",
                code="INVALID_PAPER_SELECTION",
                status_code=422,
            )
        if len(set(paper_ids)) != len(paper_ids):
            raise AppError(
                "多论文联合分析不能重复选择论文。",
                code="DUPLICATE_PAPER_ID",
                status_code=422,
            )

    history = history or []
    _log_agent_chat_runtime(
        "request",
        question=query,
        answer_mode=answer_mode,
        search_depth=search_depth,
        paper_id=paper_id,
        paper_ids=paper_ids or [],
        history_messages=len(history),
    )
    intent = classify_intent(query, history)
    identified_paper_from_query: tuple[int, str] | None = None
    if (
        answer_mode != "general_knowledge"
        and paper_id is None
        and paper_ids is None
        and not _looks_like_multi_paper_query(query)
    ):
        identified_paper_from_query = _resolve_paper_from_query(
            db,
            query,
        )
        if identified_paper_from_query is not None:
            paper_id = identified_paper_from_query[0]
    has_selected_paper_scope = (
        paper_id is not None or paper_ids is not None
    )
    knowledge_source = (
        "generic_knowledge"
        if answer_mode == "general_knowledge"
        else resolve_knowledge_source(
            query,
            history,
            has_selected_paper_scope=has_selected_paper_scope,
        )
    )
    conversation_context = build_conversation_context(
        query,
        history,
        knowledge_source,
    )
    mixed_knowledge_query = (
        knowledge_source == "paper_evidence"
        and is_mixed_knowledge_query(
            query,
            history,
            has_selected_paper_scope=has_selected_paper_scope,
        )
    )
    evidence_query = (
        extract_paper_evidence_question(query)
        if mixed_knowledge_query
        else query
    )
    retrieval_query = build_retrieval_query(
        query,
        conversation_context,
    )

    print(
        f"\n=== 收到问答请求 ===\n"
        f"检索范围："
        f"{'单篇论文' if paper_id is not None else ('指定多篇论文' if paper_ids is not None else '全库')}\n"
        f"paper_id：{paper_id}\n"
        f"paper_ids：{paper_ids}\n"
        f"问题：{query}"
    )

    steps = [
        "🤖 已接收问题，准备检索文献。",
        f"🧭 意图识别完成：{intent}。",
    ]
    if (
        identified_paper_from_query is not None
        and knowledge_source != "generic_knowledge"
    ):
        steps.append(
            "🎯 已从问题中识别指定论文，"
            f"paper_id={identified_paper_from_query[0]}："
            f"《{identified_paper_from_query[1]}》。"
        )

    if knowledge_source == "generic_knowledge":
        general_materials: list[dict] = []
        wants_local_materials = (
            answer_mode == "general_knowledge"
            and _requires_local_paper_materials(
                query,
                paper_id=paper_id,
                paper_ids=paper_ids,
            )
        )
        if answer_mode == "general_knowledge":
            if wants_local_materials:
                steps.append(
                    "🌐 已按用户明确选择进入 DeepSeek 通用知识回答；"
                    "将使用候选论文材料，但不执行严格相关性硬过滤。"
                )
            else:
                steps.append(
                    "🌐 已按用户明确选择进入 DeepSeek 通用知识回答，"
                    "跳过本地论文检索与相关性过滤。"
                )
        else:
            steps.append("🌐 本轮使用通用知识模式，不检索或引用论文证据。")

        if wants_local_materials:
            general_materials = _collect_general_paper_materials(
                db,
                query=query,
                paper_id=paper_id,
                paper_ids=paper_ids,
            )
            if general_materials:
                material_titles = list(
                    dict.fromkeys(
                        item["paper_title"]
                        for item in general_materials
                        if item.get("paper_title")
                    )
                )
                steps.append(
                    "📚 已为通用分析提供 "
                    f"{len(general_materials)} 条当前检索范围内的候选论文材料；"
                    "材料未经过严格相关性硬过滤，也不会作为本地证据引用返回。"
                )
                steps.append(
                    "📄 候选论文材料涉及："
                    + "、".join(material_titles[:8])
                )
            else:
                steps.append(
                    "⚠️ 当前检索范围内没有可用候选论文材料，"
                    "不能虚构本地论文总结。"
                )
        _log_agent_chat_runtime(
            "local_retrieval",
            executed=wants_local_materials,
            strategy=(
                "hybrid_material_candidates_without_strict_filter"
                if wants_local_materials
                else "skipped_general_knowledge"
            ),
            candidate_materials=len(general_materials),
            candidate_papers=len(
                {
                    item.get("paper_id")
                    for item in general_materials
                    if item.get("paper_id") is not None
                }
            ),
            strict_filter_executed=False,
        )

        if wants_local_materials and not general_materials:
            _log_agent_chat_runtime(
                "response",
                final_mode="deepseek_general_material_gap",
                contexts=0,
                deepseek_called=False,
            )
            answer = _with_source_label(
                (
                    f"当前检索范围内没有找到可用于分析“{query}”的本地论文材料，"
                    "因此不能对本地论文作总结或比较。"
                    "你可以调整研究问题或检索范围后继续查找，"
                    "也可以先导入相关论文；如果希望讨论通用知识，"
                    "请直接提出明确的概念或分析问题。"
                ),
                GENERAL_KNOWLEDGE_LABEL,
            )
            steps.append("✅ 已返回明确的证据缺口与后续操作。")
            return success(
                {
                    "answer": answer,
                    "steps": steps,
                    "contexts": [],
                    "is_relevant": False,
                    "intent": intent,
                    "knowledge_source": knowledge_source,
                }
            )

        _log_agent_chat_runtime(
            "deepseek_call",
            call=True,
            purpose=(
                "local_material_general_analysis"
                if wants_local_materials
                else "general_knowledge"
            ),
            material_count=len(general_materials),
        )
        answer = _with_source_label(
            generate_general_knowledge_answer(
                query=query,
                conversation_context=conversation_context,
                intent=intent,
                material_context=general_materials,
                local_materials_requested=wants_local_materials,
            ),
            GENERAL_KNOWLEDGE_LABEL,
        )
        steps.append("✅ 通用知识回答生成完成。")
        _log_agent_chat_runtime(
            "response",
            final_mode=(
                "deepseek_general_with_local_materials"
                if wants_local_materials
                else "deepseek_general_knowledge"
            ),
            contexts=0,
            deepseek_called=True,
            material_count=len(general_materials),
        )
        return success(
            {
                "answer": answer,
                "steps": steps,
                "contexts": [],
                "is_relevant": False,
                "intent": intent,
                "knowledge_source": knowledge_source,
            }
        )

    if mixed_knowledge_query:
        steps.append(
            "🧩 已识别为混合问题：概念解释与本地论文证据将"
            "分来源呈现。"
        )

    if conversation_context:
        steps.append("🧩 已结合最近一轮相关对话理解当前追问。")

    # 检查单篇论文是否存在
    if paper_id is not None:

        paper = get_paper(
            db=db,
            paper_id=paper_id,
        )

        steps.append(
            f"🔍 检索范围：单篇论文《{paper.title}》"
        )

    elif paper_ids is not None:
        selected_rows = (
            db.query(Paper)
            .filter(Paper.id.in_(paper_ids))
            .all()
        )
        selected_map = {paper.id: paper for paper in selected_rows}
        missing_paper_ids = [
            selected_paper_id
            for selected_paper_id in paper_ids
            if selected_paper_id not in selected_map
        ]
        if missing_paper_ids:
            raise AppError(
                "多论文分析包含不存在的论文。",
                code="PAPER_NOT_FOUND",
                status_code=404,
                details={"paper_ids": missing_paper_ids},
            )
        selected_papers = [
            selected_map[selected_paper_id]
            for selected_paper_id in paper_ids
        ]
        steps.append(
            "🔍 检索范围：用户指定的 "
            f"{len(selected_papers)} 篇论文，逐篇独立检索"
        )

    else:
        steps.append(
            "🔍 检索范围：全库联合检索"
        )

    # 枚举型单篇问题需要更多候选证据；普通问答和全库问答保持原 Top-5。
    enumeration_query = (
        paper_id is not None
        and is_enumeration_query(retrieval_query)
    )
    retrieval_limit = 8 if enumeration_query else 5

    comparison_subqueries = (
        build_cross_paper_comparison_subqueries(
            retrieval_query,
            selected_paper_count=(
                len(paper_ids) if paper_ids is not None else 0
            ),
            intent=intent,
        )
        if paper_id is None
        else []
    )
    comparison_requested = (
        bool(comparison_subqueries)
        or intent == "comparative_analysis"
    )
    single_paper_dimension_subqueries = (
        build_single_paper_dimension_subqueries(
            retrieval_query,
            paper_title=paper.title,
        )
        if paper_id is not None
        else []
    )
    timing_request_id = (
        uuid4().hex
        if comparison_subqueries and paper_ids is None
        else None
    )

    should_scope_comparison = (
        comparison_subqueries
        or (
            comparison_requested
            and paper_id is None
            and paper_ids is None
        )
    )
    expanded_retrieval_query = _build_expanded_retrieval_query(
        retrieval_query,
        wide=True,
    )
    retrieval_strategy = "hybrid"
    if search_depth == "wide":
        retrieval_strategy = "hybrid_expanded_wide"
        retrieval_limit = max(12, retrieval_limit * 2)
        contexts = _search_expanded_local_contexts(
            db,
            query=expanded_retrieval_query,
            paper_id=paper_id,
            paper_ids=paper_ids,
            limit=retrieval_limit,
        )
        steps.append(
            "🧭 已按用户选择执行扩大检索：扩展关键词并提高本地召回数量，"
            "继续使用现有 BM25 + BGE-M3 + RRF 混合检索。"
        )
    elif comparison_subqueries:
        retrieval_strategy = "hybrid_comparison_dimensions"
        dimensions = "、".join(
            item["dimension"] for item in comparison_subqueries
        )
        steps.append(
            f"跨论文比较检索：按 {dimensions} 分别召回并融合证据。"
        )
        dimension_results = []
        if timing_request_id is not None:
            paper_ids_started_at = time.perf_counter()
            full_library_paper_ids = [
                row[0]
                for row in db.query(Paper.id)
                .distinct()
                .order_by(Paper.id.asc())
                .all()
            ]
            _log_agent_chat_timing(
                timing_request_id,
                "full_library_paper_ids",
                paper_ids_started_at,
                f"papers={len(full_library_paper_ids)}",
            )
        else:
            full_library_paper_ids = []
        for subquery_index, subquery in enumerate(comparison_subqueries):
            if paper_ids is not None:
                results = _search_selected_papers(
                    db,
                    query=subquery["query"],
                    paper_ids=paper_ids,
                    limit=COMPARISON_RESULTS_PER_SUBQUERY,
                )
            else:
                global_search_started_at = time.perf_counter()
                global_results = search_chunks_hybrid(
                    db=db,
                    query=subquery["query"],
                    limit=COMPARISON_RESULTS_PER_SUBQUERY,
                    paper_id=None,
                )
                _log_agent_chat_timing(
                    timing_request_id,
                    "comparison_global_retrieval",
                    global_search_started_at,
                    (
                        f"dimension_index={subquery_index + 1} "
                        f"dimension={subquery['dimension']} "
                        f"results={len(global_results)}"
                    ),
                )
                covered_paper_ids = {
                    int(item["paper_id"])
                    for item in global_results
                    if item.get("paper_id") is not None
                }
                uncovered_paper_ids = [
                    current_paper_id
                    for current_paper_id in full_library_paper_ids
                    if current_paper_id not in covered_paper_ids
                ]
                supplemental_paper_ids = []
                if uncovered_paper_ids:
                    supplemental_count = min(
                        MAX_FULL_LIBRARY_SUPPLEMENT_PAPERS_PER_SUBQUERY,
                        len(uncovered_paper_ids),
                    )
                    start_index = (
                        subquery_index
                        * MAX_FULL_LIBRARY_SUPPLEMENT_PAPERS_PER_SUBQUERY
                    ) % len(uncovered_paper_ids)
                    supplemental_paper_ids = [
                        uncovered_paper_ids[
                            (start_index + offset)
                            % len(uncovered_paper_ids)
                        ]
                        for offset in range(supplemental_count)
                    ]
                supplemental_started_at = time.perf_counter()
                supplemental_results = (
                    _search_selected_papers(
                        db,
                        query=subquery["query"],
                        paper_ids=supplemental_paper_ids,
                        limit=len(supplemental_paper_ids),
                    )
                    if supplemental_paper_ids
                    else []
                )
                _log_agent_chat_timing(
                    timing_request_id,
                    "comparison_supplemental_retrieval",
                    supplemental_started_at,
                    (
                        f"dimension_index={subquery_index + 1} "
                        f"dimension={subquery['dimension']} "
                        f"executed_papers={len(supplemental_paper_ids)} "
                        f"results={len(supplemental_results)}"
                    ),
                )
                results = [
                    *global_results,
                    *supplemental_results,
                ]
            dimension_results.append((subquery["dimension"], results))
        if timing_request_id is not None:
            comparison_fusion_started_at = time.perf_counter()
        contexts = fuse_comparison_results(
            dimension_results,
            limit=MAX_COMPARISON_CANDIDATES,
            max_per_paper=2,
        )
        if timing_request_id is not None:
            _log_agent_chat_timing(
                timing_request_id,
                "comparison_fusion",
                comparison_fusion_started_at,
                (
                    f"dimensions={len(dimension_results)} "
                    f"contexts={len(contexts)}"
                ),
            )
        retrieval_limit = len(contexts)
    elif single_paper_dimension_subqueries:
        retrieval_strategy = "hybrid_single_dimensions"
        dimensions = "、".join(
            item["dimension"]
            for item in single_paper_dimension_subqueries
        )
        steps.append(
            f"单篇多维度检索：针对指定论文按 {dimensions}"
            " 分别召回并融合不同页面的有效片段。"
        )
        dimension_results = []
        for subquery in single_paper_dimension_subqueries:
            results = _filter_single_paper_contexts(
                search_chunks_hybrid(
                    db=db,
                    query=subquery["query"],
                    limit=COMPARISON_RESULTS_PER_SUBQUERY,
                    paper_id=paper_id,
                ),
                paper_id,
            )
            dimension_results.append(
                (subquery["dimension"], results)
            )
        retrieval_limit = MAX_SINGLE_PAPER_DIMENSION_CANDIDATES
        contexts = fuse_single_paper_dimension_results(
            dimension_results,
            limit=retrieval_limit,
        )
    else:
        # 执行 BM25 + BGE-M3 混合检索
        if paper_ids is not None:
            retrieval_limit = max(retrieval_limit, len(paper_ids))
            contexts = _search_selected_papers(
                db,
                query=retrieval_query,
                paper_ids=paper_ids,
                limit=retrieval_limit,
            )
        else:
            contexts = search_chunks_hybrid(
                db=db,
                query=retrieval_query,
                limit=retrieval_limit,
                paper_id=paper_id,
            )
            if paper_id is not None:
                contexts = _filter_single_paper_contexts(
                    contexts,
                    paper_id,
                )

    # 统计检索来源
    bm25_count = sum(
        1
        for item in contexts
        if "bm25" in item.get("retrieval_sources", [])
    )

    vector_count = sum(
        1
        for item in contexts
        if "vector" in item.get("retrieval_sources", [])
    )

    hybrid_count = sum(
        1
        for item in contexts
        if item.get("retrieval_method") == "hybrid"
    )
    candidate_paper_ids = _distinct_paper_ids(contexts)
    _log_agent_chat_runtime(
        "local_retrieval",
        executed=True,
        strategy=retrieval_strategy,
        scope=(
            "single_paper"
            if paper_id is not None
            else "selected_papers"
            if paper_ids is not None
            else "full_library"
        ),
        candidate_papers=len(candidate_paper_ids),
        candidate_paper_ids=candidate_paper_ids[:20],
        candidate_chunks=len(contexts),
    )
    steps.append(
        "📚 本地混合检索已实际执行："
        f"策略 {retrieval_strategy}，召回 {len(candidate_paper_ids)} 篇论文、"
        f"{len(contexts)} 个文本块。"
    )

    steps.append(
        f"🔎 BM25 关键词检索完成，"
        f"参与最终结果的证据：{bm25_count} 条。"
    )

    steps.append(
        f"🧠 BGE-M3 语义检索完成，"
        f"参与最终结果的证据：{vector_count} 条。"
    )

    steps.append(
        f"🔗 RRF 融合排序完成，"
        f"共找到 {len(contexts)} 条最终证据，"
        f"其中双路命中 {hybrid_count} 条。"
    )

    if not contexts:
        steps.append(
            "⚠️ 首次本地检索没有找到候选证据；"
            "如为普通模式，将继续执行一次扩大检索。"
        )


    initial_context_count = len(contexts)
    filtered_contexts: list[dict] = []
    if contexts:
        steps.append(
            "🔍 正在逐条检查检索证据与用户问题的相关性。"
        )
        if timing_request_id is not None:
            relevance_filter_started_at = time.perf_counter()
        filtered_contexts = filter_relevant_contexts(
            query=query,
            contexts=contexts,
            contextual_query=retrieval_query,
            conversation_context=conversation_context,
        )
        if timing_request_id is not None:
            _log_agent_chat_timing(
                timing_request_id,
                "deepseek_relevance_filter",
                relevance_filter_started_at,
                (
                    f"input_contexts={len(contexts)} "
                    f"output_contexts={len(filtered_contexts)}"
                ),
            )

    removed_count = len(contexts) - len(filtered_contexts)
    _log_agent_chat_runtime(
        "local_filter",
        input_chunks=len(contexts),
        accepted_chunks=len(filtered_contexts),
        rejected_chunks=removed_count,
        strict_filter_executed=bool(contexts),
    )
    steps.append(
        f"🧹 证据过滤完成：原始 {len(contexts)} 条，"
        f"保留 {len(filtered_contexts)} 条，"
        f"排除 {removed_count} 条无关证据。"
    )

    expansion_attempted = False
    needs_expansion = _chat_retrieval_insufficient(
        contexts,
        filtered_contexts,
        comparison_requested=comparison_requested,
    )
    if search_depth == "normal" and needs_expansion:
        expansion_attempted = True
        auto_expanded_query = _build_expanded_retrieval_query(
            retrieval_query,
            wide=False,
        )
        expanded_limit = max(10, min(16, retrieval_limit * 2))
        expanded_candidates = _search_expanded_local_contexts(
            db,
            query=auto_expanded_query,
            paper_id=paper_id,
            paper_ids=paper_ids,
            limit=expanded_limit,
        )
        original_chunk_ids = {
            int(item["chunk_id"])
            for item in contexts
            if item.get("chunk_id") is not None
        }
        new_expanded_candidates = [
            item
            for item in expanded_candidates
            if int(item["chunk_id"]) not in original_chunk_ids
        ]
        new_expanded_candidates = _dedupe_chat_contexts(
            new_expanded_candidates,
            limit=expanded_limit,
        )
        _log_agent_chat_runtime(
            "expanded_retrieval",
            executed=True,
            strategy="hybrid_expanded_auto",
            query=auto_expanded_query,
            candidate_chunks=len(expanded_candidates),
            new_candidates=len(new_expanded_candidates),
        )
        steps.append(
            "🧭 首次证据不足，已自动执行一次扩大本地检索："
            f"新增 {len(new_expanded_candidates)} 个候选文本块。"
        )
        expanded_filtered: list[dict] = []
        if new_expanded_candidates:
            expanded_filtered = filter_relevant_contexts(
                query=query,
                contexts=new_expanded_candidates,
                contextual_query=auto_expanded_query,
                conversation_context=conversation_context,
            )
        contexts = _dedupe_chat_contexts(
            [*contexts, *new_expanded_candidates],
            limit=max(expanded_limit, len(contexts) + len(new_expanded_candidates)),
        )
        filtered_contexts = _dedupe_chat_contexts(
            [*filtered_contexts, *expanded_filtered],
            limit=max(expanded_limit, len(contexts)),
        )
        _log_agent_chat_runtime(
            "local_filter",
            input_chunks=len(new_expanded_candidates),
            accepted_chunks=len(expanded_filtered),
            rejected_chunks=(
                len(new_expanded_candidates) - len(expanded_filtered)
            ),
            strict_filter_executed=bool(new_expanded_candidates),
            phase="expanded",
        )
        steps.append(
            "🧹 扩大检索过滤完成："
            f"新增候选 {len(new_expanded_candidates)} 条，"
            f"新增有效证据 {len(expanded_filtered)} 条。"
        )

    _log_agent_chat_runtime(
        "retrieval_summary",
        strategy=(
            f"{retrieval_strategy}_plus_auto_expansion"
            if expansion_attempted
            else retrieval_strategy
        ),
        candidate_papers=len(_distinct_paper_ids(contexts)),
        candidate_chunks=len(contexts),
        accepted_chunks=len(filtered_contexts),
        rejected_chunks=len(contexts) - len(filtered_contexts),
        expansion_attempted=expansion_attempted,
    )

    # 过滤后没有相关证据，拒绝生成答案
    if not filtered_contexts:

        steps.append(
            (
                "⚠️ 首次检索与扩大检索后仍没有找到"
                if expansion_attempted or search_depth == "wide"
                else "⚠️ 没有找到"
            )
            + "与当前问题实质相关的论文证据，已停止自动论文回答。"
        )
        _log_agent_chat_runtime(
            "no_valid_evidence",
            expansion_attempted=expansion_attempted,
            search_depth=search_depth,
            candidate_chunks=len(contexts),
            accepted_chunks=0,
        )

        print(
            "=== 问答结束：逐条过滤后没有相关证据 ===\n"
        )
        if timing_request_id is not None:
            _log_agent_chat_timing(
                timing_request_id,
                "agent_chat_total",
                request_started_at,
            )

        expanded_suffix = (
            "首次检索及扩大检索后"
            if expansion_attempted or search_depth == "wide"
            else "本地论文库"
        )
        if not contexts:
            paper_gap = (
                f"{expanded_suffix}没有检索到与该问题相关的候选论文或片段；"
                + (
                    "当前证据不足以进行论文间比较。"
                    if comparison_requested
                    else "不能据此推断本地论文的研究结论。"
                )
            )
        elif comparison_requested:
            paper_gap = (
                f"{expanded_suffix}共检索到 {len(contexts)} 条候选证据，"
                "但均未通过相关性过滤；当前证据不足以进行论文间比较。"
            )
        else:
            paper_gap = (
                f"{expanded_suffix}共检索到 {len(contexts)} 条候选证据，"
                "但均未通过相关性过滤；当前论文证据不足，"
                "不能据此总结或推断论文结论。"
            )
        if mixed_knowledge_query:
            _log_agent_chat_runtime(
                "deepseek_call",
                call=True,
                purpose="mixed_general_explanation",
                mode="paper_evidence_and_general",
            )
            general_answer = generate_general_knowledge_answer(
                query=query,
                conversation_context=conversation_context,
                intent=intent,
            )
            answer = _compose_mixed_knowledge_answer(
                general_answer,
                paper_gap,
            )
        else:
            answer = _with_source_label(
                paper_gap,
                LOCAL_PAPER_SECTION_LABEL,
            )
        _log_agent_chat_runtime(
            "response",
            final_mode=(
                "mixed_evidence_and_general"
                if mixed_knowledge_query
                else "local_evidence"
            ),
            contexts=0,
            deepseek_called=mixed_knowledge_query,
        )
        return success(
            {
                "answer": answer,
                "steps": steps,
                "contexts": [],
                "is_relevant": False,
                "intent": intent,
                "knowledge_source": knowledge_source,
            }
        )

    answer_contexts = filtered_contexts
    comparison_not_allowed_reason: str | None = None
    single_related_paper_id: int | None = None

    if should_scope_comparison:
        filtered_paper_ids = _distinct_paper_ids(filtered_contexts)
        if is_explicit_cross_topic_comparison(query):
            if len(filtered_paper_ids) >= 2:
                steps.append(
                    "🧭 用户明确要求跨领域或跨主题比较，且已有"
                    f" {len(filtered_paper_ids)} 篇论文的有效过滤证据，"
                    "保留原始过滤证据作为比较范围。"
                )
            else:
                single_title = (
                    _paper_title_from_contexts(
                        filtered_contexts,
                        filtered_paper_ids[0],
                    )
                    if len(filtered_paper_ids) == 1
                    else "当前论文"
                )
                comparison_not_allowed_reason = (
                    "用户明确要求跨领域或跨主题比较，但过滤后仅得到"
                    f" {len(filtered_paper_ids)} 篇论文的证据；"
                    "至少需要两篇有效论文才能进行比较。"
                )
                if len(filtered_paper_ids) == 1:
                    comparison_not_allowed_reason = (
                        "用户明确要求跨领域或跨主题比较，但当前只有"
                        f"{single_title}一篇论文具有有效证据，"
                        "至少需要两篇有效论文才能进行比较。"
                    )
                    single_related_paper_id = filtered_paper_ids[0]
        elif (
            should_classify_automatic_comparison_papers(
                comparison_subqueries=comparison_subqueries,
                paper_id=paper_id,
                paper_ids=paper_ids,
            )
            or (
                comparison_requested
                and paper_id is None
                and paper_ids is None
            )
        ):
            if len(filtered_paper_ids) == 1:
                single_related_paper_id = filtered_paper_ids[0]
                single_title = _paper_title_from_contexts(
                    filtered_contexts,
                    single_related_paper_id,
                )
                comparison_not_allowed_reason = (
                    f"过滤后只有{single_title}一篇论文"
                    "具有有效证据，当前证据不足以进行跨论文比较。"
                )
                steps.append(
                    "⚠️ 仅有一篇论文具有有效证据，"
                    "跳过跨论文比较。"
                )
            else:
                try:
                    paper_profiles = load_comparison_paper_profiles(
                        db=db,
                        contexts=filtered_contexts,
                    )
                    grouping = classify_comparison_contexts(
                        contexts=filtered_contexts,
                        profiles=paper_profiles,
                    )
                    selection = select_comparison_answer_contexts(
                        filtered_contexts=filtered_contexts,
                        grouping=grouping,
                    )
                    steps.append(
                        "🧭 论文级保守归类完成："
                        f"直接比较论文 {len(grouping.primary_paper_ids)} 篇，"
                        f"具体方法关联候选 {len(grouping.bridge_paper_ids)} 篇，"
                        f"关联证据不足 {len(grouping.insufficient_paper_ids)} 篇。"
                    )
                    if selection.comparison_allowed:
                        answer_contexts = selection.contexts
                        steps.append(
                            "✅ 主比较集合包含 "
                            f"{len(selection.selected_paper_ids)} 篇主题相关的论文，"
                            f"将使用 {len(answer_contexts)} 条有效证据进行比较。"
                        )
                    elif selection.reason == "single_related_paper":
                        answer_contexts = selection.contexts
                        single_related_paper_id = (
                            selection.selected_paper_ids[0]
                        )
                        single_title = _paper_title_from_contexts(
                            filtered_contexts,
                            single_related_paper_id,
                        )
                        comparison_not_allowed_reason = (
                            "论文分组和证据检查后只有"
                            f"{single_title}一篇论文"
                            "具有可比较的有效证据，当前证据不足以进行跨论文比较。"
                        )
                    else:
                        answer_contexts = []
                        if grouping.bridge_paper_ids:
                            method_names = list(
                                dict.fromkeys(
                                    str(item.get("method") or "").strip()
                                    for item in grouping.bridge_matches
                                    if str(item.get("method") or "").strip()
                                )
                            )
                            methods = (
                                "、".join(method_names[:5])
                                if method_names
                                else "具体研究方法"
                            )
                            linked_titles = "、".join(
                                _paper_title_from_contexts(
                                    filtered_contexts,
                                    paper_id,
                                )
                                for paper_id in grouping.bridge_paper_ids
                            )
                            comparison_not_allowed_reason = (
                                "候选证据通过了相关性过滤，但没有找到至少"
                                "两篇具有实际共同研究主题的论文。当前仅发现"
                                f"{linked_titles}在{methods}这一层面的"
                                "具体方法关联，"
                                "它不足以构成同主题跨论文比较；当前证据不足。"
                            )
                        else:
                            comparison_not_allowed_reason = (
                                "候选论文通过了单条证据相关性过滤，但没有找到"
                                "至少两篇具有实际共同研究主题的论文，"
                                "也没有足够证据建立具体方法关联；"
                                "当前证据不足以进行论文间比较。"
                            )
                except Exception:
                    logger.exception(
                        "论文级保守归类失败，停止比较并保留证据缺口说明"
                    )
                    answer_contexts = []
                    comparison_not_allowed_reason = (
                        "论文主题保守归类未完成，无法确认至少两篇论文"
                        "具有实际主题关联；当前证据不足以进行比较。"
                    )
                    steps.append(
                        "⚠️ 论文级归类失败，未绕过主题分组生成比较。"
                    )
        else:
            if len(filtered_paper_ids) >= 2:
                steps.append(
                    "✅ 用户明确选择的多篇论文均有过滤后有效证据，"
                    "按所选论文进行比较。"
                )
            else:
                comparison_not_allowed_reason = (
                    "用户选择了多篇论文，但过滤后只有 "
                    f"{len(filtered_paper_ids)} 篇论文具有有效证据；"
                    "当前证据不足以进行跨论文比较。"
                )
                if len(filtered_paper_ids) == 1:
                    single_related_paper_id = filtered_paper_ids[0]
                    single_title = _paper_title_from_contexts(
                        filtered_contexts,
                        single_related_paper_id,
                    )
                    comparison_not_allowed_reason = (
                        "用户选择了多篇论文，但过滤后只有"
                        f"{single_title}一篇论文具有有效证据；"
                        "当前证据不足以进行跨论文比较。"
                    )

        if comparison_not_allowed_reason and not answer_contexts:
            steps.append(
                "⚠️ 比较条件不满足，未生成论文间比较。"
            )
            if mixed_knowledge_query:
                _log_agent_chat_runtime(
                    "deepseek_call",
                    call=True,
                    purpose="mixed_general_explanation",
                    mode="comparison_scope_gap",
                )
                general_answer = generate_general_knowledge_answer(
                    query=query,
                    conversation_context=conversation_context,
                    intent=intent,
                )
                answer = _compose_mixed_knowledge_answer(
                    general_answer,
                    comparison_not_allowed_reason,
                )
            else:
                answer = _with_source_label(
                    comparison_not_allowed_reason,
                    LOCAL_PAPER_SECTION_LABEL,
                )
            _log_agent_chat_runtime(
                "response",
                final_mode=(
                    "mixed_evidence_and_general"
                    if mixed_knowledge_query
                    else "local_evidence_insufficient"
                ),
                contexts=0,
                deepseek_called=mixed_knowledge_query,
            )
            return success(
                {
                    "answer": answer,
                    "steps": steps,
                    "contexts": [],
                    "is_relevant": False,
                    "intent": intent,
                    "knowledge_source": knowledge_source,
                }
            )

        if comparison_not_allowed_reason:
            answer_contexts = _without_comparison_dimensions(
                answer_contexts
            )
            steps.append(
                "↩️ 当前仅有单篇论文证据，改为仅总结该论文，"
                "不生成跨论文比较。"
            )

    # 只使用过滤后的证据生成答案
    steps.append(
        "✅ 已确认存在相关论文证据，"
        "正在根据筛选后的论文原文生成回答。"
    )

    if timing_request_id is not None:
        final_answer_started_at = time.perf_counter()
    _log_agent_chat_runtime(
        "deepseek_call",
        call=True,
        purpose=(
            "mixed_rag"
            if mixed_knowledge_query
            else "local_evidence_rag"
        ),
        context_count=len(answer_contexts),
        paper_count=len(_distinct_paper_ids(answer_contexts)),
        comparison_requested=comparison_requested,
    )
    paper_answer = generate_rag_answer(
        query=query if mixed_knowledge_query else evidence_query,
        contexts=answer_contexts,
        contextual_query=retrieval_query,
        conversation_context=conversation_context,
        intent=intent,
        mixed_knowledge=mixed_knowledge_query,
        paper_query=(
            evidence_query if mixed_knowledge_query else None
        ),
    )
    if timing_request_id is not None:
        _log_agent_chat_timing(
            timing_request_id,
            "deepseek_final_answer",
            final_answer_started_at,
            f"contexts={len(answer_contexts)}",
        )

    if comparison_not_allowed_reason and single_related_paper_id is not None:
        paper_answer = (
            f"{comparison_not_allowed_reason}\n\n"
            f"{paper_answer}"
        )
    if mixed_knowledge_query:
        answer = paper_answer.strip()
    else:
        answer = _with_source_label(
            paper_answer,
            LOCAL_PAPER_EVIDENCE_LABEL,
        )

    steps.append(
        "✅ 回答生成完成。"
    )
    _log_agent_chat_runtime(
        "response",
        final_mode=(
            "mixed_evidence_and_general"
            if mixed_knowledge_query
            else "local_evidence"
        ),
        contexts=len(answer_contexts),
        paper_count=len(_distinct_paper_ids(answer_contexts)),
        deepseek_called=True,
    )

    print(
        f"=== 问答完成：原始 {len(contexts)} 条证据，"
        f"最终返回 {len(answer_contexts)} 条证据 ===\n"
    )
    if timing_request_id is not None:
        _log_agent_chat_timing(
            timing_request_id,
            "agent_chat_total",
            request_started_at,
            f"evidence={len(answer_contexts)}",
        )

    return success(
        {
            "answer": answer,
            "steps": steps,
            "contexts": answer_contexts,
            "is_relevant": True,
            "intent": intent,
            "knowledge_source": knowledge_source,
        }
    )


def _resolve_paper_pdf_path(paper: Paper) -> Path:
    upload_root = get_settings().upload_path

    try:
        resolved_upload_root = upload_root.resolve(strict=True)
        resolved_pdf_path = Path(paper.file_path).resolve(strict=True)
    except (OSError, RuntimeError):
        raise AppError(
            "原始 PDF 文件不存在",
            code="PAPER_PDF_NOT_FOUND",
            status_code=404,
        ) from None

    try:
        resolved_pdf_path.relative_to(resolved_upload_root)
    except ValueError:
        raise AppError(
            "原始 PDF 路径不在允许的存储目录内",
            code="PAPER_PDF_PATH_FORBIDDEN",
            status_code=403,
        ) from None

    if not resolved_pdf_path.is_file():
        raise AppError(
            "原始 PDF 不是可读取的普通文件",
            code="PAPER_PDF_INVALID",
            status_code=415,
        )

    if resolved_pdf_path.suffix.lower() != ".pdf":
        raise AppError(
            "原始文件不是 PDF",
            code="PAPER_PDF_INVALID",
            status_code=415,
        )

    try:
        with resolved_pdf_path.open("rb") as pdf_file:
            header = pdf_file.read(5)
    except OSError:
        raise AppError(
            "原始 PDF 文件无法读取",
            code="PAPER_PDF_UNREADABLE",
            status_code=404,
        ) from None

    if header != b"%PDF-":
        raise AppError(
            "原始文件不是有效的 PDF",
            code="PAPER_PDF_INVALID",
            status_code=415,
        )

    return resolved_pdf_path


@router.get(
    "/{paper_id}/pdf",
    response_class=FileResponse,
)
def get_paper_pdf(
    paper_id: int,
    db: Session = Depends(get_db),
):
    """
    只读返回论文的原始 PDF 文件。
    """

    paper = get_paper(
        db=db,
        paper_id=paper_id,
    )
    pdf_path = _resolve_paper_pdf_path(paper)

    return FileResponse(
        path=pdf_path,
        media_type="application/pdf",
        filename=paper.original_filename,
        content_disposition_type="inline",
    )


@router.get("/{paper_id}")
def get_paper_detail(
    paper_id: int,
    db: Session = Depends(get_db),
):
    """
    获取论文详情及逐页文本。
    """

    paper = get_paper(
        db=db,
        paper_id=paper_id,
        with_pages=True,
    )

    return success(
        serialize_paper(
            paper,
            include_pages=True,
        )
    )


@router.post(
    "/{paper_id}/translate",
    response_model=PaperTranslationResponse,
)
def translate_paper_page_or_element(
    paper_id: int,
    request: PaperTranslationRequest,
    db: Session = Depends(get_db),
):
    """Translate an authoritative page or element without persisting the result."""
    return success(
        translate_paper_content(
            db,
            paper_id=paper_id,
            page_number=request.page_number,
            element_id=request.element_id,
            direction=request.direction,
        )
    )


@router.get("/{paper_id}/similar")
def get_similar_papers(
    paper_id: int,
    db: Session = Depends(get_db),
):
    try:
        candidates = find_similar_papers(db, paper_id)
    except ValueError as exc:
        raise AppError(str(exc), code="NOT_FOUND", status_code=404) from exc
    except RuntimeError as exc:
        raise AppError(
            "语义候选暂不可用，请检查本地 BGE-M3 模型和向量索引。",
            code="SIMILARITY_UNAVAILABLE",
            status_code=503,
            details=str(exc),
        ) from exc
    return success(candidates)


@router.get("/{paper_id}/versions")
def get_paper_versions(paper_id: int, db: Session = Depends(get_db)):
    return success(list_paper_versions(db, paper_id))


@router.post("/{paper_id}/versions")
def register_paper_version(
    paper_id: int,
    request: PaperVersionCreate,
    db: Session = Depends(get_db),
):
    return success(
        add_paper_version(
            db,
            paper_id,
            request.based_on_id,
            request.source,
        )
    )


@router.post("/{paper_id}/versions/{retained_paper_id}/retain")
def retain_version(
    paper_id: int,
    retained_paper_id: int,
    db: Session = Depends(get_db),
):
    return success(retain_paper_version(db, paper_id, retained_paper_id))


@router.get("/{paper_id}/versions/{other_paper_id}/diff")
def compare_versions(
    paper_id: int,
    other_paper_id: int,
    db: Session = Depends(get_db),
):
    return success(compare_paper_versions(db, paper_id, other_paper_id))


@router.delete("/{paper_id}/versions/{version_id}")
def remove_paper_version(
    paper_id: int,
    version_id: int,
    db: Session = Depends(get_db),
):
    versions = list_paper_versions(db, paper_id)
    if version_id not in {item["paper_id"] for item in versions}:
        raise AppError(
            "指定论文不属于当前版本组。",
            code="VERSION_NOT_FOUND",
            status_code=404,
        )
    deletion, cleanup_pending = delete_paper_with_cleanup(
        db=db,
        paper_id=version_id,
        delete_vectors=delete_paper_vectors,
    )
    if cleanup_pending:
        raise AppError(
            "版本记录已删除，但部分外部资源清理失败，服务将在下次启动时重试。",
            code="PAPER_CLEANUP_PENDING",
            status_code=503,
            details={"paper_id": version_id},
        )
    return success({"id": version_id, "deleted": True})


@router.delete("/{paper_id}")
def remove_paper(
    paper_id: int,
    db: Session = Depends(get_db),
):
    deletion, cleanup_pending = delete_paper_with_cleanup(
        db=db,
        paper_id=paper_id,
        delete_vectors=delete_paper_vectors,
    )
    if cleanup_pending:
        logger.error(
            "Paper database deletion committed but external cleanup remains pending: "
            "paper_id=%s journal=%s",
            paper_id,
            deletion.journal_path,
        )
        raise AppError(
            "论文记录已删除，但部分外部资源清理失败，服务将在下次启动时重试。",
            code="PAPER_CLEANUP_PENDING",
            status_code=503,
            details={"paper_id": paper_id},
        )
    else:
        logger.info("Paper deletion completed: paper_id=%s", paper_id)

    return success(
        {
            "id": paper_id,
            "deleted": True,
        }
    )
