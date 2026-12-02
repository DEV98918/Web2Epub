#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本地网页服务：小说目录页 -> EPUB。启动后访问 http://127.0.0.1:8765"""

from __future__ import annotations

import re
import threading
import uuid
from pathlib import Path

from flask import Flask, abort, jsonify, render_template, request, send_file

from webnovel_epub import __version__
from webnovel_epub.engine import Engine
from webnovel_epub.fetcher import FetchError, Fetcher

BASE_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = BASE_DIR / "output"
OUTPUT_DIR.mkdir(exist_ok=True)

app = Flask(__name__)
app.config["JSON_AS_ASCII"] = False

JOBS: dict[str, dict] = {}
JOBS_LOCK = threading.Lock()


def _safe_filename(name: str) -> str:
    return re.sub(r'[\\/:*?"<>|\r\n\t]', "_", name).strip(" .")[:80] or "book"


def _new_job() -> tuple[str, dict]:
    job_id = uuid.uuid4().hex
    job = {
        "id": job_id,
        "status": "running",
        "done": 0,
        "total": 0,
        "message": "准备中",
        "log": [],
        "result": None,
        "error": None,
    }
    with JOBS_LOCK:
        JOBS[job_id] = job
    return job_id, job


def _update_job(job: dict, **fields) -> None:
    with JOBS_LOCK:
        job.update(fields)
        if "message" in fields:
            job["log"].append(fields["message"])
            job["log"] = job["log"][-60:]


def _fetcher_from(payload: dict) -> Fetcher:
    return Fetcher(
        delay=float(payload.get("delay", 0.5) or 0.5),
        cache_dir=str(BASE_DIR / ".page_cache") if payload.get("cache") else None,
        obey_robots=bool(payload.get("obeyRobots", True)),
        cookies=Fetcher.parse_cookie_header(payload.get("cookie", "")),
        user_agent=(payload.get("userAgent") or "").strip(),
    )


@app.get("/")
def index():
    return render_template("index.html")


@app.get("/api/health")
def health():
    return jsonify({"ok": True, "version": __version__})


@app.post("/api/parse")
def api_parse():
    payload = request.get_json(silent=True) or {}
    url = (payload.get("url") or "").strip()
    if not url:
        return jsonify({"ok": False, "error": "请输入目录页地址"}), 400
    fetcher = _fetcher_from(payload)
    try:
        result = Engine(fetcher).parse(
            url,
            all_pages=bool(payload.get("allPages", False)),
        )
        return jsonify({
            "ok": True,
            "sourceUrl": result.source_url,
            "title": result.title,
            "author": result.author,
            "tocPages": result.toc_pages,
            "warning": result.warning,
            "chapters": [
                {
                    "title": c.title,
                    "url": c.urls[0],
                    "urls": c.urls,
                    "number": c.number,
                    "order": c.order,
                    "selected": True,
                }
                for c in result.chapters
            ],
        })
    except Exception as exc:
        return jsonify({"ok": False, "error": f"{type(exc).__name__}: {exc}"}), 400
    finally:
        fetcher.close()


@app.post("/api/build")
def api_build():
    payload = request.get_json(silent=True) or {}
    url = (payload.get("url") or "").strip()
    chapters = payload.get("chapters") or []
    if not url or not chapters:
        return jsonify({"ok": False, "error": "缺少目录地址或章节列表"}), 400

    job_id, job = _new_job()

    def run() -> None:
        fetcher = _fetcher_from(payload)
        try:
            engine = Engine(fetcher)
            title = (payload.get("title") or "未命名小说").strip()
            author = (payload.get("author") or "").strip()
            filename = _safe_filename(title)
            output_path = OUTPUT_DIR / f"{filename}.epub"
            counter = 2
            while output_path.exists():
                output_path = OUTPUT_DIR / f"{filename}_{counter}.epub"
                counter += 1

            def progress(done: int, total: int, message: str) -> None:
                _update_job(job, done=done, total=total, message=message)

            result = engine.build(
                url,
                chapters,
                {"title": title, "author": author, "source_url": url, "language": "zh"},
                output_path=output_path,
                mode=payload.get("mode", "plain"),
                workers=int(payload.get("workers", 4) or 4),
                max_images=int(payload.get("maxImages", 200) or 200),
                progress=progress,
            )
            _update_job(
                job,
                status="done",
                done=result.chapters_done,
                total=result.chapters_done,
                message="EPUB 已生成",
                result={
                    "filename": result.epub_path.name,
                    "title": result.title,
                    "chaptersDone": result.chapters_done,
                    "chaptersFailed": result.chapters_failed,
                    "images": result.images,
                    "totalChars": result.total_chars,
                    "validation": result.validation,
                },
            )
        except Exception as exc:
            _update_job(job, status="error", error=f"{type(exc).__name__}: {exc}", message="生成失败")
        finally:
            fetcher.close()

    threading.Thread(target=run, daemon=True, name=f"build-{job_id[:8]}").start()
    return jsonify({"ok": True, "jobId": job_id})


@app.get("/api/job/<job_id>")
def api_job(job_id: str):
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if job is None:
            abort(404)
        return jsonify({k: v for k, v in job.items() if k != "id"})


@app.get("/api/download/<job_id>")
def api_download(job_id: str):
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if job is None or job.get("status") != "done" or not job.get("result"):
            abort(404)
        filename = job["result"]["filename"]
    path = OUTPUT_DIR / filename
    if not path.exists():
        abort(404)
    return send_file(path, as_attachment=True, download_name=filename, mimetype="application/epub+zip")


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="小说目录页转 EPUB 本地网页工具")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址（默认 127.0.0.1）")
    parser.add_argument("--port", type=int, default=8765, help="端口（默认 8765）")
    parser.add_argument("--debug", action="store_true", help="调试模式")
    args = parser.parse_args()
    print(f"小说转 EPUB 已启动：http://{args.host}:{args.port}")
    app.run(host=args.host, port=args.port, debug=args.debug, threaded=True)


if __name__ == "__main__":
    main()
