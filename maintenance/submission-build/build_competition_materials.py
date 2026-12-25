from __future__ import annotations

import hashlib
import html
import math
import re
import shutil
import textwrap
import zipfile
import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

import fitz


PROJECT_ROOT = Path(__file__).resolve().parents[2]
SUBMISSION_DIR = PROJECT_ROOT / "submission" / "2026_传智杯省赛"
ASSETS_DIR = SUBMISSION_DIR / "assets"
SOURCE_DOC = SUBMISSION_DIR / "技术文档源稿.md"
DOCX_PATH = SUBMISSION_DIR / "NetResearchAI_省赛技术文档.docx"
PDF_PATH = SUBMISSION_DIR / "NetResearchAI_省赛技术文档.pdf"
FONT_PATH = Path("C:/Windows/Fonts/simhei.ttf")
SIMSUN_PATH = Path("C:/Windows/Fonts/simsun.ttc")
SCREENSHOT_DIR = (
    PROJECT_ROOT
    / "maintenance"
    / "backups"
    / "v0.5.0-final-acceptance"
)


@dataclass
class Block:
    kind: str
    text: str = ""
    level: int = 0
    rows: list[list[str]] | None = None
    path: str | None = None


def _clean_markdown(text: str) -> str:
    text = re.sub(r"!\[([^\]]*)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = text.replace("**", "").replace("`", "")
    return text.strip()


def _is_table_separator(line: str) -> bool:
    cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
    return bool(cells) and all(re.fullmatch(r":?-{3,}:?", cell) for cell in cells)


def parse_markdown(path: Path) -> list[Block]:
    lines = path.read_text(encoding="utf-8").splitlines()
    blocks: list[Block] = []
    index = 0
    paragraph: list[str] = []

    def flush_paragraph() -> None:
        nonlocal paragraph
        if paragraph:
            blocks.append(
                Block("paragraph", " ".join(value.strip() for value in paragraph))
            )
            paragraph = []

    while index < len(lines):
        raw = lines[index]
        stripped = raw.strip()
        if not stripped:
            flush_paragraph()
            index += 1
            continue
        if stripped == "<!-- pagebreak -->":
            flush_paragraph()
            blocks.append(Block("pagebreak"))
            index += 1
            continue
        image_match = re.fullmatch(r"!\[([^\]]*)\]\(([^)]+)\)", stripped)
        if image_match:
            flush_paragraph()
            blocks.append(
                Block(
                    "image",
                    text=image_match.group(1),
                    path=image_match.group(2),
                )
            )
            index += 1
            continue
        if stripped.startswith("```"):
            flush_paragraph()
            language = stripped[3:].strip()
            code_lines: list[str] = []
            index += 1
            while index < len(lines) and not lines[index].strip().startswith("```"):
                code_lines.append(lines[index])
                index += 1
            blocks.append(
                Block(
                    "code",
                    "\n".join(code_lines),
                    level=0 if not language else 1,
                )
            )
            index += 1
            continue
        heading = re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if heading:
            flush_paragraph()
            blocks.append(
                Block(
                    "heading",
                    _clean_markdown(heading.group(2)),
                    level=len(heading.group(1)),
                )
            )
            index += 1
            continue
        if stripped.startswith("|"):
            flush_paragraph()
            table_lines = [stripped]
            index += 1
            while index < len(lines) and lines[index].strip().startswith("|"):
                table_lines.append(lines[index].strip())
                index += 1
            rows = []
            for row_index, row_line in enumerate(table_lines):
                if row_index == 1 and _is_table_separator(row_line):
                    continue
                rows.append(
                    [
                        _clean_markdown(cell.strip())
                        for cell in row_line.strip().strip("|").split("|")
                    ]
                )
            blocks.append(Block("table", rows=rows))
            continue
        bullet = re.match(r"^[-*]\s+(.*)$", stripped)
        if bullet:
            flush_paragraph()
            blocks.append(Block("bullet", _clean_markdown(bullet.group(1))))
            index += 1
            continue
        numbered = re.match(r"^(\d+)\.\s+(.*)$", stripped)
        if numbered:
            flush_paragraph()
            blocks.append(
                Block(
                    "number",
                    f"{numbered.group(1)}. {_clean_markdown(numbered.group(2))}",
                )
            )
            index += 1
            continue
        paragraph.append(raw)
        index += 1
    flush_paragraph()
    return blocks


def _pdf_register_font(page: fitz.Page) -> None:
    page.insert_font(fontname="china", fontfile=str(FONT_PATH))


def _draw_text(
    page: fitz.Page,
    rect: fitz.Rect,
    text: str,
    *,
    size: float = 10,
    color: tuple[float, float, float] = (0.12, 0.16, 0.2),
    align: int = fitz.TEXT_ALIGN_LEFT,
) -> None:
    page.insert_textbox(
        rect,
        text,
        fontname="china",
        fontsize=size,
        color=color,
        align=align,
        lineheight=1.25,
    )


def _arrow(page: fitz.Page, start: fitz.Point, end: fitz.Point) -> None:
    color = (0.24, 0.38, 0.55)
    page.draw_line(start, end, color=color, width=1.2)
    angle = math.atan2(end.y - start.y, end.x - start.x)
    size = 7
    left = fitz.Point(
        end.x - size * math.cos(angle - math.pi / 6),
        end.y - size * math.sin(angle - math.pi / 6),
    )
    right = fitz.Point(
        end.x - size * math.cos(angle + math.pi / 6),
        end.y - size * math.sin(angle + math.pi / 6),
    )
    page.draw_polyline(
        [end, left, right, end],
        color=color,
        fill=color,
        width=0.5,
    )


def _diagram_box(
    page: fitz.Page,
    rect: fitz.Rect,
    text: str,
    *,
    fill: tuple[float, float, float],
    size: float = 13,
) -> None:
    page.draw_rect(
        rect,
        color=(0.32, 0.43, 0.55),
        fill=fill,
        width=1,
        radius=0.03,
    )
    _draw_text(
        page,
        rect + (8, 8, -8, -8),
        text,
        size=size,
        align=fitz.TEXT_ALIGN_CENTER,
    )


def _render_diagram(draw_fn, output: Path, width=1200, height=675) -> None:
    document = fitz.open()
    page = document.new_page(width=width, height=height)
    _pdf_register_font(page)
    page.draw_rect(
        page.rect,
        color=(1, 1, 1),
        fill=(0.975, 0.982, 0.992),
        width=0,
    )
    draw_fn(page)
    pixmap = page.get_pixmap(matrix=fitz.Matrix(2, 2), alpha=False)
    pixmap.save(output)
    document.close()


def build_diagrams() -> None:
    blue = (0.86, 0.92, 0.98)
    green = (0.88, 0.95, 0.91)
    orange = (0.99, 0.93, 0.84)
    purple = (0.93, 0.89, 0.98)
    gray = (0.91, 0.93, 0.96)

    def architecture(page: fitz.Page) -> None:
        _draw_text(
            page,
            fitz.Rect(35, 20, 1165, 55),
            "NetResearch AI 总体架构",
            size=24,
            align=fitz.TEXT_ALIGN_CENTER,
        )
        _diagram_box(page, fitz.Rect(430, 75, 770, 125), "Vue 3 科研工作台", fill=blue, size=16)
        _diagram_box(page, fitz.Rect(430, 155, 770, 205), "FastAPI REST API", fill=blue, size=16)
        service_boxes = [
            (45, "论文/PDF"),
            (225, "混合检索/RAG"),
            (405, "综述/写作"),
            (585, "文献发现"),
            (765, "Research Agent"),
            (945, "知识图谱"),
        ]
        for x, label in service_boxes:
            _diagram_box(page, fitz.Rect(x, 260, x + 155, 315), label, fill=green)
            _arrow(page, fitz.Point(600, 205), fitz.Point(x + 77, 260))
        _diagram_box(page, fitz.Rect(80, 405, 300, 460), "SQLite 结构化状态", fill=orange, size=15)
        _diagram_box(page, fitz.Rect(340, 405, 560, 460), "Chroma 向量索引", fill=orange, size=15)
        _diagram_box(page, fitz.Rect(600, 405, 820, 460), "PDF / OCR / 文件", fill=orange, size=15)
        _diagram_box(page, fitz.Rect(860, 405, 1120, 460), "OpenAI-compatible LLM API", fill=purple, size=14)
        for x in (190, 450, 710, 990):
            _arrow(page, fitz.Point(x, 315), fitz.Point(x, 405))
        _diagram_box(
            page,
            fitz.Rect(160, 535, 1040, 605),
            "证据链：论文 ID · 页码 · Chunk · 原文 · 哈希 · 任务状态",
            fill=gray,
            size=16,
        )
        _arrow(page, fitz.Point(600, 460), fitz.Point(600, 535))

    def rag(page: fitz.Page) -> None:
        _draw_text(
            page,
            fitz.Rect(35, 20, 1165, 55),
            "RAG 与证据溯源链路",
            size=24,
            align=fitz.TEXT_ALIGN_CENTER,
        )
        items = [
            (40, "用户问题\n+ 论文范围"),
            (235, "BM25\n关键词召回"),
            (430, "BGE-M3\n语义召回"),
            (625, "RRF\n排序融合"),
            (820, "相关证据\n过滤"),
            (1015, "外部 LLM\n基于证据回答"),
        ]
        centers = []
        for x, label in items:
            rect = fitz.Rect(x, 220, x + 145, 320)
            _diagram_box(page, rect, label, fill=blue if x < 600 else green, size=13)
            centers.append(rect)
        for left, right in zip(centers, centers[1:]):
            _arrow(
                page,
                fitz.Point(left.x1, (left.y0 + left.y1) / 2),
                fitz.Point(right.x0, (right.y0 + right.y1) / 2),
            )
        _diagram_box(
            page,
            fitz.Rect(250, 415, 950, 475),
            "回答来源：paper_id · page_number · chunk_id · evidence_text",
            fill=orange,
            size=15,
        )
        _arrow(page, fitz.Point(1087, 320), fitz.Point(600, 415))
        _draw_text(
            page,
            fitz.Rect(100, 555, 1100, 620),
            "本地全文证据与外部摘要证据分开标识；无有效证据时不伪装论文结论。",
            size=15,
            align=fitz.TEXT_ALIGN_CENTER,
        )

    def agent(page: fitz.Page) -> None:
        _draw_text(
            page,
            fitz.Rect(35, 20, 1165, 55),
            "Research Agent 执行与恢复流程",
            size=24,
            align=fitz.TEXT_ALIGN_CENTER,
        )
        stages = [
            (45, 100, "研究目标"),
            (255, 100, "Planner\n计划草稿"),
            (465, 100, "用户编辑\n与确认"),
            (675, 100, "Worker 租约\n领取 Run"),
            (885, 100, "Executor\n节点与工具"),
            (995, 300, "证据校验\n与恢复"),
            (735, 300, "最终报告"),
        ]
        rects = []
        for x, y, label in stages:
            width = 160 if x < 1000 else 165
            rect = fitz.Rect(x, y, x + width, y + 95)
            _diagram_box(page, rect, label, fill=green if y == 100 else orange, size=13)
            rects.append(rect)
        for left, right in zip(rects[:5], rects[1:5]):
            _arrow(
                page,
                fitz.Point(left.x1, (left.y0 + left.y1) / 2),
                fitz.Point(right.x0, (right.y0 + right.y1) / 2),
            )
        _arrow(page, fitz.Point(965, 195), fitz.Point(1060, 300))
        _arrow(page, fitz.Point(995, 395), fitz.Point(815, 395))
        _diagram_box(
            page,
            fitz.Rect(130, 510, 1070, 575),
            "SQLite 租约 + Heartbeat + Generation Fencing + 幂等节点 + 预算限制",
            fill=purple,
            size=14,
        )
        _arrow(page, fitz.Point(600, 505), fitz.Point(600, 575))

    def knowledge_graph(page: fitz.Page) -> None:
        _draw_text(
            page,
            fitz.Rect(35, 20, 1165, 55),
            "科研知识图谱数据链",
            size=24,
            align=fitz.TEXT_ALIGN_CENTER,
        )
        items = [
            (35, "Paper 元数据"),
            (220, "页面 / Chunk"),
            (405, "引用 Reference"),
            (590, "规则与上下文抽取"),
            (790, "知识节点 / 证据边"),
            (990, "分析与前端"),
        ]
        boxes = []
        for x, label in items:
            rect = fitz.Rect(x, 180, x + 160, 285)
            _diagram_box(page, rect, label, fill=blue if x < 590 else green, size=13)
            boxes.append(rect)
        for left, right in zip(boxes, boxes[1:]):
            _arrow(
                page,
                fitz.Point(left.x1, (left.y0 + left.y1) / 2),
                fitz.Point(right.x0, (right.y0 + right.y1) / 2),
            )
        _diagram_box(
            page,
            fitz.Rect(220, 360, 980, 425),
            "Paper · Author · Topic · Method · Dataset · Model · Finding · Institution",
            fill=orange,
            size=14,
        )
        _diagram_box(
            page,
            fitz.Rect(220, 455, 980, 520),
            "CITES · AUTHORED_BY · STUDIES · USES_* · SUPPORTS · CONTRADICTS · EXTENDS",
            fill=purple,
            size=13,
        )
        _draw_text(
            page,
            fitz.Rect(100, 555, 1100, 620),
            "每条边绑定 paper_id、page_number、chunk_id、evidence_text、confidence",
            size=15,
            align=fitz.TEXT_ALIGN_CENTER,
        )

    def layered_architecture(page: fitz.Page) -> None:
        _draw_text(
            page,
            fitz.Rect(35, 20, 1165, 55),
            "前后端分层与模块调用关系",
            size=24,
            align=fitz.TEXT_ALIGN_CENTER,
        )
        layers = [
            (80, "表现层", "Vue 3 页面 · Router · Element Plus · ECharts · Axios"),
            (195, "接口层", "FastAPI 路由 · Pydantic 校验 · 统一 success/error 响应"),
            (310, "业务层", "论文解析 · 检索问答 · 综述 · 发现 · Agent · 知识图谱"),
            (425, "基础设施", "SQLAlchemy · Import Worker · Agent Worker · 引用匹配"),
            (540, "数据与外部服务", "SQLite · PDF 文件 · Chroma/BGE-M3 · OpenAI-compatible LLM · arXiv"),
        ]
        for y, title, detail in layers:
            page.draw_rect(
                fitz.Rect(100, y, 1100, y + 82),
                color=(0.35, 0.48, 0.62),
                fill=blue if y in {80, 195} else green if y in {310, 425} else orange,
                width=1,
                radius=0.02,
            )
            _draw_text(
                page,
                fitz.Rect(120, y + 8, 250, y + 72),
                title,
                size=16,
                align=fitz.TEXT_ALIGN_CENTER,
            )
            _draw_text(
                page,
                fitz.Rect(270, y + 8, 1070, y + 72),
                detail,
                size=13,
                align=fitz.TEXT_ALIGN_CENTER,
            )
        for y in (162, 277, 392, 507):
            _arrow(page, fitz.Point(600, y), fitz.Point(600, y + 33))

    def pdf_pipeline(page: fitz.Page) -> None:
        _draw_text(
            page,
            fitz.Rect(35, 20, 1165, 55),
            "PDF 导入、解析、分块、向量化与索引持久化",
            size=23,
            align=fitz.TEXT_ALIGN_CENTER,
        )
        top = [
            (35, "PDF 上传/批量入队"),
            (230, "格式·大小·哈希校验"),
            (425, "PyMuPDF 按页解析"),
            (620, "扫描页可选 OCR"),
            (815, "Element + Chunk 生成"),
            (1010, "索引与向量化"),
        ]
        boxes = []
        for x, label in top:
            rect = fitz.Rect(x, 145, x + 150, 235)
            _diagram_box(page, rect, label, fill=blue, size=12)
            boxes.append(rect)
        for left, right in zip(boxes, boxes[1:]):
            _arrow(
                page,
                fitz.Point(left.x1, 190),
                fitz.Point(right.x0, 190),
            )
        bottom = [
            (145, "SQLite\nPaper / Page / Element / Chunk"),
            (445, "PDF 文件存储\nSHA-256 + 待清理状态"),
            (745, "Chroma\n稳定 Chunk ID + metadata"),
        ]
        for x, label in bottom:
            _diagram_box(
                page,
                fitz.Rect(x, 365, x + 270, 460),
                label,
                fill=orange,
                size=13,
            )
        _arrow(page, fitz.Point(1085, 235), fitz.Point(880, 365))
        _arrow(page, fitz.Point(880, 235), fitz.Point(580, 365))
        _arrow(page, fitz.Point(690, 235), fitz.Point(280, 365))
        _diagram_box(
            page,
            fitz.Rect(190, 535, 1010, 600),
            "页级检查点 · 失败页重试 · 内容哈希 · 索引一致性审计 · Lease/Fencing",
            fill=purple,
            size=14,
        )

    def api_flow(page: fitz.Page) -> None:
        _draw_text(
            page,
            fitz.Rect(35, 20, 1165, 55),
            "典型 API 请求与数据依赖关系",
            size=24,
            align=fitz.TEXT_ALIGN_CENTER,
        )
        boxes = [
            (50, 190, "浏览器页面\nAxios 请求"),
            (270, 190, "Vite /api 代理\nFastAPI 路由"),
            (490, 190, "Pydantic\n参数校验"),
            (710, 190, "业务 Service\n业务编排"),
            (930, 80, "SQLite\n状态与结果"),
            (930, 225, "Chroma / LLM\n向量与生成"),
            (710, 455, "统一响应\nsuccess/data/error"),
            (490, 455, "前端状态更新\n加载/错误/恢复"),
        ]
        rects = {}
        for x, y, label in boxes:
            rect = fitz.Rect(x, y, x + 170, y + 100)
            _diagram_box(
                page,
                rect,
                label,
                fill=blue if y == 190 else green if y in {80, 225} else orange,
                size=12,
            )
            rects[label] = rect
        sequence = [
            "浏览器页面\nAxios 请求",
            "Vite /api 代理\nFastAPI 路由",
            "Pydantic\n参数校验",
            "业务 Service\n业务编排",
        ]
        for left_label, right_label in zip(sequence, sequence[1:]):
            left = rects[left_label]
            right = rects[right_label]
            _arrow(
                page,
                fitz.Point(left.x1, left.y0 + 50),
                fitz.Point(right.x0, right.y0 + 50),
            )
        service = rects["业务 Service\n业务编排"]
        _arrow(page, fitz.Point(service.x1, 220), fitz.Point(930, 130))
        _arrow(page, fitz.Point(service.x1, 260), fitz.Point(930, 275))
        response = rects["统一响应\nsuccess/data/error"]
        _arrow(page, fitz.Point(760, 290), fitz.Point(760, 455))
        _arrow(page, fitz.Point(710, 505), fitz.Point(660, 505))

    def data_model(page: fitz.Page) -> None:
        _draw_text(
            page,
            fitz.Rect(35, 20, 1165, 55),
            "SQLite 核心数据模型关系",
            size=24,
            align=fitz.TEXT_ALIGN_CENTER,
        )
        paper = fitz.Rect(470, 245, 730, 345)
        _diagram_box(page, paper, "Paper\n论文主记录", fill=(0.78, 0.88, 0.98), size=16)
        related = [
            (55, 70, "PaperPage\n页码/文本"),
            (270, 70, "PaperElement\n结构/References"),
            (50, 260, "PaperChunk\n检索块"),
            (920, 70, "PaperImportJob/Item\n批量任务"),
            (930, 260, "PaperVersion\n版本关系"),
            (860, 500, "CitationReference/Edge\n引用图谱"),
            (510, 535, "KnowledgeNode/Edge\n科研知识图谱"),
            (165, 535, "ResearchAgentRun\nNode/Tool/Evidence"),
            (35, 410, "ExternalPaper\nFavorite/Tracking\nDailyRecommendation"),
            (340, 410, "LiteratureReviewRecord\n综述任务"),
        ]
        for x, y, label in related:
            rect = fitz.Rect(x, y, x + 230, y + 92)
            _diagram_box(
                page,
                rect,
                label,
                fill=green if y < 250 else orange,
                size=11,
            )
            start = fitz.Point(
                min(max(x + 115, paper.x0), paper.x1),
                min(max(y + 46, paper.y0), paper.y1),
            )
            end = fitz.Point(
                min(max(start.x, rect.x0), rect.x1),
                min(max(start.y, rect.y0), rect.y1),
            )
            if start != end:
                page.draw_line(start, end, color=(0.50, 0.61, 0.72), width=0.8)

    _render_diagram(architecture, ASSETS_DIR / "project-architecture.png")
    _render_diagram(rag, ASSETS_DIR / "rag-flow.png")
    _render_diagram(agent, ASSETS_DIR / "agent-flow.png")
    _render_diagram(knowledge_graph, ASSETS_DIR / "kg-flow.png")
    _render_diagram(
        layered_architecture,
        ASSETS_DIR / "layered-architecture.png",
        height=675,
    )
    _render_diagram(
        pdf_pipeline,
        ASSETS_DIR / "pdf-ingestion-pipeline.png",
        height=675,
    )
    _render_diagram(
        api_flow,
        ASSETS_DIR / "api-call-flow.png",
        height=675,
    )
    _render_diagram(
        data_model,
        ASSETS_DIR / "data-model.png",
        height=675,
    )


def copy_screenshots() -> None:
    for name in (
        "knowledge-graph-initial.png",
        "knowledge-graph-node-detail.png",
        "knowledge-graph-analysis.png",
    ):
        shutil.copy2(SCREENSHOT_DIR / name, ASSETS_DIR / name)


def _wrap_text(text: str, width: float, size: float, font: fitz.Font) -> list[str]:
    text = _clean_markdown(text)
    if not text:
        return [""]
    lines: list[str] = []
    current = ""
    for char in text:
        candidate = current + char
        if current and font.text_length(candidate, fontsize=size) > width:
            split = current.rfind(" ")
            if split > 0 and len(current) - split < 18:
                lines.append(current[:split].rstrip())
                current = current[split + 1 :] + char
            else:
                lines.append(current.rstrip())
                current = char
        else:
            current = candidate
    if current:
        lines.append(current.rstrip())
    return lines or [""]


class PDFRenderer:
    def __init__(self, output: Path, document_label: str = "省赛技术文档"):
        self.output = output
        self.document_label = document_label
        self.doc = fitz.open()
        self.font = fitz.Font(fontfile=str(FONT_PATH))
        self.width = 595
        self.height = 842
        self.margin_x = 45
        self.margin_top = 48
        self.margin_bottom = 46
        self.page: fitz.Page | None = None
        self.y = 0.0
        self.headings: list[tuple[int, str, int]] = []

    @property
    def usable_width(self) -> float:
        return self.width - self.margin_x * 2

    def new_page(self) -> None:
        self.page = self.doc.new_page(width=self.width, height=self.height)
        _pdf_register_font(self.page)
        self.y = self.margin_top

    def ensure_space(self, height: float) -> None:
        if self.page is None:
            self.new_page()
        assert self.page is not None
        if self.y + height > self.height - self.margin_bottom:
            self.new_page()

    def add_spacing(self, amount: float) -> None:
        self.y += amount

    def add_heading(self, text: str, level: int) -> None:
        if level <= 2:
            self.ensure_space(38)
            if self.y > self.margin_top + 10:
                self.add_spacing(7)
            size = 17 if level == 1 else 15
            self.page.draw_rect(
                fitz.Rect(self.margin_x, self.y, self.margin_x + 4, self.y + size + 4),
                color=(0.15, 0.38, 0.64),
                fill=(0.15, 0.38, 0.64),
                width=0,
            )
            _draw_text(
                self.page,
                fitz.Rect(self.margin_x + 10, self.y - 2, self.width - self.margin_x, self.y + 30),
                text,
                size=size,
                color=(0.08, 0.20, 0.34),
            )
            self.y += 34
        else:
            self.ensure_space(28)
            _draw_text(
                self.page,
                fitz.Rect(self.margin_x, self.y, self.width - self.margin_x, self.y + 24),
                text,
                size=11.5,
                color=(0.12, 0.30, 0.50),
            )
            self.y += 25
        if level <= 3:
            self.headings.append((level, text, len(self.doc)))

    def add_paragraph(self, text: str, *, size=9.4) -> None:
        lines = _wrap_text(text, self.usable_width, size, self.font)
        line_height = size * 1.62
        for line in lines:
            self.ensure_space(line_height)
            _draw_text(
                self.page,
                fitz.Rect(
                    self.margin_x,
                    self.y,
                    self.width - self.margin_x,
                    self.y + line_height + 2,
                ),
                line,
                size=size,
            )
            self.y += line_height
        self.y += 3

    def add_bullet(self, text: str, marker: str = "-") -> None:
        lines = _wrap_text(text, self.usable_width - 18, 9.2, self.font)
        line_height = 14.5
        for index, line in enumerate(lines):
            self.ensure_space(line_height)
            if index == 0:
                _draw_text(
                    self.page,
                    fitz.Rect(self.margin_x, self.y, self.margin_x + 14, self.y + 15),
                    marker,
                    size=9.2,
                )
            _draw_text(
                self.page,
                fitz.Rect(self.margin_x + 17, self.y, self.width - self.margin_x, self.y + 16),
                line,
                size=9.2,
            )
            self.y += line_height
        self.y += 2

    def add_code(self, text: str) -> None:
        lines = []
        for raw in text.splitlines() or [""]:
            lines.extend(textwrap.wrap(raw, width=82) or [""])
        rect_height = 10 + max(1, len(lines)) * 11
        self.ensure_space(rect_height + 8)
        rect = fitz.Rect(
            self.margin_x,
            self.y,
            self.width - self.margin_x,
            self.y + rect_height,
        )
        self.page.draw_rect(
            rect,
            color=(0.85, 0.88, 0.92),
            fill=(0.95, 0.96, 0.98),
            width=0.5,
            radius=0.02,
        )
        y = self.y + 7
        for line in lines:
            self.page.insert_text(
                fitz.Point(self.margin_x + 8, y + 7),
                line,
                fontname="cour",
                fontsize=7.6,
                color=(0.15, 0.18, 0.22),
            )
            y += 11
        self.y += rect_height + 7

    def add_table(self, rows: list[list[str]]) -> None:
        if not rows:
            return
        column_count = max(len(row) for row in rows)
        normalized = [row + [""] * (column_count - len(row)) for row in rows]
        if column_count > 1:
            first_weight = 1.25 if column_count <= 3 else 1.4
            weights = [first_weight] + [1.0] * (column_count - 1)
            total_weight = sum(weights)
            widths = [
                self.usable_width * weight / total_weight for weight in weights
            ]
        else:
            widths = [self.usable_width]
        for row_index, row in enumerate(normalized):
            size = 7.8
            cell_lines = [
                _wrap_text(cell, width - 8, size, self.font)
                for cell, width in zip(row, widths)
            ]
            row_height = max(18, max(len(lines) for lines in cell_lines) * 11 + 8)
            if self.y + row_height > self.height - self.margin_bottom:
                self.new_page()
                if row_index == 0:
                    pass
            x = self.margin_x
            for cell, width, lines in zip(row, widths, cell_lines):
                rect = fitz.Rect(x, self.y, x + width, self.y + row_height)
                self.page.draw_rect(
                    rect,
                    color=(0.72, 0.77, 0.83),
                    fill=(0.88, 0.92, 0.96) if row_index == 0 else (1, 1, 1),
                    width=0.45,
                )
                text_y = self.y + 4
                for line in lines:
                    _draw_text(
                        self.page,
                        fitz.Rect(x + 4, text_y, x + width - 4, text_y + 12),
                        line,
                        size=size,
                    )
                    text_y += 11
                x += width
            self.y += row_height
        self.y += 7

    def add_image(self, image_path: Path, caption: str) -> None:
        with fitz.open(image_path) as image_doc:
            pix = image_doc[0]
            image_width = pix.rect.width
            image_height = pix.rect.height
        target_width = min(self.usable_width, self.usable_width)
        target_height = target_width * image_height / image_width
        if target_height > self.height - self.margin_top - self.margin_bottom - 30:
            target_height = self.height - self.margin_top - self.margin_bottom - 30
            target_width = target_height * image_width / image_height
        if self.y + target_height + 24 > self.height - self.margin_bottom:
            self.new_page()
        x = (self.width - target_width) / 2
        rect = fitz.Rect(x, self.y, x + target_width, self.y + target_height)
        self.page.insert_image(rect, filename=str(image_path))
        self.y += target_height + 5
        _draw_text(
            self.page,
            fitz.Rect(self.margin_x, self.y, self.width - self.margin_x, self.y + 16),
            caption,
            size=8,
            color=(0.36, 0.40, 0.45),
            align=fitz.TEXT_ALIGN_CENTER,
        )
        self.y += 20

    def add_pagebreak(self) -> None:
        self.new_page()

    def draw_cover(self) -> None:
        page = self.doc.new_page(width=self.width, height=self.height)
        _pdf_register_font(page)
        page.draw_rect(
            fitz.Rect(0, 0, self.width, 248),
            color=(0.08, 0.25, 0.46),
            fill=(0.08, 0.25, 0.46),
            width=0,
        )
        _draw_text(
            page,
            fitz.Rect(52, 56, self.width - 52, 95),
            "NETRESEARCH AI",
            size=13,
            color=(0.68, 0.84, 0.97),
        )
        _draw_text(
            page,
            fitz.Rect(52, 105, self.width - 52, 185),
            "证据优先的自主科研\n知识图谱工作台",
            size=29,
            color=(1, 1, 1),
        )
        _draw_text(
            page,
            fitz.Rect(52, 285, self.width - 52, 455),
            f"{self.document_label}\n\n"
            "2026 第九届传智杯全国大学生\n"
            "数智创新与 AI 应用大赛\n"
            "AI 大模型创新应用挑战赛（个人赛）",
            size=17,
            color=(0.12, 0.20, 0.30),
        )
        _draw_text(
            page,
            fitz.Rect(52, 640, self.width - 52, 760),
            "正式版本：v0.5.0\n"
            "GitHub：https://github.com/nanang725/NetResearchAI\n"
            "材料生成日期：2026-11-18",
            size=11,
            color=(0.30, 0.36, 0.44),
        )

    def draw_toc(self, page_index: int = 1) -> None:
        page = self.doc[page_index]
        _pdf_register_font(page)
        _draw_text(
            page,
            fitz.Rect(45, 40, self.width - 45, 75),
            "目录",
            size=22,
            color=(0.08, 0.25, 0.46),
        )
        y = 95
        for level, title, page_number in self.headings:
            if level != 2:
                continue
            _draw_text(
                page,
                fitz.Rect(55, y, self.width - 55, y + 18),
                title,
                size=9.5,
            )
            _draw_text(
                page,
                fitz.Rect(self.width - 75, y, self.width - 45, y + 18),
                str(page_number),
                size=9.5,
                align=fitz.TEXT_ALIGN_RIGHT,
            )
            y += 22
        self.toc_page_index = 1

    def render(self, blocks: Iterable[Block], source_root: Path) -> None:
        self.draw_cover()
        toc_page = self.doc.new_page(
            pno=1,
            width=self.width,
            height=self.height,
        )
        self.new_page()
        for block in blocks:
            if block.kind == "heading":
                self.add_heading(block.text, block.level)
            elif block.kind == "paragraph":
                self.add_paragraph(block.text)
            elif block.kind == "bullet":
                self.add_bullet(block.text)
            elif block.kind == "number":
                self.add_bullet(block.text, marker="")
            elif block.kind == "code":
                self.add_code(block.text)
            elif block.kind == "table":
                self.add_table(block.rows or [])
            elif block.kind == "image":
                self.add_image((source_root / (block.path or "")).resolve(), block.text)
            elif block.kind == "pagebreak":
                self.add_pagebreak()
        self.draw_toc(1)
        for page_index in range(2, len(self.doc)):
            page = self.doc[page_index]
            _draw_text(
                page,
                fitz.Rect(45, self.height - 30, self.width - 45, self.height - 15),
                f"NetResearch AI {self.document_label} · v0.5.0 · {page_index + 1}",
                size=7.2,
                color=(0.48, 0.52, 0.58),
                align=fitz.TEXT_ALIGN_CENTER,
            )
        self.doc.set_metadata(
            {
                "title": f"NetResearch AI {self.document_label}",
                "author": "NetResearch AI 参赛作品",
                "subject": "2026 传智杯 AI 大模型创新应用挑战赛省赛技术文档",
                "keywords": "科研助手,RAG,Agent,知识图谱,FastAPI,Vue",
            }
        )
        self.doc.set_toc(
            [
                [max(1, level - 1), title, page_number]
                for level, title, page_number in self.headings
            ]
        )
        self.doc.save(self.output, garbage=4, deflate=True)
        self.doc.close()


class DOCXBuilder:
    def __init__(self, output: Path, document_label: str = "省赛技术文档"):
        self.output = output
        self.document_label = document_label
        self.body: list[str] = []
        self.media: dict[str, bytes] = {}
        self.relationships: list[tuple[str, str, str]] = []
        self.relationship_index = 1
        self.image_index = 1
        self.headings: list[str] = []
        self._add_relationship(
            "http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles",
            "styles.xml",
        )

    def _add_relationship(self, relationship_type: str, target: str) -> str:
        rel_id = f"rId{self.relationship_index}"
        self.relationship_index += 1
        self.relationships.append((rel_id, relationship_type, target))
        return rel_id

    @staticmethod
    def _run(
        text: str,
        *,
        bold: bool = False,
        size: float = 10.5,
        color: str = "1F2937",
        font: str = "Microsoft YaHei",
    ) -> str:
        escaped = html.escape(text)
        half_points = int(size * 2)
        bold_xml = "<w:b/>" if bold else ""
        text_xml = "<w:br/>".join(
            f"<w:t xml:space=\"preserve\">{part}</w:t>"
            for part in escaped.split("\n")
        )
        return (
            f"<w:r><w:rPr>{bold_xml}"
            f"<w:rFonts w:ascii=\"{font}\" w:hAnsi=\"{font}\" w:eastAsia=\"{font}\"/>"
            f"<w:sz w:val=\"{half_points}\"/><w:szCs w:val=\"{half_points}\"/>"
            f"<w:color w:val=\"{color}\"/></w:rPr>"
            f"{text_xml}</w:r>"
        )

    def paragraph(
        self,
        text: str,
        *,
        style: str = "BodyText",
        bold: bool = False,
        size: float = 10.5,
        color: str = "1F2937",
        align: str | None = None,
        indent: int | None = None,
        page_break_before: bool = False,
    ) -> None:
        props = [f"<w:pStyle w:val=\"{style}\"/>" ]
        if align:
            props.append(f"<w:jc w:val=\"{align}\"/>")
        if indent is not None:
            props.append(f"<w:ind w:left=\"{indent}\" w:hanging=\"180\"/>")
        if page_break_before:
            props.append("<w:pageBreakBefore/>")
        self.body.append(
            "<w:p><w:pPr>"
            + "".join(props)
            + "</w:pPr>"
            + self._run(text, bold=bold, size=size, color=color)
            + "</w:p>"
        )

    def heading(self, text: str, level: int) -> None:
        style = f"Heading{min(3, max(1, level - 1))}"
        size = {1: 20, 2: 15.5, 3: 12.5}.get(level, 11)
        self.paragraph(text, style=style, bold=True, size=size, color="0B3A66")
        if level <= 3:
            self.headings.append(text)

    def bullet(self, text: str, marker: str = "•") -> None:
        self.paragraph(f"{marker} {text}", indent=360, size=10.2)

    def code(self, text: str) -> None:
        lines = text.splitlines() or [""]
        for line in lines:
            self.paragraph(
                line,
                style="CodeBlock",
                size=8.5,
                color="263238",
            )

    def pagebreak(self) -> None:
        self.body.append("<w:p><w:r><w:br w:type=\"page\"/></w:r></w:p>")

    def table(self, rows: list[list[str]]) -> None:
        if not rows:
            return
        column_count = max(len(row) for row in rows)
        normalized = [row + [""] * (column_count - len(row)) for row in rows]
        widths = [1800] + [1300] * (column_count - 1)
        table_xml = [
            "<w:tbl><w:tblPr><w:tblStyle w:val=\"TableGrid\"/>"
            "<w:tblW w:w=\"0\" w:type=\"auto\"/>"
            "<w:tblBorders>"
            "<w:top w:val=\"single\" w:sz=\"4\" w:color=\"B7C5D5\"/>"
            "<w:left w:val=\"single\" w:sz=\"4\" w:color=\"B7C5D5\"/>"
            "<w:bottom w:val=\"single\" w:sz=\"4\" w:color=\"B7C5D5\"/>"
            "<w:right w:val=\"single\" w:sz=\"4\" w:color=\"B7C5D5\"/>"
            "<w:insideH w:val=\"single\" w:sz=\"4\" w:color=\"B7C5D5\"/>"
            "<w:insideV w:val=\"single\" w:sz=\"4\" w:color=\"B7C5D5\"/>"
            "</w:tblBorders></w:tblPr><w:tblGrid>"
        ]
        table_xml.extend(f"<w:gridCol w:w=\"{width}\"/>" for width in widths)
        table_xml.append("</w:tblGrid>")
        for row_index, row in enumerate(normalized):
            table_xml.append("<w:tr>")
            for cell, width in zip(row, widths):
                shading = (
                    "<w:shd w:val=\"clear\" w:color=\"auto\" w:fill=\"DCE9F6\"/>"
                    if row_index == 0
                    else ""
                )
                table_xml.append(
                    "<w:tc><w:tcPr>"
                    f"<w:tcW w:w=\"{width}\" w:type=\"dxa\"/>{shading}"
                    "</w:tcPr>"
                    "<w:p><w:pPr><w:spacing w:after=\"0\"/></w:pPr>"
                    + self._run(
                        cell,
                        bold=row_index == 0,
                        size=8.5 if column_count >= 4 else 9.2,
                    )
                    + "</w:p></w:tc>"
                )
            table_xml.append("</w:tr>")
        table_xml.append("</w:tbl>")
        table_xml.append("<w:p/>")
        self.body.append("".join(table_xml))

    def image(self, image_path: Path, caption: str) -> None:
        with fitz.open(image_path) as image_doc:
            rect = image_doc[0].rect
            width_px = rect.width
            height_px = rect.height
        max_width = 5_900_000
        width_emu = max_width
        height_emu = int(max_width * height_px / width_px)
        max_height = 4_300_000
        if height_emu > max_height:
            height_emu = max_height
            width_emu = int(max_height * width_px / height_px)
        media_name = f"image{self.image_index}.png"
        self.image_index += 1
        self.media[media_name] = image_path.read_bytes()
        rel_id = self._add_relationship(
            "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image",
            f"media/{media_name}",
        )
        doc_pr_id = self.image_index
        drawing = (
            "<w:p><w:pPr><w:jc w:val=\"center\"/></w:pPr><w:r><w:drawing>"
            "<wp:inline distT=\"0\" distB=\"0\" distL=\"0\" distR=\"0\">"
            f"<wp:extent cx=\"{width_emu}\" cy=\"{height_emu}\"/>"
            f"<wp:docPr id=\"{doc_pr_id}\" name=\"Picture {doc_pr_id}\"/>"
            "<a:graphic><a:graphicData "
            "uri=\"http://schemas.openxmlformats.org/drawingml/2006/picture\">"
            "<pic:pic><pic:nvPicPr>"
            f"<pic:cNvPr id=\"{doc_pr_id}\" name=\"{html.escape(media_name)}\"/>"
            "<pic:cNvPicPr/></pic:nvPicPr>"
            f"<pic:blipFill><a:blip r:embed=\"{rel_id}\"/>"
            "<a:stretch><a:fillRect/></a:stretch></pic:blipFill>"
            "<pic:spPr><a:xfrm><a:off x=\"0\" y=\"0\"/>"
            f"<a:ext cx=\"{width_emu}\" cy=\"{height_emu}\"/>"
            "</a:xfrm><a:prstGeom prst=\"rect\"><a:avLst/></a:prstGeom>"
            "</pic:spPr></pic:pic></a:graphicData></a:graphic>"
            "</wp:inline></w:drawing></w:r></w:p>"
        )
        self.body.append(drawing)
        self.paragraph(
            caption,
            style="Caption",
            size=8.5,
            color="667085",
            align="center",
        )

    def render(self, blocks: Iterable[Block], source_root: Path) -> None:
        self.paragraph(
            "NETRESEARCH AI",
            style="Subtitle",
            bold=True,
            size=13,
            color="4F80B5",
            align="center",
        )
        self.paragraph(
            "证据优先的自主科研知识图谱工作台",
            style="Title",
            bold=True,
            size=27,
            color="0B3A66",
            align="center",
        )
        self.paragraph(
            self.document_label,
            bold=True,
            size=18,
            color="233A52",
            align="center",
        )
        self.paragraph(
            "2026 第九届传智杯全国大学生数智创新与 AI 应用大赛\n"
            "AI 大模型创新应用挑战赛（个人赛）",
            size=12,
            color="4B5563",
            align="center",
        )
        self.paragraph(
            "正式版本：v0.5.0\n"
            "GitHub：https://github.com/nanang725/NetResearchAI\n"
            "材料生成日期：2026-11-18",
            size=10.5,
            color="667085",
            align="center",
        )
        self.pagebreak()
        self.paragraph("目录", style="Heading1", bold=True, size=18, color="0B3A66")
        for block in blocks:
            if block.kind == "heading" and block.level == 2:
                self.paragraph(block.text, indent=240, size=10.5)
        self.pagebreak()
        for block in blocks:
            if block.kind == "heading":
                self.heading(block.text, block.level)
            elif block.kind == "paragraph":
                self.paragraph(block.text)
            elif block.kind == "bullet":
                self.bullet(block.text)
            elif block.kind == "number":
                self.bullet(block.text, marker="")
            elif block.kind == "code":
                self.code(block.text)
            elif block.kind == "table":
                self.table(block.rows or [])
            elif block.kind == "image":
                self.image((source_root / (block.path or "")).resolve(), block.text)
            elif block.kind == "pagebreak":
                self.pagebreak()
        self._save()

    def _save(self) -> None:
        body_xml = "".join(self.body)
        document_xml = (
            "<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?>"
            "<w:document "
            "xmlns:w=\"http://schemas.openxmlformats.org/wordprocessingml/2006/main\" "
            "xmlns:r=\"http://schemas.openxmlformats.org/officeDocument/2006/relationships\" "
            "xmlns:wp=\"http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing\" "
            "xmlns:a=\"http://schemas.openxmlformats.org/drawingml/2006/main\" "
            "xmlns:pic=\"http://schemas.openxmlformats.org/drawingml/2006/picture\">"
            "<w:body>"
            + body_xml
            + "<w:sectPr><w:pgSz w:w=\"11906\" w:h=\"16838\"/>"
            "<w:pgMar w:top=\"1134\" w:right=\"1134\" w:bottom=\"1134\" "
            "w:left=\"1134\" w:header=\"708\" w:footer=\"708\" w:gutter=\"0\"/>"
            "</w:sectPr></w:body></w:document>"
        )
        styles_xml = (
            "<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?>"
            "<w:styles xmlns:w=\"http://schemas.openxmlformats.org/wordprocessingml/2006/main\">"
            "<w:docDefaults><w:rPrDefault><w:rPr>"
            "<w:rFonts w:ascii=\"Aptos\" w:hAnsi=\"Aptos\" "
            "w:eastAsia=\"Microsoft YaHei\"/>"
            "<w:sz w:val=\"21\"/><w:szCs w:val=\"21\"/></w:rPr>"
            "</w:rPrDefault><w:pPrDefault><w:pPr>"
            "<w:spacing w:after=\"120\" w:line=\"330\" w:lineRule=\"auto\"/>"
            "</w:pPr></w:pPrDefault></w:docDefaults>"
            "<w:style w:type=\"paragraph\" w:default=\"1\" w:styleId=\"Normal\">"
            "<w:name w:val=\"Normal\"/></w:style>"
            "<w:style w:type=\"paragraph\" w:styleId=\"Title\">"
            "<w:name w:val=\"Title\"/><w:basedOn w:val=\"Normal\"/>"
            "<w:pPr><w:spacing w:before=\"3600\" w:after=\"360\"/>"
            "<w:jc w:val=\"center\"/></w:pPr></w:style>"
            "<w:style w:type=\"paragraph\" w:styleId=\"Subtitle\">"
            "<w:name w:val=\"Subtitle\"/><w:basedOn w:val=\"Normal\"/>"
            "<w:pPr><w:spacing w:before=\"3600\" w:after=\"240\"/>"
            "<w:jc w:val=\"center\"/></w:pPr></w:style>"
            "<w:style w:type=\"paragraph\" w:styleId=\"Heading1\">"
            "<w:name w:val=\"heading 1\"/><w:basedOn w:val=\"Normal\"/>"
            "<w:pPr><w:spacing w:before=\"360\" w:after=\"180\"/>"
            "<w:keepNext/><w:outlineLvl w:val=\"0\"/></w:pPr></w:style>"
            "<w:style w:type=\"paragraph\" w:styleId=\"Heading2\">"
            "<w:name w:val=\"heading 2\"/><w:basedOn w:val=\"Normal\"/>"
            "<w:pPr><w:spacing w:before=\"300\" w:after=\"150\"/>"
            "<w:keepNext/><w:outlineLvl w:val=\"1\"/></w:pPr></w:style>"
            "<w:style w:type=\"paragraph\" w:styleId=\"Heading3\">"
            "<w:name w:val=\"heading 3\"/><w:basedOn w:val=\"Normal\"/>"
            "<w:pPr><w:spacing w:before=\"220\" w:after=\"100\"/>"
            "<w:keepNext/><w:outlineLvl w:val=\"2\"/></w:pPr></w:style>"
            "<w:style w:type=\"paragraph\" w:styleId=\"BodyText\">"
            "<w:name w:val=\"Body Text\"/><w:basedOn w:val=\"Normal\"/>"
            "<w:pPr><w:jc w:val=\"both\"/></w:pPr></w:style>"
            "<w:style w:type=\"paragraph\" w:styleId=\"Caption\">"
            "<w:name w:val=\"Caption\"/><w:basedOn w:val=\"Normal\"/>"
            "<w:pPr><w:spacing w:before=\"80\" w:after=\"160\"/>"
            "<w:jc w:val=\"center\"/></w:pPr></w:style>"
            "<w:style w:type=\"paragraph\" w:styleId=\"CodeBlock\">"
            "<w:name w:val=\"Code Block\"/><w:basedOn w:val=\"Normal\"/>"
            "<w:pPr><w:spacing w:after=\"0\" w:line=\"240\" w:lineRule=\"auto\"/>"
            "<w:shd w:val=\"clear\" w:color=\"auto\" w:fill=\"F2F4F7\"/>"
            "</w:pPr></w:style>"
            "</w:styles>"
        )
        content_types = (
            "<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?>"
            "<Types xmlns=\"http://schemas.openxmlformats.org/package/2006/content-types\">"
            "<Default Extension=\"rels\" ContentType=\"application/vnd.openxmlformats-package.relationships+xml\"/>"
            "<Default Extension=\"xml\" ContentType=\"application/xml\"/>"
            "<Default Extension=\"png\" ContentType=\"image/png\"/>"
            "<Override PartName=\"/word/document.xml\" "
            "ContentType=\"application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml\"/>"
            "<Override PartName=\"/word/styles.xml\" "
            "ContentType=\"application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml\"/>"
            "<Override PartName=\"/docProps/core.xml\" "
            "ContentType=\"application/vnd.openxmlformats-package.core-properties+xml\"/>"
            "<Override PartName=\"/docProps/app.xml\" "
            "ContentType=\"application/vnd.openxmlformats-officedocument.extended-properties+xml\"/>"
            "</Types>"
        )
        root_rels = (
            "<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?>"
            "<Relationships xmlns=\"http://schemas.openxmlformats.org/package/2006/relationships\">"
            "<Relationship Id=\"rId1\" "
            "Type=\"http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument\" "
            "Target=\"word/document.xml\"/>"
            "<Relationship Id=\"rId2\" "
            "Type=\"http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties\" "
            "Target=\"docProps/core.xml\"/>"
            "<Relationship Id=\"rId3\" "
            "Type=\"http://schemas.openxmlformats.org/officeDocument/2006/relationships/extended-properties\" "
            "Target=\"docProps/app.xml\"/>"
            "</Relationships>"
        )
        document_rels = (
            "<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?>"
            "<Relationships xmlns=\"http://schemas.openxmlformats.org/package/2006/relationships\">"
            + "".join(
                f"<Relationship Id=\"{rel_id}\" Type=\"{rel_type}\" Target=\"{target}\"/>"
                for rel_id, rel_type, target in self.relationships
            )
            + "</Relationships>"
        )
        core_xml = (
            "<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?>"
            "<cp:coreProperties "
            "xmlns:cp=\"http://schemas.openxmlformats.org/package/2006/metadata/core-properties\" "
            "xmlns:dc=\"http://purl.org/dc/elements/1.1/\" "
            "xmlns:dcterms=\"http://purl.org/dc/terms/\" "
            "xmlns:xsi=\"http://www.w3.org/2001/XMLSchema-instance\">"
            f"<dc:title>NetResearch AI {html.escape(self.document_label)}</dc:title>"
            "<dc:creator>NetResearch AI 参赛作品</dc:creator>"
            "<dc:subject>2026 传智杯 AI 大模型创新应用挑战赛</dc:subject>"
            "<dc:description>证据优先的自主科研知识图谱工作台</dc:description>"
            f"<dcterms:created xsi:type=\"dcterms:W3CDTF\">"
            f"{datetime.now(timezone.utc).isoformat()}</dcterms:created>"
            "</cp:coreProperties>"
        )
        app_xml = (
            "<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?>"
            "<Properties xmlns=\"http://schemas.openxmlformats.org/officeDocument/2006/extended-properties\" "
            "xmlns:vt=\"http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes\">"
            "<Application>NetResearch AI competition document builder</Application>"
            "<AppVersion>0.5.0</AppVersion>"
            "</Properties>"
        )
        with zipfile.ZipFile(self.output, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("[Content_Types].xml", content_types)
            archive.writestr("_rels/.rels", root_rels)
            archive.writestr("word/document.xml", document_xml)
            archive.writestr("word/styles.xml", styles_xml)
            archive.writestr("word/_rels/document.xml.rels", document_rels)
            archive.writestr("docProps/core.xml", core_xml)
            archive.writestr("docProps/app.xml", app_xml)
            for name, payload in self.media.items():
                archive.writestr(f"word/media/{name}", payload)


def validate_outputs(
    docx_path: Path,
    pdf_path: Path,
    document_label: str,
    minimum_pages: int,
    maximum_pages: int,
) -> dict:
    if not docx_path.exists() or docx_path.stat().st_size < 20_000:
        raise RuntimeError("DOCX was not generated correctly.")
    with zipfile.ZipFile(docx_path) as archive:
        bad = archive.testzip()
        if bad:
            raise RuntimeError(f"DOCX ZIP member is corrupt: {bad}")
        document_xml = archive.read("word/document.xml").decode("utf-8")
        if document_label not in document_xml or "NETRESEARCH AI" not in document_xml:
            raise RuntimeError("Chinese content missing from DOCX.")
    with fitz.open(pdf_path) as pdf:
        page_count = pdf.page_count
        if page_count < minimum_pages or page_count > maximum_pages:
            raise RuntimeError(
                f"PDF has {page_count} pages, expected "
                f"{minimum_pages}-{maximum_pages}."
            )
        sample_text = "\n".join(page.get_text() for page in pdf[: min(5, page_count)])
        if "NetResearch AI" not in sample_text or "技术文档" not in sample_text:
            raise RuntimeError("Expected Chinese PDF text was not extracted.")
        if not any(page.get_images(full=True) for page in pdf):
            raise RuntimeError("PDF contains no embedded diagrams or screenshots.")
    return {
        "docx_bytes": docx_path.stat().st_size,
        "docx_sha256": hashlib.sha256(docx_path.read_bytes()).hexdigest(),
        "pdf_bytes": pdf_path.stat().st_size,
        "pdf_sha256": hashlib.sha256(pdf_path.read_bytes()).hexdigest(),
        "pdf_pages": page_count,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, default=SOURCE_DOC)
    parser.add_argument("--docx", type=Path, default=DOCX_PATH)
    parser.add_argument("--pdf", type=Path, default=PDF_PATH)
    parser.add_argument("--label", default="省赛技术文档")
    parser.add_argument("--min-pages", type=int, default=1)
    parser.add_argument("--max-pages", type=int, default=30)
    args = parser.parse_args()
    source_doc = args.source.resolve()
    docx_path = args.docx.resolve()
    pdf_path = args.pdf.resolve()
    if not source_doc.exists():
        raise SystemExit("Technical document source is missing.")
    if not FONT_PATH.exists():
        raise SystemExit("Chinese font is missing.")
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    build_diagrams()
    copy_screenshots()
    markdown = source_doc.read_text(encoding="utf-8")
    if "<!-- pagebreak -->" not in markdown:
        raise SystemExit("Technical document source has no initial page break.")
    body_markdown = markdown.split("<!-- pagebreak -->", 1)[1]
    temporary_source = source_doc.with_name("_technical_body_generated.md")
    temporary_source.write_text(body_markdown, encoding="utf-8")
    try:
        blocks = parse_markdown(temporary_source)
        pdf = PDFRenderer(pdf_path, document_label=args.label)
        pdf.render(blocks, SUBMISSION_DIR)
        docx = DOCXBuilder(docx_path, document_label=args.label)
        docx.render(blocks, SUBMISSION_DIR)
    finally:
        if temporary_source.exists():
            temporary_source.unlink()
    result = validate_outputs(
        docx_path,
        pdf_path,
        args.label,
        args.min_pages,
        args.max_pages,
    )
    print(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
