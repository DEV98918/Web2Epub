# -*- coding: utf-8 -*-
"""本地 mock 小说站，供离线端到端测试。"""

from __future__ import annotations

import base64
import json
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)

INDEX = """<!DOCTYPE html><html><head><meta charset="utf-8"><title>测试小说 - Mock站</title>
<meta name="author" content="测试作者"></head><body>
<h1>测试小说目录</h1>
<div id="list">
  <a href="/ch1.html">第一章 开端</a>
  <a href="/ch2.html">第2章 发展</a>
  <a href="/ch3.html">Chapter 3 The End</a>
</div>
<div class="latest"><a href="/ch3.html">最新章节：Chapter 3 The End</a></div>
</body></html>"""

CH1 = """<!DOCTYPE html><html><head><meta charset="utf-8"><title>第一章 开端</title></head><body>
<div id="content">
  <div class="toolbar"><a href="javascript:;">护眼</a> <a href="javascript:;">关灯</a> <span>大</span> <span>中</span> <span>小</span></div>
  <div class="info-line">作家手册</div>
  <div class="info-line">&gt; 第一章 开端（1 / 2）</div>
  <h1>第一章 开端</h1>
  <p>这是第一段的正文内容，足够长以通过正文识别阈值。</p>
  <p>这是第二段的正文内容。</p>
  <p>他<strong>大</strong>喊一声，声音在走廊里回荡了很久。</p>
  <p>请记住本站域名 www.mock.example.com</p>
  <div class="rel-shelf">
    <div class="rel-head"><span>相关小说</span><a href="/all">全部 &gt;</a></div>
    <ul class="rel-list">
      <li><a href="/r1"><img src="/rec1.png" alt="推荐书甲">推荐书甲</a></li>
      <li><a href="/r2"><img src="/rec2.png" alt="推荐书乙">推荐书乙</a></li>
    </ul>
  </div>
</div>
<div class="nav"><a href="/index.html">返回目录</a> <a href="/ch2.html">下一章</a></div>
</body></html>"""

CH2 = """<!DOCTYPE html><html><head><meta charset="utf-8"><title>第2章 发展</title></head><body>
<div id="content">
  <div class="panel">
    <div>作家手册</div>
    <div>首页</div>
    <div>护眼</div>
    <div>关灯</div>
    <div>大</div>
    <div>中</div>
    <div>小</div>
  </div>
  <div class="info-line">作家手册 &gt; 第2章 发展（2 / 2）</div>
  <h1>第2章 发展</h1>
  <p>发展篇的第一页正文内容，这里有一些文字。</p>
  <p>（本章未完，请点击下一页继续阅读）</p>
  <a href="/ch2-2.html">下一页 &gt;</a>
</div></body></html>"""

CH2_2 = """<!DOCTYPE html><html><head><meta charset="utf-8"><title>第2章 发展</title></head><body>
<div id="content">
  <h1>第2章 发展</h1>
  <p>发展篇的第二页正文内容，拼接后应出现在同一章。</p>
</div></body></html>"""

CH3 = """<!DOCTYPE html><html><head><meta charset="utf-8"><title>Chapter 3 The End</title></head><body>
<div id="content">
  <div class="toolbar"><a href="javascript:;">护眼</a> <a href="javascript:;">关灯</a> <span>大</span> <span>中</span> <span>小</span></div>
  <div class="info-line">作家手册 &gt; Chapter 3 The End（1 / 1）</div>
  <h1>Chapter 3 The End</h1>
  <p>The final chapter body text with enough characters to be detected as content.</p>
  <img src="/pic.png" alt="插图">
  <p>图片之后的正文段落。</p>
  <div class="recs">
    <h3>You may also like</h3>
    <ul>
      <li><a href="/r3"><img src="/rec3.png" alt="EnglishRecBook">EnglishRecBook</a></li>
      <li><a href="/r4"><img src="/rec4.png" alt="AnotherRecBook">AnotherRecBook</a></li>
    </ul>
  </div>
</div></body></html>"""

ENCODED_INDEX = """<!DOCTYPE html><html><head><meta charset="utf-8"><title>编码链接测试</title></head><body>
<div id="list">
  <a href="/ch1.html">第1章 甲</a>
  <a href="/ch2.html">第二卷总结感言&amp;假期</a>
  <a href="javascript:void(0);" data-enc="L2NoMi0yLmh0bWw=" class="js-protected-btn">第2章 乙</a>
  <a href="/ch3.html">第3章 丙</a>
</div>
</body></html>"""

FILES = {
    "index.html": INDEX.encode("utf-8"),
    "ch1.html": CH1.encode("utf-8"),
    "ch2.html": CH2.encode("utf-8"),
    "ch2-2.html": CH2_2.encode("utf-8"),
    "ch3.html": CH3.encode("utf-8"),
    "encoded-index.html": ENCODED_INDEX.encode("utf-8"),
    "pic.png": PNG_1X1,
    "robots.txt": b"User-agent: *\nAllow: /\n",
}


class EchoHandler(SimpleHTTPRequestHandler):
    """回显请求头，用于验证 Cookie / User-Agent 是否真的发出。"""

    def do_GET(self) -> None:
        if self.path.startswith("/echo"):
            body = json.dumps({
                "user_agent": self.headers.get("User-Agent"),
                "cookie": self.headers.get("Cookie"),
            }).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        super().do_GET()


class MockSite:
    def __init__(self) -> None:
        self.root = Path(__file__).resolve().parent / "_mock_root"
        self.root.mkdir(exist_ok=True)
        for name, content in FILES.items():
            (self.root / name).write_bytes(content)
        handler = lambda *args, **kwargs: EchoHandler(*args, directory=str(self.root), **kwargs)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        host, port = self.server.server_address[:2]
        return f"http://{host}:{port}"

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()
