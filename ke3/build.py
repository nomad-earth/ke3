"""装配层：把去重后的条目装成一期 EPUB。不认识源名，只吃 profile + items。"""
from __future__ import annotations

import html
import os
import re
import zipfile
from pathlib import Path

from . import cover as cover_mod

CJK = re.compile(r"[\u4e00-\u9fff]")


class BuildError(Exception):
    """装配失败。"""


def detect_language(*texts: str) -> str:
    """按本册正文判定语言标记（C5），不统一硬写。"""
    s = "".join(texts or [])
    cjk = len(CJK.findall(s))
    latin = len(re.findall(r"[A-Za-z]", s))
    if cjk == 0 and latin == 0:
        return "zh"
    return "zh" if cjk >= latin * 0.3 else "en"


def _clean_body(s: str) -> str:
    """再兜一层：任何 <img> 都不许进书（B2 / I5）。"""
    s = re.sub(r"<img\b[^>]*>", "［图］", s or "", flags=re.I)
    s = re.sub(r"<(script|style)\b.*?</\1>", "", s, flags=re.I | re.S)
    s = re.sub(r"<br\s*/?>", "\n", s, flags=re.I)
    s = re.sub(r"</p\s*>", "\n", s, flags=re.I)
    s = re.sub(r"<[^>]+>", "", s)
    return html.escape(s.strip())


def _dedupe_names(sections: list[dict]) -> None:
    """两个板块同名（旧版 769/772 那种）→ 标题后面加域名，至少人能分清是谁的。"""
    from collections import Counter
    cnt = Counter(s["name"] for s in sections)
    for s in sections:
        if cnt[s["name"]] > 1 and s.get("domain"):
            s["name"] = f'{s["name"]}（{s["domain"]}）'
            if s.get("full"):
                s["full"] = f'{s["full"]}（{s["domain"]}）'


def _title(item_title: str, name: str, name_en: str) -> str:
    """C1 双语 + C6 英文标题附中文译文：形如「English（中文）」。"""
    t = (item_title or "").strip() or "（无标题）"
    if name_en and name and name_en in t and name not in t:
        t = f"{t}（{name}）"
    return t


def _chapter(section: dict, sec_id: str) -> str:
    rows = []
    for i, it in enumerate(section["items"], 1):
        # 每条给一个锚点：目录要能直接跳到第 37 条，不能只跳到板块开头
        rows.append(f'<h3 id="a{i}">{_title(it["title"], section["name"], section.get("name_en", ""))}</h3>'
                    f'<p>{_clean_body(it["body"] or "")}</p>'
                    f'<p class="src">来源：{html.escape(section["name"])}</p>')
    head = f'<p class="back"><a href="toc.xhtml#{sec_id}">返回目录</a></p>'
    return (f'<?xml version="1.0" encoding="utf-8"?>\n'
            f'<html xmlns="http://www.w3.org/1999/xhtml"><head><title>'
            f'{html.escape(section["name"])}</title></head><body>'
            f'<h2 id="{sec_id}-top">{html.escape(section.get("full", section["name"]))}</h2>{head}'
            + "\n".join(rows) + head + "</body></html>")


def pack_volumes(sections: list[dict], cap: int | None) -> list[list[dict]]:
    """按条数切册（C7/G1）。规则：
    1. 板块尽量整块进同一册，不做"半块在这册半块在那册"；
    2. 单块本身超容量才切，续块标题加「（续 N）」，内容一条不许丢；
    3. cap 为空 = 不分册（一期一册）。"""
    total = sum(len(s["items"]) for s in sections)
    if not cap or total <= cap:
        return [sections]
    vols: list[list[dict]] = []
    cur: list[dict] = []
    cur_n = 0
    for sec in sections:
        items = sec["items"]
        if cur_n and cur_n + len(items) > cap:
            vols.append(cur); cur, cur_n = [], 0
        if len(items) <= cap:
            cur.append(sec); cur_n += len(items)
            if cur_n >= cap:
                vols.append(cur); cur, cur_n = [], 0
            continue
        for i in range(0, len(items), cap):
            part = dict(sec)
            part["items"] = items[i:i + cap]
            if i:
                part["name"] = f'{sec["name"]}（续 {i // cap + 1}）'
                part["full"] = f'{sec.get("full", sec["name"])}（续 {i // cap + 1}）'
            if cur_n and cur_n + len(part["items"]) > cap:
                vols.append(cur); cur, cur_n = [], 0
            cur.append(part); cur_n += len(part["items"])
            if cur_n >= cap:
                vols.append(cur); cur, cur_n = [], 0
    if cur:
        vols.append(cur)
    # 收尾合册：相邻两册加起来还装得下就并成一册，避免切出一堆薄册
    merged: list[list[dict]] = []
    for v in vols:
        n = sum(len(s["items"]) for s in v)
        if merged and sum(len(s["items"]) for s in merged[-1]) + n <= cap:
            merged[-1].extend(v)
        else:
            merged.append(v)
    return [v for v in merged if sum(len(s["items"]) for s in v) > 0]


def build_books(issue_id: str, book_name: str, sections: list[dict], out_dir: str | Path,
                items_per_volume: int | None = None,
                volume_no: int | None = None, volume_total: int | None = None) -> list[Path]:
    """一期 = 一册或多册。sections 里的 name 来自 profile，core 不预置任何名字。
    每册独立：独立 language（按本册正文判）、独立书号、独立完整目录。

    volume_no/volume_total 只在「上层已经按卷把源切好、每卷各调一次」时需要：
    这种调法下本函数每次只看到一册，算不出自己在整期里是第几册，封面就会五本全写 01。
    """
    if not sections:
        raise BuildError("没有任何板块可装，拒绝出一本空书")
    _dedupe_names(sections)
    vols = pack_volumes(sections, items_per_volume)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    # 命名序号在所有册之间连续，且不许撞已有文件
    seq = 1
    paths: list[Path] = []
    for vi, secs in enumerate(vols, 1):
        while True:
            tag = "" if len(vols) == 1 else f"_{vi}"
            path = out / f"{issue_id}_{book_name}{tag}_{seq}.epub"
            if not path.exists():
                break
            seq += 1
        _write_volume(issue_id, book_name, secs, path,
                      volume_no or vi, volume_total or len(vols), vi, len(vols))
        paths.append(path)
        seq += 1
    return paths


def _write_volume(issue_id: str, book_name: str, sections: list[dict],
                  path: Path, vol_no: int, vol_total: int,
                  part: int = 1, parts: int = 1) -> None:
    """写单册。

    part/parts：一卷自身超容量被判成几本（一个板块过千条时会发生）。
    这种情况下书名要能分开——否则书架上两本同名同封面，根本认不出哪本是续。
    """
    lang = detect_language(*[i["title"] + i["body"] for s in sections for i in s["items"]])
    title = f"{book_name} {issue_id}"
    if vol_total > 1:
        title += f"（第 {vol_no}/{vol_total} 册"
        title += f"·续 {part}）" if parts > 1 else "）"

    # 封面：图里只有刊名/期号/卷次/条数，不放任何源名（内核本来也不认识源）
    cover_png = None
    if os.environ.get("KE3_COVER", "1") != "0":
        cover_png = cover_mod.render(book_name, issue_id, vol_no, vol_total,
                                     part=part, parts=parts,
                                     items=sum(len(sec["items"]) for sec in sections),
                                     sections=len(sections), footer=book_name)

    files: list[tuple[str, str]] = []
    rows: dict[str, list[str]] = {}          # C3 父子层级：父板块一条，子板块嵌在它下面
    order: list[str] = []
    spine = []
    for idx, sec in enumerate(sections, 1):
        sec_id = f"sec-{idx}"
        files.append((f"OEBPS/{sec_id}.xhtml", _chapter(sec, sec_id)))
        # C1 双语目录行；C2 这一行自带锚点，章内返回目录必须落到这一行
        label = html.escape(sec["name"])
        if sec.get("name_en"):
            label += f'<span class="en"> / {html.escape(sec["name_en"])}</span>'
        parent = sec.get("parent") or ""
        if parent not in rows:
            rows[parent] = []
            order.append(parent)
        # 板块下面挂它自己的每一条：只列板块名的话，一本 900 条的书目录只有 80 行，
        # 想找某篇只能一页页翻。
        arts = []
        for i, it in enumerate(sec["items"], 1):
            t = _title(it["title"], sec["name"], sec.get("name_en", ""))
            t = t if len(t) <= 60 else t[:60] + "…"
            arts.append(f'<li><a href="{sec_id}.xhtml#a{i}">{html.escape(t)}</a></li>')
        rows[parent].append(
            f'<li id="{sec_id}"><a href="{sec_id}.xhtml">{label}</a>'
            + (f'<ol>{"".join(arts)}</ol>' if arts else "")
            + "</li>")
        spine.append(sec_id)

    nav_rows = []
    for parent in order:
        if not parent:
            nav_rows.extend(rows[parent])
            continue
        # 父板块自己可能也是一条（同名字段为空则表示纯容器）
        kids = rows[parent]
        nav_rows.append(f'<li id="grp-{len(nav_rows)}"><span>{html.escape(parent)}</span>'
                        f'<ol>{"".join(kids)}</ol></li>')

    nav = ('<?xml version="1.0" encoding="utf-8"?>\n'
           '<html xmlns="http://www.w3.org/1999/xhtml" '
           'xmlns:epub="http://www.idpf.org/2007/ops"><head><title>目录</title></head><body>'
           '<nav epub:type="toc"><h1>目录</h1><ol>' + "".join(nav_rows) + "</ol></nav></body></html>")

    # NCX 也要带条目层级：Kindle 的「前往 > 目录」读的是它，只写板块的话
    # 设备上依然只能看到 80 个位置。
    ncx_parts, po = [], 0
    for idx, sec in enumerate(sections, 1):
        po += 1
        kids = []
        for i, it in enumerate(sec["items"], 1):
            po += 1
            t = _title(it["title"], sec["name"], sec.get("name_en", ""))
            t = t if len(t) <= 60 else t[:60] + "…"
            kids.append(
                f'<navPoint id="np{idx}_{i}" playOrder="{po}"><navLabel><text>{html.escape(t)}</text>'
                f'</navLabel><content src="sec-{idx}.xhtml#a{i}"/></navPoint>')
        ncx_parts.append(
            f'<navPoint id="np{idx}" playOrder="{idx}"><navLabel><text>{html.escape(sec["name"])}</text>'
            f'</navLabel><content src="sec-{idx}.xhtml"/>' + "".join(kids) + "</navPoint>")
    ncx_nav = "".join(ncx_parts)

    manifest = "".join(f'<item id="{sid}" href="{sid}.xhtml" media-type="application/xhtml+xml"/>'
                       for sid in spine)
    cover_manifest, cover_meta, cover_spine, guide = "", "", "", ""
    if cover_png:
        cover_manifest = ('<item id="cover-img" href="cover.png" media-type="image/png" '
                          'properties="cover-image"/>'
                          '<item id="cover" href="cover.xhtml" media-type="application/xhtml+xml"/>')
        cover_meta = '<meta name="cover" content="cover-img"/>'
        cover_spine = '<itemref idref="cover"/>'
        guide = '<guide><reference type="cover" title="Cover" href="cover.xhtml"/></guide>'

    opf = ('<?xml version="1.0" encoding="utf-8"?>\n'
           '<package xmlns="http://www.idpf.org/2007/opf" version="2.0" unique-identifier="bookid">'
           '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
           f'<dc:title>{html.escape(title)}</dc:title>'
           f'<dc:language>{lang}</dc:language>'
           f'<dc:identifier id="bookid">ke3-{html.escape(issue_id)}-{html.escape(book_name)}-v{vol_no}</dc:identifier>'
           '<dc:creator>ke3</dc:creator>' + cover_meta + '</metadata>'
           '<manifest><item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>'
           '<item id="toc" href="toc.xhtml" media-type="application/xhtml+xml"/>'
           + cover_manifest + manifest +
           f'</manifest><spine toc="ncx">' + cover_spine + '<itemref idref="toc"/>'
           + "".join(f'<itemref idref="{s}"/>' for s in spine) + "</spine>" + guide + "</package>")
    if cover_png:
        files.insert(0, ("OEBPS/cover.xhtml",
                         '<?xml version="1.0" encoding="utf-8"?>\n'
                         '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>封面</title>'
                         '<style>html,body{margin:0;padding:0;height:100%}'
                         'img{width:100%;height:100%;object-fit:contain}</style></head>'
                         '<body><img src="cover.png" alt="封面"/></body></html>'))

    ncx = ('<?xml version="1.0" encoding="utf-8"?>\n'
           '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">'
           f'<head><meta name="dtb:uid" content="ke3-{html.escape(issue_id)}"/></head>'
           f'<docTitle><text>{html.escape(title)}</text></docTitle>'
           f'<navMap>{ncx_nav}</navMap></ncx>')

    container = ('<?xml version="1.0" encoding="utf-8"?>\n'
                 '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                 '<rootfiles><rootfile full-path="OEBPS/content.opf" '
                 'media-type="application/oebps-package+xml"/></rootfiles></container>')

    with zipfile.ZipFile(path, "w") as z:
        z.writestr(zipfile.ZipInfo("mimetype"), "application/epub+zip", zipfile.ZIP_STORED)
        z.writestr("META-INF/container.xml", container)
        z.writestr("OEBPS/content.opf", opf)
        z.writestr("OEBPS/toc.ncx", ncx)
        z.writestr("OEBPS/toc.xhtml", nav)
        if cover_png:
            z.writestr("OEBPS/cover.png", cover_png)
        for name, content in files:
            z.writestr(name, content)


def build_epub(issue_id: str, book_name: str, sections: list[dict], out_dir: str | Path,
               items_per_volume: int | None = None) -> list[Path]:
    """历史入口，语义等同 build_books，返回册列表。"""
    return build_books(issue_id, book_name, sections, out_dir, items_per_volume)
