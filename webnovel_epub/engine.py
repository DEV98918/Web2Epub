# -*- coding: utf-8 -*-
"""编排层：目录解析 -> 章节抓取 -> EPUB 生成，带进度回调。"""

from __future__ import annotations

import html
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

from . import adapter
from .epub_builder import build_epub, validate_epub
from .fetcher import FetchError, Fetcher

_CN_DIGITS = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
              "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_CN_UNITS = {"十": 10, "百": 100, "千": 1000}
_ROMAN = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100, "D": 500, "M": 1000}
PAGE_SUFFIX_RE = re.compile(r"[\s]*(?:[（(]\s*\d+\s*[)）]|[-_/]\s*\d+\s*页?|[（(]\s*[上下中]\s*[)）])$")


def chinese_to_int(text: str) -> int | None:
    if not text:
        return None
    if text.isdigit():
        return int(text)
    section, digit = 0, None
    for char in text:
        if char in _CN_DIGITS:
            digit = _CN_DIGITS[char]
        elif char in _CN_UNITS:
            section += (1 if digit is None else digit) * _CN_UNITS[char]
            digit = None
        else:
            return None
    return section + (digit or 0)


def roman_to_int(text: str) -> int | None:
    text = text.upper()
    if not text or any(c not in _ROMAN for c in text):
        return None
    total, previous = 0, 0
    for char in reversed(text):
        value = _ROMAN[char]
        total -= value if value < previous else 0
        total += value if value >= previous else 0
        previous = value
    return total


def chapter_number(title: str) -> int | None:
    # 卷/部/篇是分卷标记，不是章号（如「第二卷总结感言」不能排成第 2 章）
    m = re.search(r"第\s*([0-9零〇一二两三四五六七八九十百千万]+)\s*[章节回]", title)
    if m:
        return chinese_to_int(m.group(1))
    m = re.search(r"\b(?:Chapter|Ch\.?|Part|Episode|Section|Act)\s*#?\s*([0-9]+|[IVXLCDM]+)\b", title, re.I)
    if m:
        token = m.group(1)
        return int(token) if token.isdigit() else roman_to_int(token)
    m = re.match(r"^\s*(\d+)\s*[.、:：]", title)
    if m:
        return int(m.group(1))
    return None


def normalized_title(title: str) -> str:
    previous = None
    while previous != title:
        previous = title
        title = PAGE_SUFFIX_RE.sub("", title).strip()
    return re.sub(r"\s+", "", title)


@dataclass
class Chapter:
    title: str
    urls: list[str]
    number: int | None = None
    selected: bool = True
    order: int = 0


@dataclass
class ParseResult:
    source_url: str
    title: str
    author: str
    chapters: list[Chapter] = field(default_factory=list)
    toc_pages: int = 1
    warning: str = ""


@dataclass
class BuildResult:
    epub_path: Path
    title: str
    chapters_done: int
    chapters_failed: list[dict]
    images: int
    total_chars: int
    validation: dict


class Engine:
    def __init__(self, fetcher: Fetcher) -> None:
        self.fetcher = fetcher

    # ------------------------------------------------------------------
    # 目录解析
    # ------------------------------------------------------------------

    def parse(self, source_url: str, *, all_pages: bool = False, max_toc_pages: int = 50) -> ParseResult:
        source_url = source_url.strip()
        if not source_url.lower().startswith(("http://", "https://")):
            raise FetchError("请输入以 http:// 或 https:// 开头的目录页地址")

        response = self.fetcher.get(source_url)
        if response.status_code in (404, 410):
            raise FetchError(f"目录页不存在（HTTP {response.status_code}）：{source_url}")
        soup = BeautifulSoup(response.text, "html.parser")
        metadata = adapter.extract_metadata(soup, source_url)
        title = metadata["title"]

        entries: list[adapter.TocEntry] = []
        visited: set[str] = set()
        page_url: str | None = response.url or source_url
        pages = 0
        while page_url and pages < max_toc_pages:
            if page_url in visited:
                break
            visited.add(page_url)
            if pages > 0:
                response = self.fetcher.get(page_url, referer=source_url)
                soup_page = BeautifulSoup(response.text, "html.parser")
            else:
                soup_page = soup
            parsed = adapter.parse_toc_page(soup_page, page_url)
            entries.extend(parsed.entries)
            pages += 1
            page_url = parsed.next_page if all_pages else None

        # 按 URL 去重，保留目录顺序
        unique: dict[str, adapter.TocEntry] = {}
        for entry in entries:
            unique.setdefault(entry.url, entry)

        # 合并同一章的分页链接
        grouped: dict[str, dict] = {}
        for entry in unique.values():
            key = normalized_title(entry.title)
            group = grouped.setdefault(key, {
                "title": entry.title,
                "urls": [],
                "number": chapter_number(entry.title),
            })
            if entry.url not in group["urls"]:
                group["urls"].append(entry.url)

        ordered = list(grouped.values())
        for group in ordered:
            group["urls"].sort(key=lambda u: self._page_number(u, group["urls"]))

        warnings = ""
        if not ordered:
            warnings = (
                "没有从该页面识别出章节链接。请确认这是目录页（含「第X章 / Chapter N」等链接），"
                "或该站需要登录 / 启用了反爬。"
            )

        # 无章号的条目（分卷总结、番外等）按源码顺序夹在相邻章之间，
        # 不能像旧逻辑那样统一排到最前面，也不能硬当成章号。
        numbers = [group["number"] for group in ordered]
        sort_keys: list[tuple[float, int]] = []
        last_number: float | None = None
        for position, group in enumerate(ordered):
            number = group["number"]
            if number is not None:
                key = float(number)
                last_number = key
            else:
                following = next((n for n in numbers[position + 1:] if n is not None), None)
                if last_number is not None and following is not None:
                    key = last_number + (following - last_number) / 2
                elif last_number is not None:
                    key = last_number + 0.5
                elif following is not None:
                    key = following - 0.5
                else:
                    key = float(position)
            sort_keys.append((key, position))

        chapters = [
            Chapter(
                title=group["title"],
                urls=group["urls"],
                number=group["number"],
                order=index,
            )
            for index, (position, group) in enumerate(
                sorted(enumerate(ordered), key=lambda item: sort_keys[item[0]]), 1
            )
        ]

        return ParseResult(
            source_url=source_url,
            title=title,
            author=metadata["author"],
            chapters=chapters,
            toc_pages=pages,
            warning=warnings,
        )

    @staticmethod
    def _page_number(url: str, urls: list[str]) -> int:
        stem = re.sub(r"\.s?html?$", "", url, flags=re.I)
        m = re.match(r"^(?P<base>.+)-(?P<page>\d+)$", stem)
        if m:
            base = m.group("base")
            if any(other != url and re.sub(r"\.s?html?$", "", other, flags=re.I) == base for other in urls):
                return int(m.group("page"))
        return 1

    # ------------------------------------------------------------------
    # 单章抓取
    # ------------------------------------------------------------------

    def _fetch_chapter(
        self,
        chapter: dict,
        *,
        mode: str,
        max_pages: int = 30,
    ) -> tuple[str, list[str], int]:
        """返回 (XHTML 正文, 图片 URL 列表, 正文字数)。"""
        urls = chapter.get("urls") or [chapter["url"]]
        first_url = urls[0]
        pages: list[str] = []
        fragments: dict[str, BeautifulSoup] = {}
        current: str | None = first_url
        seen: set[str] = set()

        # 分页发现只跟随页面真实的「下一页」链接或目录显式列出的同章分页
        while current and len(pages) < max_pages:
            if current in seen:
                break
            seen.add(current)
            response = self.fetcher.get(current, referer=first_url)
            if response.status_code in (404, 410):
                break
            soup = BeautifulSoup(response.text, "html.parser")
            if mode == "rich":
                _, images = adapter.extract_rich(soup, response.url or current)
                has_text = bool(adapter.extract_text(soup))
            else:
                images = []
                has_text = bool(adapter.extract_text(soup))
            if not has_text and not images:
                break
            pages.append(current)
            if mode == "rich":
                fragments[current] = soup
            following = adapter.extract_next_page(soup, response.url or current)
            if following is None:
                position = urls.index(current) if current in urls else -1
                if 0 <= position < len(urls) - 1:
                    following = urls[position + 1]
            if following is None or following in seen:
                break
            current = following

        if not pages:
            raise FetchError(f"未找到正文：{first_url}")

        bodies: list[str] = []
        image_urls: list[str] = []
        total_chars = 0
        for page_url in pages:
            soup = fragments[page_url] if mode == "rich" else BeautifulSoup(
                self.fetcher.get(page_url, referer=first_url).text, "html.parser"
            )
            if mode == "plain":
                text = adapter.extract_text(soup)
                total_chars += len(text)
                paragraphs = "".join(f"<p>{html.escape(line)}</p>" for line in text.split("\n") if line.strip())
                bodies.append(paragraphs)
            else:
                fragment, images = adapter.extract_rich(soup, page_url)
                image_urls.extend(images)
                total_chars += len(BeautifulSoup(fragment, "html.parser").get_text(strip=True))
                bodies.append(fragment)

        return "\n".join(bodies), image_urls, total_chars

    # ------------------------------------------------------------------
    # 建书
    # ------------------------------------------------------------------

    def build(
        self,
        source_url: str,
        chapters: list[dict],
        metadata: dict[str, str],
        *,
        output_path: str | Path,
        mode: str = "plain",
        workers: int = 4,
        max_images: int = 200,
        progress=None,
    ) -> BuildResult:
        selected = [c for c in chapters if c.get("selected", True)]
        if not selected:
            raise FetchError("没有勾选任何章节")

        total = len(selected)
        done = 0
        results: dict[int, tuple[str, list[str], int]] = {}
        failures: list[dict] = []

        def emit(message: str) -> None:
            if progress:
                progress(done, total, message)

        emit("开始抓取章节")

        workers = max(1, min(workers, 16))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {
                pool.submit(self._fetch_chapter, chapter, mode=mode): (index, chapter)
                for index, chapter in enumerate(selected)
            }
            for future in as_completed(futures):
                index, chapter = futures[future]
                try:
                    results[index] = future.result()
                except Exception as exc:  # 单章失败不影响整本书
                    failures.append({
                        "title": chapter.get("title", ""),
                        "url": chapter.get("url", ""),
                        "error": f"{type(exc).__name__}: {str(exc)[:200]}",
                    })
                done += 1
                emit(f"已处理 {done}/{total}：{chapter.get('title', '')}")

        if not results:
            raise FetchError("所有章节都抓取失败，未生成 EPUB。可在日志中查看失败原因。")

        ordered = [selected[index] for index in sorted(results)]
        image_blobs: dict[str, bytes] = {}
        image_map: dict[str, str] = {}

        if mode == "rich":
            all_images: list[str] = []
            for index in sorted(results):
                all_images.extend(results[index][1])
            unique_images: list[str] = []
            seen: set[str] = set()
            for url in all_images:
                if url not in seen:
                    seen.add(url)
                    unique_images.append(url)
            truncated = len(unique_images) > max_images
            unique_images = unique_images[:max_images]
            emit(f"下载插图 {len(unique_images)} 张" + ("（已达上限，后续图片省略）" if truncated else ""))
            for number, image_url in enumerate(unique_images, 1):
                try:
                    content, content_type = self.fetcher.get_bytes(image_url, referer=source_url)
                except Exception:
                    continue
                ext = {
                    "image/jpeg": ".jpg", "image/png": ".png", "image/gif": ".gif",
                    "image/webp": ".webp",
                }.get(content_type, ".jpg")
                filename = f"images/img_{number:04d}{ext}"
                image_map[image_url] = filename
                image_blobs[filename] = content

        book_chapters: list[dict] = []
        total_chars = 0
        for index in sorted(results):
            body, _, chars = results[index]
            total_chars += chars
            if mode == "rich" and image_map:
                body = self._relink_images(body, image_map)
            book_chapters.append({"title": selected[index].get("title", ""), "body": body})

        emit("正在写入 EPUB")
        epub_path = build_epub(book_chapters, metadata, output_path, images=image_blobs)
        validation = validate_epub(epub_path)
        emit("完成")
        return BuildResult(
            epub_path=epub_path,
            title=metadata.get("title") or "未命名小说",
            chapters_done=len(book_chapters),
            chapters_failed=failures,
            images=len(image_blobs),
            total_chars=total_chars,
            validation=validation,
        )

    @staticmethod
    def _relink_images(fragment: str, image_map: dict[str, str]) -> str:
        soup = BeautifulSoup(fragment, "html.parser")
        for img in soup.find_all("img"):
            src = img.get("src", "")
            if src in image_map:
                img["src"] = image_map[src]
            else:
                img.decompose()
        return soup.decode_contents(formatter=adapter.XHTML_FORMATTER)
