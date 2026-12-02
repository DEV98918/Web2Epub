#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""命令行入口：不启动网页也能用。"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from webnovel_epub.engine import Engine
from webnovel_epub.fetcher import FetchError, Fetcher


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="小说目录页转 EPUB")
    parser.add_argument("--url", required=True, help="小说目录页 URL")
    parser.add_argument("-o", "--output", default="book.epub", help="输出 EPUB 路径")
    parser.add_argument("--title", default=None, help="书名（默认取网页标题）")
    parser.add_argument("--author", default="", help="作者")
    parser.add_argument("--start", type=int, default=1, help="起始章节序号（默认 1）")
    parser.add_argument("--end", type=int, default=None, help="结束章节序号（默认到最后）")
    parser.add_argument("--all-pages", action="store_true", help="抓取目录全部分页")
    parser.add_argument("--mode", choices=("plain", "rich"), default="plain", help="正文模式")
    parser.add_argument("--workers", type=int, default=4, help="并发线程数 1-16")
    parser.add_argument("--delay", type=float, default=0.5, help="同域请求间隔秒数")
    parser.add_argument("--cache-dir", default=None, help="页面缓存目录")
    parser.add_argument("--ignore-robots", action="store_true", help="忽略 robots.txt（请谨慎）")
    parser.add_argument("--cookie", default="", help="浏览器 Cookie 字符串（人机验证后自己的会话）")
    parser.add_argument("--user-agent", default=None, help="自定义 User-Agent（需与 Cookie 来源浏览器一致）")
    parser.add_argument("--dry-run", action="store_true", help="只列出章节，不生成 EPUB")
    args = parser.parse_args(argv)

    fetcher = Fetcher(
        delay=args.delay,
        cache_dir=args.cache_dir,
        obey_robots=not args.ignore_robots,
        cookies=Fetcher.parse_cookie_header(args.cookie),
        user_agent=args.user_agent,
    )
    try:
        engine = Engine(fetcher)
        result = engine.parse(args.url, all_pages=args.all_pages)
        chapters = [
            {"title": c.title, "url": c.urls[0], "urls": c.urls, "selected": True}
            for c in result.chapters
            if args.start <= c.order <= (args.end or len(result.chapters))
        ]
        print(f"目录：{result.title or args.url} — 共 {len(result.chapters)} 章，选中 {len(chapters)} 章")
        if args.dry_run:
            for chapter in chapters:
                print(f"  {chapter['title']}\t{chapter['url']}")
            return 0
        if not chapters:
            print("没有选中任何章节", file=sys.stderr)
            return 2

        title = args.title or result.title or "未命名小说"
        build = engine.build(
            args.url,
            chapters,
            {"title": title, "author": args.author, "source_url": args.url, "language": "zh"},
            output_path=Path(args.output),
            mode=args.mode,
            workers=args.workers,
            progress=lambda done, total, message: print(f"[{done}/{total}] {message}", file=sys.stderr),
        )
        print(f"完成：{build.epub_path.resolve()}")
        print(f"  {build.chapters_done} 章 / {build.total_chars} 字 / {build.images} 张图")
        if build.chapters_failed:
            print(f"  失败 {len(build.chapters_failed)} 章：" + "、".join(f["title"] for f in build.chapters_failed[:10]))
        if not build.validation["ok"]:
            print("  警告：EPUB 自检未完全通过", file=sys.stderr)
        return 0
    except FetchError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    finally:
        fetcher.close()


if __name__ == "__main__":
    sys.exit(main())
