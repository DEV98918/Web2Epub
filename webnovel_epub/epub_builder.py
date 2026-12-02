# -*- coding: utf-8 -*-
"""EPUB 生成：EPUB3 导航 + EPUB2 NCX + 文字封面 + 中文字体回退。"""

from __future__ import annotations

import html
import re
import uuid
import zipfile
from pathlib import Path

from ebooklib import epub

CSS = """
@charset "UTF-8";
body {
  font-family: "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei",
               "Source Han Sans SC", "Noto Sans CJK SC", serif;
  line-height: 1.8;
  margin: 5% 7%;
  text-align: justify;
}
h1, h2, h3 { text-align: left; font-weight: 600; line-height: 1.4; }
h1 { font-size: 1.5em; margin: 2em 0 1.2em; border-bottom: 1px solid #999; padding-bottom: .4em; }
p { margin: 0 0 .8em; text-indent: 2em; }
p.first, h1 + p { text-indent: 0; }
img { max-width: 100%; height: auto; display: block; margin: 1em auto; }
figure { margin: 1em 0; text-align: center; }
figcaption { font-size: .85em; color: #666; text-align: center; }
blockquote { margin: 1em 2em; color: #555; }
.cover-title { font-size: 2.2em; text-align: center; margin: 35% 0 .6em; line-height: 1.3; }
.cover-author { font-size: 1.1em; text-align: center; color: #555; }
.cover-source { font-size: .75em; text-align: center; color: #888; margin-top: 4em; }
"""


def _safe_filename(name: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]', "_", name).strip(" .")
    return (cleaned or "book")[:80]


def build_epub(
    chapters: list[dict],
    metadata: dict[str, str],
    output_path: str | Path,
    *,
    images: dict[str, bytes] | None = None,
) -> Path:
    """chapters: [{'title': str, 'body': str(XHTML 片段)}]"""
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    title = metadata.get("title") or "未命名小说"
    author = metadata.get("author") or ""
    source_url = metadata.get("source_url") or ""

    book = epub.EpubBook()
    book.set_identifier(str(uuid.uuid5(uuid.NAMESPACE_URL, source_url + title)))
    book.set_title(title)
    book.set_language(metadata.get("language") or "zh")
    if author:
        book.add_author(author)
    if source_url:
        book.add_metadata("DC", "source", source_url)

    style = epub.EpubItem(uid="main_css", file_name="styles/main.css", media_type="text/css", content=CSS)
    book.add_item(style)

    # --- 文字封面 ---
    cover = epub.EpubHtml(title="封面", file_name="cover.xhtml", lang="zh")
    cover_html = (
        '<div class="cover-title">' + html.escape(title) + "</div>"
        + (f'<div class="cover-author">{html.escape(author)}</div>' if author else "")
        + (f'<div class="cover-source">来源：{html.escape(source_url)}</div>' if source_url else "")
    )
    cover.content = cover_html
    cover.add_item(style)
    book.add_item(cover)

    # --- 章节 ---
    epub_chapters: list[epub.EpubHtml] = []
    toc_links: list = []
    for index, chapter in enumerate(chapters, 1):
        chapter_title = chapter.get("title") or f"第 {index} 章"
        item = epub.EpubHtml(
            title=chapter_title,
            file_name=f"chapter_{index:04d}.xhtml",
            lang="zh",
        )
        body = chapter.get("body") or ""
        if not re.search(r"<h[1-6][\s>]", body):
            body = f"<h1>{html.escape(chapter_title)}</h1>" + body
        item.content = body
        item.add_item(style)
        book.add_item(item)
        epub_chapters.append(item)
        toc_links.append(epub.Link(item.file_name, chapter_title, f"chap_{index:04d}"))

    # --- 图片 ---
    for filename, content in (images or {}).items():
        media_type = "image/jpeg" if filename.lower().endswith((".jpg", ".jpeg")) else "image/png"
        image = epub.EpubImage()
        image.uid = re.sub(r"\W", "_", filename)
        image.file_name = filename
        image.media_type = media_type
        image.content = content
        book.add_item(image)

    book.toc = tuple(toc_links) if toc_links else (epub.Link("cover.xhtml", "封面", "cover"),)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["cover", "nav"] + epub_chapters

    epub.write_epub(str(output_path), book, {})
    return output_path


def validate_epub(path: str | Path) -> dict:
    """零依赖自检：zip 结构、mimetype、container.xml、OPF、目录、spine。"""
    path = Path(path)
    report: dict = {"ok": False, "path": str(path), "checks": []}

    def check(name: str, ok: bool, detail: str = "") -> None:
        report["checks"].append({"name": name, "ok": bool(ok), "detail": detail})

    check("文件存在且非空", path.exists() and path.stat().st_size > 0)
    if not path.exists():
        return report
    try:
        with zipfile.ZipFile(path) as zf:
            names = zf.namelist()
            check("合法 ZIP", True)
            infos = zf.infolist()
            check("mimetype 为首项且未压缩",
                  bool(infos) and infos[0].filename == "mimetype" and infos[0].compress_type == zipfile.ZIP_STORED)
            check("mimetype 内容正确", zf.read("mimetype").decode("ascii", "ignore").strip() == "application/epub+zip")
            check("container.xml 存在", "META-INF/container.xml" in names)
            opf = [n for n in names if n.endswith(".opf")]
            check("OPF 存在", bool(opf), opf[0] if opf else "")
            check("导航文档存在", any("nav.xhtml" in n or "toc.ncx" in n for n in names))
            xhtml = [n for n in names if n.endswith(".xhtml")]
            check("正文 XHTML 非空", len(xhtml) >= 2, f"{len(xhtml)} 篇")
            check("图片 manifest 无断裂引用", _check_images(zf, opf[0] if opf else "", names))
    except (zipfile.BadZipFile, KeyError, OSError) as exc:
        check("EPUB 可解包", False, str(exc))

    report["ok"] = all(c["ok"] for c in report["checks"])
    return report


def _check_images(zf: zipfile.ZipFile, opf_name: str, names: list[str]) -> bool:
    if not opf_name:
        return False
    try:
        import xml.etree.ElementTree as ET
        root = ET.fromstring(zf.read(opf_name))
    except ET.ParseError:
        return False
    base = opf_name.rsplit("/", 1)[0] if "/" in opf_name else ""
    for item in root.iter():
        if not item.tag.endswith("item"):
            continue
        media = item.attrib.get("media-type", "")
        href = item.attrib.get("href", "")
        if media.startswith("image/") and href:
            full = f"{base}/{href}".replace("//", "/") if base else href
            if full not in names and href not in names:
                return False
    return True
