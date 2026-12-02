# -*- coding: utf-8 -*-
"""端到端测试：目录识别 -> 抓取拼接 -> EPUB 打包。"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bs4 import BeautifulSoup

from mock_site import MockSite
from webnovel_epub import adapter
from webnovel_epub.engine import Engine, chapter_number
from webnovel_epub.fetcher import Fetcher

SITE = MockSite()


class TestE2E(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        SITE.start()

    @classmethod
    def tearDownClass(cls) -> None:
        SITE.stop()

    def setUp(self) -> None:
        self.fetcher = Fetcher(delay=0, obey_robots=True)
        self.engine = Engine(self.fetcher)

    def tearDown(self) -> None:
        self.fetcher.close()

    def test_chapter_number_helpers(self) -> None:
        self.assertEqual(chapter_number("第一章 开端"), 1)
        self.assertEqual(chapter_number("第2章 发展"), 2)
        self.assertEqual(chapter_number("Chapter 3 The End"), 3)
        self.assertEqual(chapter_number("Chapter IV Revenge"), 4)
        self.assertIsNone(chapter_number("正文"))
        self.assertIsNone(chapter_number("第二卷总结感言&国庆请假"))

    def test_parse_toc(self) -> None:
        result = self.engine.parse(SITE.base_url + "/index.html")
        self.assertEqual(len(result.chapters), 3, [c.title for c in result.chapters])
        self.assertEqual(result.chapters[0].title, "第一章 开端")
        self.assertEqual(result.chapters[1].title, "第2章 发展")
        self.assertEqual(result.chapters[2].title, "Chapter 3 The End")
        self.assertEqual(result.author, "测试作者")
        self.assertTrue(result.title)

    def test_next_page_variants(self) -> None:
        base = "https://example.com/ch/1/"
        cases = [
            ('<a href="/ch/1_2/">下一页 &gt;</a>', "https://example.com/ch/1_2/"),
            ('<button data-href="/ch/1_2/">下一页</button>', "https://example.com/ch/1_2/"),
            ('<a href="javascript:;" onclick="location.href=\'/ch/1_2/\'">下一页</a>',
             "https://example.com/ch/1_2/"),
            ('<a class="next" href="/ch/1/2/">下 一 页</a>', "https://example.com/ch/1/2/"),
            ('<a class="next" href="/ch/2/">下一章</a>', None),
        ]
        for html, expected in cases:
            soup = BeautifulSoup(html, "html.parser")
            self.assertEqual(adapter.extract_next_page(soup, base), expected, html)

    def test_encoded_toc_link_and_volume_order(self) -> None:
        result = self.engine.parse(SITE.base_url + "/encoded-index.html")
        titles = [c.title for c in result.chapters]
        self.assertEqual(len(result.chapters), 4, titles)
        self.assertEqual(titles[0], "第1章 甲")
        self.assertIn("第二卷总结感言", titles[1])  # 分卷总结夹在相邻章之间
        self.assertEqual(titles[2], "第2章 乙")  # data-enc 里的链接被还原
        self.assertEqual(result.chapters[2].urls, [SITE.base_url + "/ch2-2.html"])
        self.assertEqual(titles[3], "第3章 丙")
        self.assertIsNone(result.chapters[1].number)

    def test_ui_chrome_filter(self) -> None:
        # 每个按钮各占一行的工具面板：整段删掉
        panel = "作家手册\n首页\n护眼\n关灯\n大\n中\n小\n正文第一段。"
        cleaned = adapter.clean_content(panel)
        self.assertEqual(cleaned, "正文第一段。")
        # 单字命中的正文（"他/大/喊一声"）不能被当成字号按钮
        self.assertIn("大", adapter.clean_content("他\n大\n喊一声。"))
        # 图文模式：正文里的 <strong>大</strong> 要保留
        soup = BeautifulSoup('<div id="content"><p>他<strong>大</strong>喊一声。</p></div>', "html.parser")
        html, _ = adapter.sanitize_rich(soup.find(id="content"), "https://example.com/ch/1/")
        self.assertIn("<strong>大</strong>", html)
        # 图文模式：独立成块的「大」按钮要删掉
        soup = BeautifulSoup(
            '<div id="content"><div>护眼</div><div>大</div><p>正文段落。</p></div>', "html.parser")
        html, _ = adapter.sanitize_rich(soup.find(id="content"), "https://example.com/ch/1/")
        self.assertNotIn("护眼", html)
        self.assertNotIn("大", html)
        self.assertIn("正文段落", html)
        # 图文模式：站点提示与分页标记也要按文本规则删掉
        soup = BeautifulSoup(
            '<div id="content"><div>最新网址：m.example.org</div>'
            '<p>第1章 开端 (第1/3页)</p><p>真正的正文段落在这里。</p></div>', "html.parser")
        html, _ = adapter.sanitize_rich(soup.find(id="content"), "https://example.com/ch/1/")
        self.assertNotIn("最新网址", html)
        self.assertNotIn("第1/3页", html)
        self.assertIn("真正的正文段落在这里", html)

    def test_build_plain_epub(self) -> None:
        parsed = self.engine.parse(SITE.base_url + "/index.html")
        chapters = [
            {"title": c.title, "url": c.urls[0], "urls": c.urls, "selected": True}
            for c in parsed.chapters
        ]
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "test.epub"
            result = self.engine.build(
                SITE.base_url + "/index.html",
                chapters,
                {"title": "测试小说", "author": "测试作者", "source_url": SITE.base_url + "/index.html"},
                output_path=output,
                mode="plain",
                workers=2,
            )
            self.assertTrue(result.validation["ok"], result.validation)
            self.assertEqual(result.chapters_done, 3)
            self.assertFalse(result.chapters_failed)
            with zipfile.ZipFile(output) as zf:
                names = zf.namelist()
                chapters_xhtml = [n for n in names if n.startswith("EPUB/chapter_") and n.endswith(".xhtml")]
                self.assertEqual(len(chapters_xhtml), 3)
                text = "".join(zf.read(n).decode("utf-8") for n in chapters_xhtml)
                self.assertIn("这是第一段的正文内容", text)
                self.assertIn("发展篇的第二页正文内容", text)  # 多页拼接
                self.assertNotIn("请记住本站域名", text)  # 广告过滤
                self.assertNotIn("作家手册", text)  # 面包屑
                self.assertNotIn("（1 / 2）", text)  # 分页标记
                self.assertNotIn("（2 / 2）", text)
                self.assertNotIn("本章未完", text)  # 翻页提示不进正文
                for noise in ("护眼", "关灯", "首页", "进入书架", "作家手册", "日志"):
                    self.assertNotIn(noise, text)  # 阅读器工具栏按钮
                self.assertIn("他大喊一声", text)  # 行内 <strong> 不能把正文断成三行
                for noise in ("相关小说", "推荐书甲", "推荐书乙", "You may also like", "EnglishRecBook"):
                    self.assertNotIn(noise, text)  # 章末推荐区
                self.assertEqual(text.count("<h1>第一章 开端</h1>"), 1)  # 正文只保留一个标题 h1
                self.assertTrue(any("toc.ncx" in n for n in names))
                self.assertTrue(any("nav.xhtml" in n for n in names))

    def test_build_rich_epub_with_image(self) -> None:
        parsed = self.engine.parse(SITE.base_url + "/index.html")
        chapters = [
            {"title": c.title, "url": c.urls[0], "urls": c.urls, "selected": c.number == 3}
            for c in parsed.chapters
        ]
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "rich.epub"
            result = self.engine.build(
                SITE.base_url + "/index.html",
                chapters,
                {"title": "图文测试", "author": "", "source_url": SITE.base_url + "/index.html"},
                output_path=output,
                mode="rich",
                workers=1,
            )
            self.assertTrue(result.validation["ok"], result.validation)
            self.assertEqual(result.images, 1)
            with zipfile.ZipFile(output) as zf:
                text = zf.read("EPUB/chapter_0001.xhtml").decode("utf-8")
                self.assertIn("images/img_0001.png", text)
                self.assertNotIn("作家手册", text)
                for noise in ("护眼", "关灯", "<span>大</span>"):
                    self.assertNotIn(noise, text)  # 图文模式工具栏按钮也要删掉
                for noise in ("You may also like", "EnglishRecBook", "rec3.png"):
                    self.assertNotIn(noise, text)  # 推荐书卡与封面不得进入图文版
                self.assertIn("<h1>Chapter 3 The End</h1>", text)  # 重复标题被删后由生成器补上
                self.assertTrue(any(n.startswith("EPUB/images/img_0001") for n in zf.namelist()))

    def test_cookie_and_user_agent(self) -> None:
        parsed = Fetcher.parse_cookie_header(" cf_clearance=abc123; _cf_bm=xyz ; broken")
        self.assertEqual(parsed, {"cf_clearance": "abc123", "_cf_bm": "xyz"})
        fetcher = Fetcher(
            delay=0,
            cookies=parsed,
            user_agent="MyTestAgent/1.0",
        )
        try:
            resp = fetcher.get(SITE.base_url + "/echo")
            data = json.loads(resp.text)
            self.assertEqual(data["user_agent"], "MyTestAgent/1.0")
            self.assertIn("cf_clearance=abc123", data["cookie"])
        finally:
            fetcher.close()

    def test_robots_respected(self) -> None:
        fetcher = Fetcher(delay=0, obey_robots=True)
        fetcher._robots_cache[SITE.base_url] = False
        with self.assertRaises(Exception):
            fetcher.get(SITE.base_url + "/ch1.html")
        fetcher.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
