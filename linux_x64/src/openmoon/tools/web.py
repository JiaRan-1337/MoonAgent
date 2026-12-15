"""Web tools: fetch a URL and optional DuckDuckGo search."""

from __future__ import annotations

import html
import re
import urllib.parse
import urllib.request

from .base import Tool, ToolContext, ToolError, ToolResult

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/122.0 Safari/537.36"
)
MAX_BODY = 30_000


def _strip_html(raw: str) -> str:
    raw = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", raw)
    raw = re.sub(r"(?is)<br\s*/?>", "\n", raw)
    raw = re.sub(r"(?is)</(p|div|li|h[1-6]|tr)>", "\n", raw)
    raw = re.sub(r"(?s)<[^>]+>", " ", raw)
    text = html.unescape(raw)
    text = re.sub(r"[ \t\u00a0]+", " ", text)
    text = re.sub(r"\n\s*\n\s*\n+", "\n\n", text)
    return text.strip()


def fetch_url(ctx: ToolContext, url: str, raw_html: bool = False) -> ToolResult:
    """Fetch a URL and return readable text (or raw HTML)."""
    if not re.match(r"^https?://", url, re.IGNORECASE):
        raise ToolError("仅支持 http/https URL")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            charset = resp.headers.get_content_charset() or "utf-8"
            body = resp.read(2_000_000).decode(charset, errors="replace")
            status = resp.status
            ctype = resp.headers.get_content_type()
    except Exception as exc:  # noqa: BLE001
        raise ToolError(f"请求失败: {exc}") from exc

    text = body if raw_html else (
        _strip_html(body) if "html" in ctype else body
    )
    if len(text) > MAX_BODY:
        text = text[:MAX_BODY] + f"\n\n... [内容已截断，原始长度 {len(text)}]"
    return ToolResult(f"[HTTP {status}] {url}\n\n{text}")


def web_search(ctx: ToolContext, query: str, max_results: int = 5) -> ToolResult:
    """搜索互联网。

    顺序：bing RSS（国内可达，最稳）→ ddgs → duckduckgo HTML。
    任一成功即返回；全失败才报错。
    """
    max_results = max(1, min(int(max_results), 10))
    errors: list[str] = []

    # 1) Bing RSS，国内直连可用，最优先。
    try:
        return _bing_rss_search(query, max_results)
    except Exception as exc:  # noqa: BLE001
        errors.append(f"bing: {exc}")

    # 2) ddgs 包（若安装且能出网）
    try:
        from ddgs import DDGS  # type: ignore

        with DDGS() as ddgs:
            hits = list(ddgs.text(query, max_results=max_results))
        if hits:
            lines = []
            for i, h in enumerate(hits, 1):
                lines.append(
                    f"{i}. {h.get('title', '')}\n"
                    f"   {h.get('href', '')}\n   {h.get('body', '')}"
                )
            return ToolResult("\n\n".join(lines))
    except ImportError:
        pass
    except Exception as exc:  # noqa: BLE001
        errors.append(f"ddgs: {exc}")

    # 3) DuckDuckGo HTML 兜底
    try:
        return _ddg_html_search(ctx, query, max_results)
    except Exception as exc:  # noqa: BLE001
        errors.append(f"ddg-html: {exc}")

    raise ToolError("搜索失败（所有通道均不可用）：" + " / ".join(errors))


def _bing_rss_search(query: str, max_results: int) -> ToolResult:
    """用 Bing 的 RSS 接口搜索——国内可直连，返回纯 XML。"""
    params = {"q": query, "format": "rss", "count": str(max_results)}
    url = "https://www.bing.com/search?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/rss+xml, application/xml, text/xml",
        },
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        xml = resp.read().decode("utf-8", errors="replace")

    items = re.findall(r"(?is)<item>(.*?)</item>", xml)
    if not items:
        return ToolResult(f"没有找到与 “{query}” 相关的结果")

    def _tag(block: str, name: str) -> str:
        m = re.search(rf"(?is)<{name}[^>]*>(.*?)</{name}>", block)
        if not m:
            return ""
        return _strip_html(html.unescape(m.group(1)))

    lines: list[str] = []
    for i, block in enumerate(items[:max_results], 1):
        title = _tag(block, "title")
        link = _tag(block, "link")
        desc = _tag(block, "description")
        lines.append(f"{i}. {title}\n   {link}\n   {desc}")
    return ToolResult("\n\n".join(lines))


def _ddg_html_search(ctx: ToolContext, query: str, max_results: int) -> ToolResult:
    url = "https://html.duckduckgo.com/html/?" + urllib.parse.urlencode({"q": query})
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            page = resp.read().decode("utf-8", errors="replace")
    except Exception as exc:  # noqa: BLE001
        raise ToolError(f"搜索请求失败: {exc}") from exc

    results: list[str] = []
    for m in re.finditer(
        r'<a[^>]*class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', page, re.S
    ):
        href, title = m.group(1), _strip_html(m.group(2))
        if href.startswith("//duckduckgo.com/l/?uddg="):
            qs = urllib.parse.parse_qs(urllib.parse.urlparse("https:" + href).query)
            href = urllib.parse.unquote(qs.get("uddg", [href])[0])
        results.append((title, href))
        if len(results) >= max_results:
            break
    if not results:
        return ToolResult(f"没有找到与 “{query}” 相关的结果")
    lines = [f"{i}. {t}\n   {u}" for i, (t, u) in enumerate(results, 1)]
    return ToolResult("\n\n".join(lines))


def build_web_tools() -> list[Tool]:
    return [
        Tool(
            name="fetch_url",
            description="抓取指定 URL 的内容并转换为可读文本，用于查阅文档或网页。",
            parameters={
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "完整 URL (http/https)"},
                    "raw_html": {"type": "boolean", "description": "是否返回原始 HTML"},
                },
                "required": ["url"],
            },
            handler=fetch_url,
            aliases=["fetch", "web_fetch", "get_url"],
        ),
        Tool(
            name="web_search",
            description="互联网搜索，返回标题、链接和摘要。用于查找最新信息。",
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "搜索关键词"},
                    "max_results": {
                        "type": "integer",
                        "description": "返回结果数量 1-10，默认 5",
                    },
                },
                "required": ["query"],
            },
            handler=web_search,
            aliases=["search", "search_web"],
        ),
    ]
