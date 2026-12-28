"""抓取层：不认识任何具体源，只认 profile 里给的地址。"""
from __future__ import annotations

import re
import urllib.request
import xml.etree.ElementTree as ET

from .state import norm_feed


class CaptureError(Exception):
    """抓取失败。显式报错，不许吞掉。"""


class EmptyFeedError(CaptureError):
    """抓到 0 条。按契约 B6：这就是失败，不许写成成功。"""


CONTENT_NS = "{http://purl.org/rss/1.0/modules/content/}encoded"

SUSPECT = (
    re.compile(r"onerror\s*=", re.I),
    re.compile(r"<script\b", re.I),
    re.compile(r"eval\s*\(\s*atob", re.I),
    re.compile(r"document\.cookie", re.I),
)


def redact(text: str, keep=()) -> str:
    """令牌脱敏：日志、runs.reason、文件名都不许出现令牌形态（B8 / I8）。

    keep 里放不当密的标识（源 id 之类）：脱敏只打真令牌，不许把台账里的
    source_id 打成 ***——诊断事故时看不出是哪个源，比不脱敏更难用。
    """
    t = str(text or "")
    # 先把要保留的标识换成占位符，脱敏后再放回
    keep = [k for k in dict.fromkeys(keep) if k and k in t]
    for i, k in enumerate(keep):
        t = t.replace(k, f"\x00KEEP{i}\x00")
    t = re.sub(r"(token|key|secret|passwd|password|auth)=([^&\s\"']+)", r"\1=***", t, flags=re.I)
    t = re.sub(r"\b[A-Za-z0-9_-]{24,}\b", "***", t)
    for i, k in enumerate(keep):
        t = t.replace(f"\x00KEEP{i}\x00", k)
    return t


class Fetcher:
    """真实走 http；夹具用内存响应替代，profile 里仍然只写 http(s)。"""

    def __init__(self, fake: dict[str, str] | None = None, timeout: float = 20.0):
        self.fake = fake or {}
        self.timeout = timeout

    def get(self, url: str) -> str:
        for k, v in self.fake.items():
            if url == k or url.startswith(k):
                return v
        req = urllib.request.Request(url, headers={"User-Agent": "ke3/0.1"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return r.read().decode("utf-8", "replace")
        except Exception as e:
            raise CaptureError(f"抓取失败 {redact(url)}：{redact(e)}") from e


def _text(el) -> str:
    return "".join(el.itertext()).strip() if el is not None else ""


def strip_images(html: str) -> tuple[str, int]:
    """全源无图（B2）：<img> 换成「［图］」，返回剥掉的数量。"""
    if not html:
        return "", 0
    n = len(re.findall(r"<img\b[^>]*>", html, flags=re.I))
    out = re.sub(r"<img\b[^>]*>", "［图］", html, flags=re.I)
    return out, n


def degrade_media(html: str) -> str:
    """视频/音频/卡片只留链接（B3），不下载、不嵌入。"""
    def _to_link(m):
        tag = m.group(0)
        src = re.search(r'''(?:src|href)\s*=\s*["']([^"']+)["']''', tag, re.I)
        return f'［视频/媒体链接：{src.group(1)}］' if src else "［媒体］"
    return re.sub(r"<(iframe|video|audio|embed)\b[^>]*>.*?</\1>|<(iframe|video|audio|embed)\b[^>]*/?>",
                  _to_link, html or "", flags=re.I | re.S)


def is_suspicious(item: dict) -> bool:
    """疑似注入条目整条拦掉（B7）。必须看**原始正文**：先剥 <img> 会把 onerror 一起吞掉。"""
    blob = (item.get("title") or "") + (item.get("raw_body") or item.get("body") or "")
    return any(p.search(blob) for p in SUSPECT)


def item_key(item: dict) -> str:
    """guid → 规范化 URL → 标题+日期水印。规范化只用于对账，不改实际地址。"""
    if item.get("guid"):
        return "g:" + item["guid"].strip()
    if item.get("link"):
        return "u:" + norm_feed(item["link"])
    stamp = (item.get("published") or "")[:10]
    return "t:" + (item.get("title") or "")[:80] + "@" + stamp


def parse_feed(xml: str) -> list[dict]:
    """极简 RSS2 / Atom 解析，够内核用，不追求全兼容。"""
    try:
        root = ET.fromstring(xml.encode("utf-8") if isinstance(xml, str) else xml)
    except ET.ParseError as e:
        raise CaptureError(f"feed 不是合法 XML：{e}") from e

    items: list[dict] = []
    ns = {"a": "http://www.w3.org/2005/Atom"}
    if root.tag.endswith("feed"):  # Atom
        for e in root.findall("a:entry", ns):
            link_el = e.find("a:link", ns)
            body = _text(e.find("a:content", ns)) or _text(e.find("a:summary", ns))
            raw_body = body
            body, nimg = strip_images(body)
            items.append({
                "guid": _text(e.find("a:id", ns)),
                "title": _text(e.find("a:title", ns)),
                "link": (_text(link_el) or (link_el.get("href") if link_el is not None else "")),
                "body": degrade_media(body),
                "raw_body": raw_body,
                "images": nimg,
                "published": _text(e.find("a:updated", ns)),
            })
    else:
        for e in root.iter("item"):
            # 带 xmlns:content 的标准 RSS，标签在 ElementTree 里是 {ns}encoded，
            # 用裸 "content:encoded" 永远取不到 —— 正文会退化成三字摘要。
            full = _text(e.find(CONTENT_NS))
            if not full:
                full = _text(e.find("content:encoded"))
            summ = _text(e.find("description"))
            body = full if len(full) >= len(summ) else summ
            body_src = "content" if body is full and full else "description"
            raw_body = body
            body, nimg = strip_images(body)
            items.append({
                "guid": _text(e.find("guid")),
                "title": _text(e.find("title")),
                "link": _text(e.find("link")),
                "body": degrade_media(body),
                "body_src": body_src,
                "raw_body": raw_body,
                "images": nimg,
                "published": _text(e.find("pubDate")),
            })
    return [i for i in items if i["title"] or i["body"]]


THREAD_VARIANTS = ("forum", "bbs", "thread")   # 论坛/贴吧类：按"帖"去重，不按楼层


def thread_of(item: dict) -> str:
    """帖子的根地址：同一帖的所有楼层（含 #c123 这种锚点）归到一条。"""
    base = (item.get("link") or item.get("guid") or "").split("#")[0].strip()
    return base.rstrip("/")


def capture(source: dict, fetcher: Fetcher) -> dict:
    """返回 {"items": [...], "blocked": [...], "drop_reason": 0 条时的原因}。"""
    raw = fetcher.get(source["feed"])
    parsed = parse_feed(raw)
    blocked = [i for i in parsed if is_suspicious(i)]
    items = [i for i in parsed if not is_suspicious(i)]
    is_thread = str(source.get("variant", "")).lower() in THREAD_VARIANTS
    for i in items:
        i["source_id"] = source["source_id"]
        if is_thread:
            # 楼层模型：一帖只覆盖一次，首次把当时已有的楼层全带上；之后这就是"旧帖"，不再追
            i["thread"] = thread_of(i)
            i["item_key"] = f'{i["thread"]}::{item_key(i)}'
            i["is_thread"] = True
        else:
            i["item_key"] = item_key(i)
    # 0 条**不是**失败：用户要求"当天无新增的源也要出现在简报里"
    # 只有抓取异常/解析失败才是失败（见 Fetcher.get 与 parse_feed）
    return {"items": items, "blocked": blocked, "empty": not items}
