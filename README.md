# 小说网页 → EPUB

![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB?style=flat-square)
![Tests](https://github.com/DEV98918/Web2Epub/actions/workflows/tests.yml/badge.svg?branch=main)
![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg?style=flat-square)
![Output: EPUB](https://img.shields.io/badge/Output-EPUB-EA4A2C?style=flat-square)
![Last commit](https://img.shields.io/github/last-commit/DEV98918/Web2Epub?style=flat-square)

当前版本：**v0.2**（2026-12-02）

一个本地运行的小工具：给它一个小说目录页，它识别章节、让你挑章节并改名，然后生成带目录的 EPUB。

界面流程参考 Chrome 插件 **Web2Ebook**（抓取页面目录 → 预览/删减章节 → 生成带导航的电子书），
抓取内核参考 **DEV98918/novel_downloader**（通用目录/正文识别、结构启发式、多页拼接、限速重试、缓存）。
区别是：输出从 TXT 升级为 EPUB，并补了一层网页界面。

## 快速开始

需要 Python 3.10+。

```bash
cd webnovel-epub
pip install -r requirements.txt
python app.py
```

浏览器打开 **http://127.0.0.1:8765**。

四步走：

1. 粘贴目录页 URL，点「解析目录」
2. 在章节清单里勾选/改名（支持全选、反选、按序号区间、搜索）
3. 填书名/作者，选正文模式，点「生成 EPUB」
4. 下载生成的 `.epub`

生成的文件在 `output/` 目录，网页右下角也提供直接下载。

## 命令行

不想开浏览器也能用：

```bash
python cli.py --url https://example.com/book/1.html --dry-run
python cli.py --url https://example.com/book/1.html -o 我的书.epub --start 1 --end 100
python cli.py --url https://example.com/book/1.html --mode rich --workers 8 --cache-dir .cache
```

## 两种正文模式

| 模式 | 说明 | 适合 |
|---|---|---|
| 纯净文字（默认） | 只保留正文文字与段落，过滤广告/导航/网址，体积小 | 小说阅读 |
| 保留格式与图片 | 保留加粗、列表、表格、图片（图片下载后打包进 EPUB） | 图文手册、教程 |

## EPUB 结构

- EPUB3 导航文档 + EPUB2 NCX 双目录，兼容主流阅读器
- 文字封面页（书名 / 作者 / 来源）
- 中文字体回退链 + 两端对齐 + 首行缩进
- 稳定的标识符（基于来源 URL + 书名的 UUID5）
- 生成后自动做零依赖自检（zip 结构、mimetype、OPF、目录、图片引用）

## 站点兼容性

目录和正文识别不依赖写死的选择器，而是「常见容器模板 + 结构启发式」：

- 章节标题：支持「第X章 / 楔子 / 序章」和「Chapter 3 / Prologue」等中英文形式
- 正文定位：按文字量、块级段落数、链接密度打分
- 多页章节：只跟随页面真实的「下一页」链接或目录中显式列出的分页，**不按 URL 猜页码**
- 目录分页：可开启「抓取目录全部分页」

对 JS 动态渲染、需要登录、验证码或付费的内容无能为力——这是有意的边界，不是 bug。

### 遇到「人机验证 / CaptchaRequired / Just a moment...」

这说明站点启用了 Cloudflare 之类的反爬，工具拿到的是验证页而不是目录页。工具不会绕过验证码。

可行的做法：

1. 在浏览器里打开该站点，完成验证；
2. 从浏览器开发者工具（F12 → Network → 刷新页面 → 任选一个请求）复制该站点的 **Cookie** 和 **User-Agent**；
3. 粘到网页第一步的「高级选项」里再解析。Cookie 与 User-Agent 必须来自同一个浏览器，否则验证仍然无效。

命令行对应参数：`--cookie "cf_clearance=...; _cf_bm=..." --user-agent "Mozilla/5.0 ..."`。

如果验证仍然不通过，说明该站点的检测更严格（例如绑定了浏览器指纹），这种情况建议换站点或使用站点自带的导出功能。

## 合规与边界

- 默认遵守 `robots.txt`，同域请求限速（默认 0.5 秒），失败指数退避
- 不登录、不提交验证码、不绕过付费墙或 DRM
- 所有处理在本机完成，内容不上传到任何服务器
- 仅抓取你有权保存的公开内容，请尊重版权与站点条款，仅作个人离线阅读

## 测试

```bash
python -m unittest discover -s tests -v
```

推送到 `main` 或提 PR 时，GitHub Actions 会在 Python 3.10–3.13 四个版本上跑同一套测试；顶部徽章显示 `main` 分支最近一次结果。

用本地 mock 小说站覆盖：目录识别（中英标题）、章号解析、多页拼接、广告过滤、
纯文字/图文两种 EPUB 打包、Cookie/User-Agent 透传、robots 检查，
以及网页 API 全流程（解析→生成→轮询→下载）。

## 目录结构

```
webnovel-epub/
├── app.py                    Flask 网页服务
├── cli.py                    命令行入口
├── webnovel_epub/
│   ├── adapter.py            目录/正文识别、净化、元数据
│   ├── fetcher.py            限速、重试、缓存、robots、编码探测
│   ├── engine.py             编排：解析→抓取→生成
│   └── epub_builder.py       EPUB 打包与自检
├── templates/index.html      前端页面
├── static/                   样式与交互
├── output/                   生成的 EPUB
└── tests/                    本地 mock 站 + 端到端测试
```

## 版本记录

### v0.2（2026-12-02）

- 正文清洗：剔除重复章节标题、面包屑、分页标记，以及章末「相关小说」推荐位与封面；纯文字与图文模式一致。
- 目录解析：支持从 `data-*` 属性解出 Base64 编码的真实章节链接；分卷总结等无章号条目不再被误算成章节，按源码顺序排在相邻章之间。
- 测试：8 项离线用例，CI 在 Python 3.10–3.13 四个版本上运行。

## License

[MIT](LICENSE) © 2026 DEV98918

