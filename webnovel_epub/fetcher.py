# -*- coding: utf-8 -*-
"""礼貌抓取器：同域限速、失败退避、磁盘缓存、robots.txt、编码探测。

不处理登录态、不绕过验证码、不绕过付费墙 —— 只抓公开可访问的内容。
"""

from __future__ import annotations

import hashlib
import re
import threading
import time
import urllib.robotparser
from pathlib import Path
from urllib.parse import urlsplit

import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
TIMEOUT = (10, 30)
MAX_RETRIES = 3


class FetchError(RuntimeError):
    pass


class RobotsDisallowed(FetchError):
    pass


class CaptchaRequired(FetchError):
    pass


class SimpleResponse:
    __slots__ = ("text", "status_code", "url", "from_cache")

    def __init__(self, text: str, status: int, url: str, from_cache: bool = False) -> None:
        self.text = text
        self.status_code = status
        self.url = url
        self.from_cache = from_cache


class _RateLimiter:
    """同一域名至少间隔 delay 秒，遇到 429/503 自动加倍。"""

    def __init__(self, delay: float) -> None:
        self.base_delay = max(0.0, delay)
        self.delay = self.base_delay
        self._next_allowed: dict[str, float] = {}
        self._lock = threading.Lock()

    def acquire(self, url: str) -> None:
        host = urlsplit(url).netloc.lower()
        while True:
            with self._lock:
                now = time.monotonic()
                wait = self._next_allowed.get(host, 0.0) - now
                if wait <= 0:
                    self._next_allowed[host] = now + self.delay
                    return
            time.sleep(min(wait, 5.0))

    def report_throttled(self) -> None:
        with self._lock:
            self.delay = min(max(self.delay * 2, 0.5), 30.0)

    def report_success(self) -> None:
        with self._lock:
            if self.delay > self.base_delay:
                self.delay = max(self.base_delay, self.delay * 0.9)


class Fetcher:
    def __init__(
        self,
        *,
        delay: float = 0.6,
        cache_dir: str | None = None,
        obey_robots: bool = True,
        cookies: dict[str, str] | None = None,
        user_agent: str | None = None,
    ) -> None:
        self.limiter = _RateLimiter(delay)
        self.obey_robots = obey_robots
        self.user_agent = (user_agent or "").strip() or USER_AGENT
        self.cache_dir = Path(cache_dir) if cache_dir else None
        if self.cache_dir:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": self.user_agent,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        })
        self.session.mount("https://", HTTPAdapter(max_retries=Retry(total=0), pool_maxsize=32))
        self.session.mount("http://", HTTPAdapter(max_retries=Retry(total=0), pool_maxsize=32))
        if cookies:
            self.session.cookies.update(cookies)
        self._robots_cache: dict[str, bool] = {}
        self._robots_lock = threading.Lock()

    # ---- robots.txt -----------------------------------------------------

    def robots_allows(self, url: str) -> bool:
        if not self.obey_robots:
            return True
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        with self._robots_lock:
            if origin in self._robots_cache:
                return self._robots_cache[origin]
        try:
            resp = self.session.get(origin + "/robots.txt", timeout=TIMEOUT)
            if resp.status_code != 200:
                allowed = True
            else:
                parser = urllib.robotparser.RobotFileParser()
                parser.parse(resp.text.splitlines())
                allowed = parser.can_fetch(self.user_agent, url)
        except requests.RequestException:
            allowed = True  # 拿不到 robots.txt 时不擅自禁止
        with self._robots_lock:
            self._robots_cache[origin] = allowed
        return allowed

    # ---- 缓存 -----------------------------------------------------------

    def _cache_path(self, url: str) -> Path | None:
        if not self.cache_dir:
            return None
        digest = hashlib.sha256(url.encode("utf-8")).hexdigest()
        return self.cache_dir / f"{digest}.html"

    def _cache_get(self, url: str) -> SimpleResponse | None:
        path = self._cache_path(url)
        if path is None or not path.exists():
            return None
        try:
            return SimpleResponse(path.read_text(encoding="utf-8"), 200, url, from_cache=True)
        except OSError:
            return None

    def _cache_put(self, url: str, text: str) -> None:
        path = self._cache_path(url)
        if path is None:
            return
        try:
            path.write_text(text, encoding="utf-8")
        except OSError:
            pass

    # ---- 编码 -----------------------------------------------------------

    @staticmethod
    def parse_cookie_header(text: str) -> dict[str, str]:
        """把浏览器复制来的 Cookie 字符串解析为字典。

        支持 `a=1; b=2` 形式，忽略空项和无等号片段。
        """
        result: dict[str, str] = {}
        for part in (text or "").split(";"):
            item = part.strip()
            if "=" not in item:
                continue
            key, value = item.split("=", 1)
            key = key.strip()
            if key:
                result[key] = value.strip()
        return result

    @staticmethod
    def _detect_encoding(resp: requests.Response) -> str:
        if resp.encoding and resp.encoding.lower() not in ("iso-8859-1", "ascii"):
            return resp.encoding
        match = re.search(rb"<meta[^>]+charset=[\"']?([\w-]+)", resp.content[:4096], re.IGNORECASE)
        if match:
            name = match.group(1).decode("ascii", "ignore").lower()
            return {"gbk": "gb18030", "gb2312": "gb18030"}.get(name, name)
        return resp.apparent_encoding or "utf-8"

    @staticmethod
    def _is_captcha(soup: BeautifulSoup, url: str) -> bool:
        if "WAF/VERIFY" in url.upper():
            return True
        title = soup.find("title")
        title_text = title.get_text(" ", strip=True) if title else ""
        if any(k in title_text for k in ("人机验证", "安全验证", "身份验证", "Just a moment", "Verify")):
            return True
        has_input = soup.find("input", attrs={"name": re.compile("captcha|code|verify", re.I)}) is not None
        has_image = any(
            "captcha" in ((img.get("src") or "") + " " + (img.get("id") or "")).lower()
            for img in soup.find_all("img")
        )
        return has_input and has_image

    # ---- 主入口 ---------------------------------------------------------

    def get(self, url: str, referer: str | None = None) -> SimpleResponse:
        if not self.robots_allows(url):
            raise RobotsDisallowed(f"robots.txt 不允许抓取：{url}")

        cached = self._cache_get(url)
        if cached is not None:
            return cached

        headers = {"Referer": referer} if referer else {}
        last_error: Exception | None = None
        for attempt in range(1, MAX_RETRIES + 2):
            self.limiter.acquire(url)
            try:
                resp = self.session.get(url, headers=headers, timeout=TIMEOUT)
            except requests.RequestException as exc:
                last_error = exc
                if attempt <= MAX_RETRIES:
                    time.sleep(min(2.0 ** attempt, 12.0))
                    continue
                raise FetchError(f"请求失败（已重试 {MAX_RETRIES} 次）：{url} — {exc}") from exc

            if resp.status_code in (429, 503):
                self.limiter.report_throttled()
                retry_after = resp.headers.get("Retry-After", "")
                try:
                    wait = min(max(float(retry_after), 1.0), 30.0)
                except ValueError:
                    wait = min(2.0 * attempt, 12.0)
                if attempt <= MAX_RETRIES:
                    time.sleep(wait)
                    continue
                raise FetchError(f"服务器持续限流（HTTP {resp.status_code}）：{url}")

            if resp.status_code >= 500:
                if attempt <= MAX_RETRIES:
                    time.sleep(min(2.0 * attempt, 12.0))
                    continue
                raise FetchError(f"服务器错误（HTTP {resp.status_code}）：{url}")

            if resp.status_code in (404, 410):
                return SimpleResponse(resp.text, resp.status_code, str(resp.url))

            resp.encoding = self._detect_encoding(resp)
            soup = BeautifulSoup(resp.text, "html.parser")
            if self._is_captcha(soup, str(resp.url)):
                raise CaptchaRequired(
                    f"站点启用了人机验证（例如 Cloudflare），工具收到的是验证页，不是目录页：{url}。"
                    "本工具不会绕过验证码。请在浏览器里完成验证后，"
                    "把该站点的 Cookie 与浏览器 User-Agent 填到网页的「高级选项」再试；"
                    "或换一个没有此防护的站点 / 使用站点自带的导出功能。"
                )
            self.limiter.report_success()
            self._cache_put(url, resp.text)
            return SimpleResponse(resp.text, resp.status_code, str(resp.url))

        raise FetchError(f"请求失败：{url} — {last_error}")

    def get_bytes(self, url: str, referer: str | None = None) -> tuple[bytes, str]:
        """下载图片等二进制资源，返回 (内容, content-type)。"""
        if not self.robots_allows(url):
            raise RobotsDisallowed(f"robots.txt 不允许抓取：{url}")
        headers = {"Referer": referer} if referer else {}
        last_error: Exception | None = None
        for attempt in range(1, MAX_RETRIES + 2):
            self.limiter.acquire(url)
            try:
                resp = self.session.get(url, headers=headers, timeout=TIMEOUT)
            except requests.RequestException as exc:
                last_error = exc
                if attempt <= MAX_RETRIES:
                    time.sleep(min(2.0 ** attempt, 8.0))
                    continue
                raise FetchError(f"资源下载失败：{url} — {exc}") from exc
            if resp.status_code in (429, 503):
                self.limiter.report_throttled()
                if attempt <= MAX_RETRIES:
                    time.sleep(min(2.0 * attempt, 10.0))
                    continue
            if resp.status_code >= 400:
                raise FetchError(f"资源 HTTP {resp.status_code}：{url}")
            content_type = resp.headers.get("Content-Type", "").split(";")[0].strip().lower()
            if not content_type.startswith("image/"):
                raise FetchError(f"不是图片资源：{url}（{content_type}）")
            return resp.content, content_type
        raise FetchError(f"资源下载失败：{url} — {last_error}")

    def close(self) -> None:
        self.session.close()
