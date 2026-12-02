# -*- coding: utf-8 -*-
"""网页 API 冒烟测试：首页 -> 解析 -> 生成 -> 轮询 -> 下载。"""

from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from mock_site import MockSite
from webnovel_epub import __version__

import app as web_app

SITE = MockSite()


class TestWebAPI(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        SITE.start()
        web_app.app.config["TESTING"] = True

    @classmethod
    def tearDownClass(cls) -> None:
        SITE.stop()

    def test_health_version(self) -> None:
        data = web_app.app.test_client().get("/api/health").get_json()
        self.assertEqual(data["version"], __version__)

    def test_full_flow(self) -> None:
        client = web_app.app.test_client()

        resp = client.get("/")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("小说网页", resp.get_data(as_text=True))

        base = {"url": SITE.base_url + "/index.html", "delay": 0}
        parsed = client.post("/api/parse", json=base).get_json()
        self.assertTrue(parsed["ok"], parsed)
        self.assertEqual(len(parsed["chapters"]), 3)

        started = client.post("/api/build", json={
            **base,
            "title": "接口测试书",
            "author": "测试",
            "mode": "plain",
            "workers": 2,
            "chapters": parsed["chapters"],
        }).get_json()
        self.assertTrue(started["ok"], started)
        job_id = started["jobId"]

        for _ in range(100):
            job = client.get(f"/api/job/{job_id}").get_json()
            if job["status"] != "running":
                break
            time.sleep(0.05)
        self.assertEqual(job["status"], "done", job)
        self.assertEqual(job["result"]["chaptersDone"], 3)
        self.assertTrue(job["result"]["validation"]["ok"])

        downloaded = client.get(f"/api/download/{job_id}")
        self.assertEqual(downloaded.status_code, 200)
        self.assertTrue(downloaded.get_data().startswith(b"PK"))
        self.assertIn("application/epub+zip", downloaded.content_type)
        downloaded.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
