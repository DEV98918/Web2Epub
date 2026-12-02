# -*- coding: utf-8 -*-
"""站点无关的目录 / 正文识别与净化。

设计思路沿用 DEV98918/novel_downloader 的 site_adapter：
多模板候选 + 结构启发式，不写死任何站点选择器。
在其基础上补充了英文章节标题（Royal Road / AO3 / Wattpad 等），
并提供「保留图文」模式所需的 HTML 净化。
"""

from __future__ import annotations

import base64
import binascii
import re
from copy import deepcopy
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup, Comment, NavigableString, Tag
from bs4.formatter import EntitySubstitution, HTMLFormatter

# bs4 4.15 起不再注册 "xhtml" 字符串 formatter，必须显式指定 XML 实体替换，
# 否则 '&' 不会转义，产出的 XHTML 非法。
XHTML_FORMATTER = HTMLFormatter(entity_substitution=EntitySubstitution.substitute_xml)

# ---------------------------------------------------------------------------
# 章节标题识别
# ---------------------------------------------------------------------------

CHAPTER_TITLE_RE = re.compile(
    r"^\s*(?:"
    r"第\s*[0-9零〇一二两三四五六七八九十百千万]+\s*[章节回卷部篇]"
    r"|(?:正文|楔子|序章|序言|前言|引子|尾声|终章|番外|后记|楔子)(?:\s|$|[：:])"
    r"|(?:Chapter|Ch\.?|Part|Book|Volume|Vol\.?|Episode|Section|Act)\s+"
    r"(?:[0-9]+|[IVXLCDM]+)(?:\b|[.：:])"
    r"|(?:Prologue|Epilogue|Foreword|Interlude|Side\s+Story)(?:\b|[.：:])"
    r")",
    re.IGNORECASE,
)

# 目录页常见容器（按优先级）
TOC_SELECTORS = (
    "#list", ".listmain", ".list-main", "#chapterlist", "#chapter-list",
    ".chapter-list", ".chapterlist", ".book-chapter", ".book_list", ".booklist",
    ".volume-wrap", ".volume-list", ".directory", ".catalog", "#catalog",
    ".wrapper_list", ".mulu", "#mulu", "dl", "ul.chapter", ".main_text",
    ".toc", ".table-of-contents", ".chapter-list a", "[class*='chapter-list']",
)

# 正文容器常见选择器
CONTENT_SELECTORS = (
    "#readPanel", ".readChapterAppendBody", "#showReading", "#readcontent",
    "#content", "#chaptercontent", "#chapter-content", "#booktxt", "#txtContent",
    "#txtcontent", "#read-content", "#articlecontent", "#htmlContent", "#booktext",
    "#nr1", "#nr", ".content", ".showtxt", ".read-content", ".reader-content",
    ".book-content", ".novel-content", ".article-content", ".article-body",
    ".entry-content", ".post-content", ".item-content", ".chapter-content",
    ".chapter-body", ".story-content", ".userstuff", "[role='main']", "article",
)

DROP_TAGS = (
    "script", "style", "ins", "iframe", "noscript", "svg", "canvas",
    "form", "button", "input", "select", "textarea", "nav", "aside",
    "audio", "video", "object", "embed", "link", "meta", "template",
)

DROP_SELECTORS = (
    ".orderBox", ".order-box", ".order_list", ".showBooking",
    "#vipPanel", "#vipBox", ".vipPanel", ".vipBox",
    ".book_title", ".chapterSplitLine", "#chapterName", "#chapterNum",
    ".read-inline-img", ".ad", ".ads", ".advert", ".advertisement",
    ".adsbygoogle", ".gg", ".bdshare", ".share", ".bottem", ".bottom",
    ".page_chapter", ".report", ".readfoot", ".foot", ".footer",
    ".breadcrumb", ".crumbs", ".hidden", "[style*='display:none']",
    "[style*='display: none']", ".tips", ".recommend", ".related",
    ".cookie-banner", ".newsletter", ".modal", ".popup",
    "[class*='bread']", "[class*='crumb']", "[id*='bread']", "[id*='crumb']",
    ".location", ".position", ".current-position", ".path-nav",
    ".read-tool", ".readtool", ".reading-toolbar", ".reader-toolbar",
    ".read-tools", ".reader-tools", ".font-size", ".fontsize", ".font-bar",
    ".chapter-nav", ".chapter-tools", ".page-tools", ".reader-bar",
)

# 面包屑 / 分页标记 / 重复章节标题：常与正文同处一个容器，需按文本特征清除
BREADCRUMB_RE = re.compile(r"^[^>›»≫，。！？；：\n]{1,20}\s*[>›»≫]\s*[^>›»≫\n]{1,80}$")
PAGE_MARKER_RE = re.compile(
    r"^[>›»≫]?\s*(?:第\s*[0-9零〇一二两三四五六七八九十百千万]+\s*[章节回卷部篇]?)?"
    r"[^，。！？；：\n]{0,40}[（(]\s*\d+\s*/\s*\d+\s*(?:页|頁)?\s*[)）]\s*$"
)
SENTENCE_END_RE = re.compile(r"[。！？，；：]")

# 章节末尾的推荐区标题。后面常接一排书卡（封面图 + 书名链接），
# 纯文字模式会压成一行书名串，图文模式会把封面一起塞进 EPUB。
RELATED_HEADING_RE = re.compile(
    r"^\s*(?:"
    r"相关小说|相关推荐|相关作品|相关阅读|相关书籍|相关链接|"
    r"猜你喜欢|你可能喜欢|大家都在看|热门推荐|推荐阅读|推荐小说|"
    r"更多小说|延伸阅读|书友还喜欢|看了还看|同类推荐|"
    r"Related(?:\s+(?:Novels?|Books?|Stories|Posts|Titles))?|"
    r"You\s+may\s+also\s+like|Recommended(?:\s+(?:Reading|Books?|Stories|Titles))?|"
    r"Similar\s+(?:Books?|Stories|Novels?|Titles)|More\s+like\s+this|Recommendations"
    r")"
    r"(?:\s*[（(]\s*\d+\s*[)）])?"
    r"(?:\s*(?:全部|更多|推荐|阅读|查看全部|All))?"
    r"\s*[>›»]?\s*$",
    re.IGNORECASE,
)

NEXT_PAGE_WORDS = frozenset(("下一页", "下一頁", "下页", "下頁", "后一页", "后頁", "Next", "Next Page", "›", "»"))

AD_KEYWORDS = (
    "本站首发", "首发于", "最快更新", "请记住本书", "请收藏本站", "求收藏",
    "求推荐票", "求月票", "求推荐", "手机版阅读网址", "手机阅读", "手机用户请",
    "章节错误", "点此举报", "举报后删除", "温馨提示", "手机浏览器", "电脑版",
    "加入书签", "推荐本书", "投推荐票", "笔趣", "书海阁", "八一中文",
    "新笔趣", "顶点小说", "本站网址", "永久免费", "无弹窗", "全文阅读",
    "本站域名", "最新章节", "书友群", "公众号", "二维码", "扫码",
    "最新网址", "最新地址", "本章未完", "本章未完结",
)

CONTINUE_READING_RE = re.compile(
    r"(?:本章|本章节|本页).{0,6}(?:未完|未完结|还没完).{0,20}"
    r"(?:下一页|下一頁|下页|继续阅读|继续閱讀|点击|點擊)"
    r"|(?:点击|點擊|请点|請點).{0,8}(?:下一页|下一頁|下页).{0,8}(?:继续|繼續)",
)

NAV_WORDS = frozenset(
    "上一章 下一章 上一页 下一页 返回目录 目录 加入书签 章节目录 推荐本书".split()
)

# 阅读器工具栏：护眼/关灯/字号/书架这一类按钮，既不是导航也不是正文，
# 但常和正文同处一个容器，且往往各自独占一行。
UI_CHROME_WORDS = frozenset(
    """
    护眼 关灯 开灯 首页 书架 加入书架 进入书架 移除书架 我的书架 全部书架
    大 中 小 特大 超大 字体 字号 字体大小 背景 背景色 主题 换源 换源阅读
    目录 章节目录 返回目录 返回书页 返回列表 上一章 下一章 上一页 下一页
    日间 夜间 日间模式 夜间模式 护眼模式 阅读设置 阅读模式 设置 全屏 退出全屏
    报错 章节报错 内容报错 举报 投推荐票 推荐本书 加入书签 书签 书架列表
    作家手册 作者手册 作品目录 最新章节 开始阅读 继续阅读 从头阅读
    首页 目录页 详情 书籍详情 作品详情 打赏 月票 推荐票 评论 章评
    """.split()
)

URL_LINE_RE = re.compile(
    r"^(?:https?://|www\.|wap\.|m\.)\S*$|^[a-z0-9\-]+(?:\.[a-z0-9\-]+)*\.[a-z]{2,6}(?:/\S*)?$",
    re.IGNORECASE,
)
NAV_LINE_RE = re.compile(
    r"^[\s\-—_=*·•|/\\<>《》\[\]【】()（）,，.。:：]+$"
    r"|^(?:上一章|下一章|上一页|下一页|目录|返回目录|加入书签|章节目录|推荐本书|返回书页|返回列表)$",
    re.IGNORECASE,
)
NAV_SPLIT_RE = re.compile(r"[\s|/·•<>《》【】\[\]()（）\-—_]+")
INLINE_URL_RE = re.compile(
    r"(?:https?://|www\.)\S+|(?:[a-z0-9\-]+\.)+(?:com|net|org|cc|cn|vip|la|tv|info|xyz|top|pw|me|io|us|co)(?:/\S*)?",
    re.IGNORECASE,
)
PROMO_PATTERNS = (
    re.compile(r"您收到了?一个新的?章节更新"),
    re.compile(r"阅读链接"),
    re.compile(r"推荐阅读《"),
    re.compile(r"使用.{0,12}APP.{0,20}下载"),
    re.compile(r"【\s*搜\s*】|【\s*索\s*】"),
)
AD_MAX_LINE_LEN = 80
BLOCK_TAGS = frozenset(
    "p div br li dd dt h1 h2 h3 h4 h5 h6 tr table section article blockquote pre".split()
)


# ---------------------------------------------------------------------------
# 文本工具
# ---------------------------------------------------------------------------

def normalize_text(raw: str) -> str:
    text = raw.replace("\r\n", "\n").replace("\r", "\n").replace("\xa0", " ").replace("\u3000", " ")
    return "\n".join(line.rstrip() for line in text.split("\n"))


def block_text(node: Tag) -> str:
    """按块级元素分行；行内标签（strong/em/span）不制造换行。

    旧实现按「文本节点的父标签是否为块级」判断，结果 <p>他<strong>大</strong>喊</p>
    会被拆成三行，读起来像断句错误的诗。
    """
    parts: list[str] = []

    def walk(element: Tag) -> None:
        for child in element.children:
            if isinstance(child, Comment):
                continue
            if isinstance(child, NavigableString):
                parts.append(str(child))
                continue
            if not isinstance(child, Tag):
                continue
            if child.name == "br":
                parts.append("\n")
            elif child.name in BLOCK_TAGS:
                parts.append("\n")
                walk(child)
                parts.append("\n")
            else:
                walk(child)

    walk(node)
    return "".join(parts)


def is_ad_line(line: str) -> bool:
    if not line or NAV_LINE_RE.search(line):
        return True
    if URL_LINE_RE.match(line):
        return True
    lowered = line.lower()
    if any(pattern.search(line) for pattern in PROMO_PATTERNS):
        return True
    if len(line) > AD_MAX_LINE_LEN:
        return False
    if any(keyword in lowered for keyword in AD_KEYWORDS):
        return True
    parts = [p for p in NAV_SPLIT_RE.split(line) if p]
    if parts and all(p in NAV_WORDS for p in parts):
        return True
    return False


def is_non_body_line(line: str) -> bool:
    """判断是否为面包屑、分页标记、重复章节标题等非正文行。"""
    if is_ad_line(line):
        return True
    if CONTINUE_READING_RE.search(line):
        return True
    if BREADCRUMB_RE.match(line) or PAGE_MARKER_RE.match(line):
        return True
    if line[0] in ">›»≫" and len(line) <= 120:
        return True
    # 正文开头重复的章节标题：EPUB 会自行加 <h1>，这里重名只会显得啰嗦
    if CHAPTER_TITLE_RE.match(line) and len(line) <= 60 and not SENTENCE_END_RE.search(line):
        return True
    return False


def is_related_heading(text: str) -> bool:
    """是否为推荐区标题（相关小说 / 猜你喜欢 / You may also like 等）。"""
    return bool(text and len(text.strip()) <= 40 and RELATED_HEADING_RE.match(text.strip()))


def is_ui_chrome_line(line: str) -> bool:
    """是否为阅读器工具栏的一行（护眼 / 关灯 / 大 中 小 / 进入书架 …）。"""
    text = line.strip()
    if not text or len(text) > 30:
        return False
    if text in UI_CHROME_WORDS:
        return True
    # 「护眼|关灯|大|中|小」这种用分隔符连成一行的工具栏
    parts = [p for p in NAV_SPLIT_RE.split(text) if p]
    return len(parts) >= 2 and all(p in UI_CHROME_WORDS for p in parts)


def drop_ui_chrome_runs(lines: list[str]) -> list[str]:
    """删除成组出现的工具栏行，保留单字正文。

    工具栏按钮在纯文字模式下会被压成连续多行（护眼 / 关灯 / 大 / 中 / 小），
    单看每一行都和正文无异；连续两行以上同时命中才判定为工具栏整段删除。
    单独一行只删长度 >= 2 的明确词，像「大」「中」「小」这种单字宁可不删。
    """
    if not lines:
        return lines
    flags = [is_ui_chrome_line(line) for line in lines]
    keep = [True] * len(lines)
    index = 0
    while index < len(lines):
        if not flags[index]:
            index += 1
            continue
        end = index
        while end < len(lines) and flags[end]:
            end += 1
        run = end - index
        if run >= 2 or len(lines[index].strip()) >= 2:
            for pos in range(index, end):
                keep[pos] = False
        index = end
    return [line for line, ok in zip(lines, keep) if ok]


def strip_related_sections(container: Tag) -> None:
    """删除容器内的章节末尾推荐区（标题 + 书卡链接/封面）。

    这类区块常和正文同处一个 div，但既不是 nav/aside，也不会用
    .related 之类可预测的类名，只能靠标题语义 + 链接/图片密度识别。
    只删除最外层命中节点，避免嵌套容器重复处理。
    """
    candidates: list[Tag] = []
    for tag in container.find_all(("div", "section", "ul", "ol", "aside", "article")):
        text = tag.get_text(" ", strip=True)
        if not text or len(text) > 1500:
            continue
        links = tag.find_all("a", href=True)
        images = tag.find_all("img")
        has_heading = is_related_heading(text)
        if not has_heading:
            for child in tag.find_all(("h1", "h2", "h3", "h4", "h5", "div", "span", "p", "strong", "b")):
                if is_related_heading(child.get_text(" ", strip=True)):
                    has_heading = True
                    break
        if has_heading:
            # 书名也可能不是链接而是纯文本（如截图里的书名串），短区块一并删
            if len(links) >= 2 or len(images) >= 1 or len(text) <= 300:
                candidates.append(tag)
        elif len(links) >= 4 and len(text) <= 600:
            # 兜底：没有标题词，但明显是链接农场（书名 + 书名的短链接堆）
            link_len = sum(len(a.get_text(strip=True)) for a in links)
            if link_len / max(len(text), 1) >= 0.6:
                candidates.append(tag)

    if not candidates:
        return
    ids = {id(tag) for tag in candidates}
    for tag in candidates:
        if any(id(parent) in ids for parent in tag.parents):
            continue  # 父节点已命中，子节点无需再处理
        tag.decompose()


def strip_ui_chrome_nodes(container: Tag) -> None:
    """删除容器内的阅读器工具栏节点（护眼 / 关灯 / 字号 / 书架 / 翻页按钮）。

    这些按钮常和正文同容器，只是普通 div/span/a，没有统一类名。
    单字按钮（大 / 中 / 小）要额外确认它独占一个块，否则会误删
    正文里被标签包起来的单字，比如「他<strong>大</strong>喊一声」。
    """
    for tag in list(container.find_all(
            ("a", "span", "li", "em", "i", "b", "strong", "div", "p", "dt", "dd", "td"))):
        if tag.find("img"):
            continue
        text = tag.get_text(" ", strip=True)
        if not text or not is_ui_chrome_line(text):
            continue
        if len(text) == 1:
            block = tag if tag.name in ("div", "p", "li", "td", "section", "dd", "dt") \
                else tag.find_parent(("p", "div", "li", "td", "section"))
            if block is None or block.get_text(" ", strip=True) != text:
                continue  # 只是正文里的单个字，不是按钮
        tag.decompose()


def clean_content(raw_text: str) -> str:
    text = normalize_text(raw_text)
    text = re.sub(r"function\s+\w+\s*\([^)]*\)\s*\{[^{}]*\}\s*", "\n", text)
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"</?[a-zA-Z][^>]{0,80}>", "", text)
    lines: list[str] = []
    for raw_line in text.split("\n"):
        line = raw_line.strip()
        if not line:
            continue
        line = re.sub(r"[ \t]{2,}", " ", line)
        if is_related_heading(line):
            # 推荐区在章末，标题之后全是书卡，直接截断
            break
        if is_non_body_line(line):
            # 面包屑前常有一行孤立的站点栏目名（如「作家手册」），一并丢掉。
            # 只对很短的标签行生效，避免误伤刚开头的一两句正文。
            if (lines and len(lines) <= 6 and len(lines[-1]) <= 8
                    and not SENTENCE_END_RE.search(lines[-1])):
                lines.pop()
            continue
        line = INLINE_URL_RE.sub("", line).strip()
        if line:
            lines.append(line)
    return "\n".join(drop_ui_chrome_runs(lines))


def strip_boilerplate(container: Tag) -> None:
    for tag in container.find_all(DROP_TAGS):
        tag.decompose()
    for selector in DROP_SELECTORS:
        for tag in container.select(selector):
            tag.decompose()


# ---------------------------------------------------------------------------
# 目录解析
# ---------------------------------------------------------------------------

@dataclass
class TocEntry:
    title: str
    url: str
    order: int = 0


@dataclass
class TocPage:
    entries: list[TocEntry] = field(default_factory=list)
    next_page: str | None = None
    containers_tried: int = 0


def _anchor_text(a: Tag) -> str:
    text = (a.get("title") or "").strip() or a.get_text(" ", strip=True)
    return re.sub(r"\s+", " ", text).strip()


def _encoded_link(a: Tag) -> str | None:
    """部分站点把真实链接藏在 data-* 的 Base64 里，href 只是 javascript:void(0)。"""
    for key, value in a.attrs.items():
        if not key.lower().startswith("data-") or not isinstance(value, str):
            continue
        raw = value.strip()
        if not raw or len(raw) > 1000:
            continue
        try:
            decoded = base64.b64decode(raw + "=" * (-len(raw) % 4), validate=True).decode("utf-8")
        except (binascii.Error, UnicodeDecodeError, ValueError):
            continue
        decoded = decoded.strip()
        if decoded.startswith(("http://", "https://", "/", "./", "../")):
            return decoded
    return None


def _link_candidates(scope: Tag, base_url: str, host: str) -> list[TocEntry]:
    entries: list[TocEntry] = []
    for order, a in enumerate(scope.find_all("a", href=True)):
        href = (a.get("href") or "").strip()
        if href and not href.startswith(("javascript:", "#", "mailto:", "tel:", "data:")):
            url = urljoin(base_url, href)
        else:
            encoded = _encoded_link(a)
            if not encoded:
                continue
            url = urljoin(base_url, encoded)
        if urlsplit(url).netloc.lower() != host:
            continue
        title = _anchor_text(a)
        if not title or len(title) > 100:
            continue
        if not CHAPTER_TITLE_RE.match(title):
            continue
        entries.append(TocEntry(title, url, order))
    return entries


def _dedupe(entries: list[TocEntry]) -> list[TocEntry]:
    seen: set[str] = set()
    result: list[TocEntry] = []
    for entry in entries:
        if entry.url in seen:
            continue
        seen.add(entry.url)
        result.append(entry)
    return result


def _next_toc_page(soup: BeautifulSoup, base_url: str, page_url: str) -> str | None:
    for a in soup.find_all("a", href=True):
        rel = " ".join(a.get("rel") or []).lower()
        classes = " ".join(a.get("class") or []).lower()
        text = a.get_text(strip=True)
        if rel == "next" or "next" in classes.split() or text in ("下一页", "下页", "后一页", "Next"):
            candidate = urljoin(base_url, a["href"].strip())
            if candidate != page_url:
                return candidate
    return None


def parse_toc_page(soup: BeautifulSoup, page_url: str, *, min_chapter_links: int = 3) -> TocPage:
    """解析单页目录：先试已知容器，再退化为全页扫描。"""
    host = urlsplit(page_url).netloc.lower()
    best: list[TocEntry] = []
    containers_tried = 0
    for selector in TOC_SELECTORS:
        for scope in soup.select(selector):
            containers_tried += 1
            entries = _dedupe(_link_candidates(scope, page_url, host))
            if len(entries) > len(best):
                best = entries

    whole_page = _dedupe(_link_candidates(soup, page_url, host))
    if len(whole_page) > len(best) * 1.2:
        chosen = whole_page
    elif len(best) >= min_chapter_links:
        chosen = best
    else:
        chosen = whole_page or best

    return TocPage(
        entries=_dedupe(chosen),
        next_page=_next_toc_page(soup, page_url, page_url),
        containers_tried=containers_tried,
    )


# ---------------------------------------------------------------------------
# 章节页解析
# ---------------------------------------------------------------------------

def page_chapter_title(soup: BeautifulSoup) -> str:
    node = soup.select_one(
        ".bookname h1, .bookname h2, .content h1, #nr_title, .title h1, h1, #title, "
        ".chapter-title, .chapter-title h1, h1.chapter-title, [class*='chapter-title'] h1"
    )
    if node is not None:
        return node.get_text(" ", strip=True)
    title = soup.find("title")
    return title.get_text(" ", strip=True) if title else ""


def _link_density(node: Tag, text_len: int) -> float:
    link_len = sum(len(a.get_text(strip=True)) for a in node.find_all("a"))
    return link_len / text_len if text_len else 1.0


def _candidate_score(node: Tag) -> int | None:
    text_len = len(re.sub(r"\s", "", node.get_text()))
    if text_len < 8:
        return None
    if _link_density(node, text_len) > 0.5:
        return None
    blocks = len(node.find_all(("p", "br", "div"), recursive=True))
    return text_len + min(blocks, 200) * 5


def find_content_node(soup: BeautifulSoup) -> Tag | None:
    best_node: Tag | None = None
    best_score = 0
    for selector in CONTENT_SELECTORS:
        for node in soup.select(selector):
            score = _candidate_score(node)
            if score is not None and score > best_score:
                best_score, best_node = score, node
    if best_node is not None:
        return best_node
    for node in soup.find_all(("div", "article", "section", "main", "td")):
        score = _candidate_score(node)
        if score is not None and score > best_score:
            best_score, best_node = score, node
    return best_node


def extract_text(soup: BeautifulSoup) -> str:
    """纯净文字模式：返回按段落分行的正文。"""
    node = find_content_node(soup)
    if node is not None:
        stripped = deepcopy(node)
        strip_boilerplate(stripped)
        strip_related_sections(stripped)
        text = clean_content(block_text(stripped))
        if len(text) >= 8:
            return text
    body = deepcopy(soup.body or soup)
    strip_boilerplate(body)
    strip_related_sections(body)
    text = clean_content(block_text(body))
    lines = [line for line in text.split("\n") if len(line) >= 4]
    joined = "\n".join(lines)
    return joined if len(joined) >= 8 else ""


# --- 保留图文模式 ---------------------------------------------------------

ALLOWED_TAGS = frozenset(
    "p br h1 h2 h3 h4 h5 h6 strong b em i u s ul ol li blockquote pre code "
    "img figure figcaption table thead tbody tr th td div span hr".split()
)
DROP_IN_RICH = ("script", "style", "ins", "iframe", "noscript", "svg", "canvas",
                "form", "button", "input", "select", "textarea", "nav", "aside",
                "audio", "video", "object", "embed", "link", "meta", "template")


def sanitize_rich(node: Tag, page_url: str) -> tuple[str, list[str]]:
    """把正文节点净化为可放进 EPUB 的 XHTML 片段，并收集图片绝对 URL。"""
    clone = deepcopy(node)
    for tag in clone.find_all(DROP_IN_RICH):
        tag.decompose()
    for selector in DROP_SELECTORS:
        for tag in clone.select(selector):
            tag.decompose()
    strip_related_sections(clone)
    strip_ui_chrome_nodes(clone)

    # 面包屑 / 分页标记 / 重复章节标题 / 站点提示，常与正文同容器，按文本特征就地删除。
    # 这里复用纯文字模式的判定，否则图文版会把「最新网址：…」「(第1/3页)」原样带进 EPUB。
    for tag in list(clone.find_all(("p", "div", "h1", "h2", "h3", "li", "blockquote", "span"))):
        text = tag.get_text(" ", strip=True)
        if not text or len(text) > 120 or tag.find("img"):
            continue
        if is_non_body_line(text) or text.startswith((">", "›", "»")):
            tag.decompose()

    # 去掉导航性质的链接，保留文字
    for a in clone.find_all("a"):
        a.unwrap()

    # 剥掉所有属性，仅图片保留 src / alt / title
    for tag in clone.find_all(True):
        keep: dict[str, str] = {}
        if tag.name == "img":
            for key in ("src", "data-src", "data-original", "alt", "title"):
                value = tag.get(key)
                if value and isinstance(value, str):
                    keep[key] = value
        tag.attrs = keep

    images: list[str] = []
    for img in clone.find_all("img"):
        src = (img.get("src") or img.get("data-src") or img.get("data-original") or "").strip()
        if not src or src.startswith(("data:", "blob:")):
            img.decompose()
            continue
        absolute = urljoin(page_url, src)
        if not absolute.lower().startswith(("http://", "https://")):
            img.decompose()
            continue
        images.append(absolute)
        img.attrs = {"src": absolute, "alt": img.get("alt", "")}
        # EPUB XHTML 要求 img 自闭合，BeautifulSoup 的 xhtml 序列化会处理

    # 顶层裸文本包进 <p>，否则 EPUB 阅读器不渲染
    for child in list(clone.children):
        if isinstance(child, NavigableString) and str(child).strip():
            child.replace_with(clone.new_tag("p", string=str(child).strip()))

    # 移除空的块级元素
    for tag in clone.find_all(("p", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6")):
        if not tag.get_text(strip=True) and not tag.find("img"):
            tag.decompose()

    html = clone.decode_contents(formatter=XHTML_FORMATTER)
    return html, images


def extract_rich(soup: BeautifulSoup, page_url: str) -> tuple[str, list[str]]:
    node = find_content_node(soup)
    if node is None:
        node = soup.body or soup
    return sanitize_rich(node, page_url)


def _compact_nav_text(text: str) -> str:
    return re.sub(r"[\s>›»≫→…·\.\|:：\-—_]+", "", text or "").lower()


def _is_next_page_text(text: str) -> bool:
    compact = _compact_nav_text(text)
    if not compact or len(compact) > 12:
        return False
    if compact in {"下一页", "下一頁", "下页", "下頁", "后一页", "后頁", "next", "nextpage"}:
        return True
    return compact.startswith("下一页") or compact.startswith("下一頁")


def _element_url(tag: Tag) -> str | None:
    for attr in ("href", "data-href", "data-url", "data-next", "data-src"):
        value = tag.get(attr)
        if not isinstance(value, str):
            continue
        value = value.strip()
        if not value:
            continue
        lowered = value.lower()
        if lowered.startswith(("javascript:", "#", "void", "mailto:", "tel:")):
            continue
        return value
    onclick = tag.get("onclick")
    if isinstance(onclick, str):
        match = re.search(r"""['"]([^'"]+)['"]""", onclick)
        if match and re.match(r"^(?:https?://|/|\./|\.\./)", match.group(1)):
            return match.group(1)
    return _encoded_link(tag)


def extract_next_page(soup: BeautifulSoup, page_url: str) -> str | None:
    """找章节的「下一页」：兼容箭头文字、button、data-* 与 onclick 跳转。"""
    candidates: list[tuple[int, str]] = []
    for tag in soup.find_all(("a", "button", "div", "span", "li", "link")):
        text = tag.get_text(" ", strip=True) if tag.name != "link" else ""
        label = " ".join(filter(None, [text, tag.get("title"), tag.get("aria-label")]))
        rel = " ".join(tag.get("rel") or []).lower()
        ident = " ".join([*(tag.get("class") or []), tag.get("id") or ""]).lower()
        matched_text = _is_next_page_text(label)
        matched_attr = rel == "next" or "next" in ident.split() or "next" in ident
        if not matched_text and not matched_attr:
            continue
        # 图标按钮没有文字时只能靠 class，但「下一章」绝不能当成分页
        if not matched_text and ("章" in text or "回" in text or "chapter" in ident or "prev" in ident):
            continue
        raw = _element_url(tag)
        if not raw:
            continue
        candidate = urljoin(page_url, raw)
        if candidate == page_url:
            continue
        candidates.append((0 if matched_text else 1, candidate))
    candidates.sort(key=lambda item: item[0])
    return candidates[0][1] if candidates else None


# ---------------------------------------------------------------------------
# 元数据
# ---------------------------------------------------------------------------

def extract_metadata(soup: BeautifulSoup, source_url: str) -> dict[str, str]:
    title = ""
    og = soup.find("meta", property="og:title")
    if og and og.get("content"):
        title = og["content"].strip()
    if not title and soup.title:
        title = soup.title.get_text(" ", strip=True)
    # 去掉站点后缀，例如「第一章 小说名 - 笔趣阁」
    title = re.sub(r"\s*[-_|—–]\s*[^-\u4e00-\u9fff]{0,20}$", "", title).strip()

    author = ""
    for attr in ({"property": "author"}, {"name": "author"}):
        tag = soup.find("meta", attrs=attr)
        if tag and tag.get("content"):
            author = tag["content"].strip()
            break

    return {"title": title, "author": author, "source_url": source_url}
