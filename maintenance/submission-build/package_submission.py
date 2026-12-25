from __future__ import annotations

import hashlib
import json
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import fitz


PROJECT_ROOT = Path(__file__).resolve().parents[2]
MATERIAL_DIR = PROJECT_ROOT / "submission" / "2026_传智杯省赛"
ZIP_PATH = PROJECT_ROOT / "submission" / "NetResearchAI_省赛完整提交材料.zip"
REPORT_PATH = PROJECT_ROOT / "maintenance" / "submission-build" / "package-report.json"
CHECK_PATH = MATERIAL_DIR / "材料完整性校验.md"


REQUIRED_FILES = [
    "README.md",
    "NetResearchAI_省赛技术文档.docx",
    "NetResearchAI_省赛技术文档.pdf",
    "环境配置与部署说明.md",
    "评审使用说明.md",
    "项目总体架构图.mmd",
    "项目功能清单.md",
    "省赛演示视频脚本.md",
    "省赛演示视频分镜.md",
    "参赛作品介绍.md",
    "省赛提交检查清单.md",
]


ASSET_FILES = [
    "assets/project-architecture.png",
    "assets/rag-flow.png",
    "assets/agent-flow.png",
    "assets/kg-flow.png",
    "assets/knowledge-graph-initial.png",
    "assets/knowledge-graph-node-detail.png",
    "assets/knowledge-graph-analysis.png",
]


OPTIONAL_FILES = [
    "技术文档源稿.md",
]


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> int:
    missing = [
        relative
        for relative in [*REQUIRED_FILES, *ASSET_FILES, *OPTIONAL_FILES]
        if not (MATERIAL_DIR / relative).is_file()
    ]
    if missing:
        raise SystemExit(f"Missing submission files: {missing}")

    root_readme = PROJECT_ROOT / "README.md"
    submission_readme = MATERIAL_DIR / "README.md"
    readmes_synced = sha256(root_readme) == sha256(submission_readme)
    if not readmes_synced:
        raise SystemExit("Root README and submission README differ.")

    pdf_path = MATERIAL_DIR / "NetResearchAI_省赛技术文档.pdf"
    with fitz.open(pdf_path) as pdf:
        pdf_pages = pdf.page_count
        pdf_text = "\n".join(page.get_text() for page in pdf)
        pdf_image_count = sum(
            len(page.get_images(full=True))
            for page in pdf
        )
    if pdf_pages > 30:
        raise SystemExit(f"PDF has {pdf_pages} pages, exceeding 30.")
    if "NetResearch AI" not in pdf_text or "科研知识图谱" not in pdf_text:
        raise SystemExit("PDF Chinese text validation failed.")
    if pdf_image_count < 5:
        raise SystemExit("PDF diagram/screenshot count is unexpectedly low.")

    docx_path = MATERIAL_DIR / "NetResearchAI_省赛技术文档.docx"
    with zipfile.ZipFile(docx_path) as docx:
        bad_member = docx.testzip()
        if bad_member:
            raise SystemExit(f"DOCX corrupt member: {bad_member}")
        document_xml = docx.read("word/document.xml").decode("utf-8")
        if "省赛技术文档" not in document_xml:
            raise SystemExit("DOCX Chinese validation failed.")
        docx_image_count = sum(
            1 for name in docx.namelist() if name.startswith("word/media/")
        )
    if docx_image_count < 5:
        raise SystemExit("DOCX diagram/screenshot count is unexpectedly low.")

    for asset in ASSET_FILES:
        with fitz.open(MATERIAL_DIR / asset) as image:
            if image.page_count < 1:
                raise SystemExit(f"Invalid image asset: {asset}")

    files = [*REQUIRED_FILES, *OPTIONAL_FILES, *ASSET_FILES]
    file_rows = []
    for relative in files:
        path = MATERIAL_DIR / relative
        file_rows.append(
            {
                "path": relative,
                "bytes": path.stat().st_size,
                "sha256": sha256(path),
            }
        )

    generated_at = datetime.now(timezone.utc).isoformat()
    check_markdown = [
        "# 省赛材料完整性校验",
        "",
        f"- 生成时间：{generated_at}",
        f"- PDF 页数：{pdf_pages}（要求 ≤ 30）",
        f"- PDF 中文与图片检查：通过，图片/截图引用 {pdf_image_count} 个",
        f"- DOCX ZIP 完整性：通过，媒体文件 {docx_image_count} 个",
        f"- 根目录 README 与提交 README：SHA-256 一致",
        "- ZIP 排除项：真实 `.env`、SQLite、Chroma、个人 PDF 文献、备份、缓存和构建产物",
        "",
        "## 文件清单",
        "",
        "| 文件 | 字节 | SHA-256 |",
        "|---|---:|---|",
    ]
    for row in file_rows:
        check_markdown.append(
            f"| `{row['path']}` | {row['bytes']} | `{row['sha256']}` |"
        )
    check_markdown.extend(
        [
            "",
            "## 待参赛者补充",
            "",
            "- 实际录制的 MP4 演示视频。",
            "- 公网演示地址与必要的评审账号。",
            "- 参赛者姓名、学校、学院、专业、年级和联系方式。",
            "- 赛氪平台上的最终作品名称和字数限制校对。",
        ]
    )
    CHECK_PATH.write_text("\n".join(check_markdown) + "\n", encoding="utf-8")

    archive_files = [*files, CHECK_PATH.name]
    prohibited_parts = {
        ".env",
        "backend/data",
        "chroma_db",
        "node_modules",
        "frontend/dist",
        "maintenance",
        ".pytest_cache",
        "__pycache__",
    }
    prohibited_suffixes = {".db", ".sqlite3", ".bin", ".pickle"}
    for relative in archive_files:
        normalized = relative.replace("\\", "/")
        if any(part in normalized for part in prohibited_parts):
            raise SystemExit(f"Prohibited path selected for ZIP: {relative}")
        if Path(relative).suffix.casefold() in prohibited_suffixes:
            raise SystemExit(f"Prohibited file type selected for ZIP: {relative}")

    if ZIP_PATH.exists():
        ZIP_PATH.unlink()
    with zipfile.ZipFile(ZIP_PATH, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for relative in archive_files:
            source = MATERIAL_DIR / relative
            archive.write(source, f"2026_传智杯省赛/{relative}")
    with zipfile.ZipFile(ZIP_PATH) as archive:
        bad_member = archive.testzip()
        if bad_member:
            raise SystemExit(f"Final ZIP corrupt member: {bad_member}")
        names = archive.namelist()
        if len(names) != len(archive_files):
            raise SystemExit("Final ZIP entry count mismatch.")

    report = {
        "generated_at": generated_at,
        "zip_path": str(ZIP_PATH),
        "zip_bytes": ZIP_PATH.stat().st_size,
        "zip_sha256": sha256(ZIP_PATH),
        "zip_entries": names,
        "pdf_pages": pdf_pages,
        "pdf_image_count": pdf_image_count,
        "docx_image_count": docx_image_count,
        "readmes_synced": readmes_synced,
        "files": file_rows,
        "valid": True,
    }
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
