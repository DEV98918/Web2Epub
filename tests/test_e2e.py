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

from mock_site import MockSite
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
