#!/usr/bin/env python3
"""把一份人工名单（名称 + 地址[ + 板块]）变成合法的 profile.json。

内核不认源名，源名只活在 profile 里；这个工具就是「名单 → profile」的那道门，
它不抓正文、不改内核，只做四件事：
  1. 生成合规 source_id（小写字母/数字/-/_，2–64 位），同 id 自动加序号
  2. 按规范化地址查重（契约 I3：同址 active 只能有一条）
  3. 可选 --check：真去 HEAD/GET 一遍，报 HTTP 状态与条目数，死的源当场标出来
  4. 与已有 profile 合并时，paused/dropped 行原样保留（A2：不删行）

名单格式（TSV，一行一源，`#` 开头是注释）：
    阮一峰的网络日志<TAB>https://www.ruanyifeng.com/blog/atom.xml<TAB>科技/博客
名称和地址必填，板块可省（省了就平铺）。

用法：
    python3 tools/import_sources.py 名单.tsv --out profile.json --check
    python3 tools/import_sources.py 名单.tsv --dry-run
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ke3.state import norm_feed  # noqa: E402

SLUG_OK = re.compile(r"[^a-z0-9]+")

# 常见二级后缀，取域名主体时要跳过
SECOND_LEVEL = {"com", "net", "org", "gov", "edu", "co", "ac", "or", "ne", "go"}


def slugify(text: str) -> str:
    s = SLUG_OK.sub("-", text.lower()).strip("-")
    return s or "src"


def id_from_url(url: str) -> str:
    m = re.match(r"https?://([^/?#]+)(.*)", url.strip())
    if not m:
        return "src"
    host = m.group(1).lower().removeprefix("www.")
    parts = host.split(".")
    if len(parts) >= 3 and parts[-2] in SECOND_LEVEL:
        host = ".".join(parts[-3:])
    tail = m.group(2).strip("/")
    tail = re.sub(r"\.(xml|rss|atom|json|feed)$", "", tail)
    raw = slugify(host + ("-" + tail if tail else ""))
    return raw[:64].strip("-") or "src"


def read_list(path: str) -> list[dict]:
    rows = []
    for ln, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        # 有 tab 就只按 tab 切：名字里带多个空格是常事（"NDTV News -   Topstories（…）"），
        # 按 2 个以上空格兜底会把名字劈开、把地址挤到错列。
        cols = ([c.strip() for c in line.split("\t")] if "\t" in line
                else [c.strip() for c in re.split(r"\s{3,}", line)])
        if len(cols) < 2:
            raise SystemExit(f"第 {ln} 行缺地址（名称<TAB>地址）：{line!r}")
        name, feed = cols[0], cols[1]
        group = cols[2] if len(cols) > 2 else ""
        rows.append({"name": name, "feed": feed, "group": group, "line": ln})
    return rows


def probe(url: str, timeout: int = 25) -> tuple[str, int]:
    req = urllib.request.Request(url, headers={"User-Agent": "ke3-import/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read(1024 * 500)
            code = r.status
    except urllib.error.HTTPError as e:
        return f"HTTP {e.code}", 0
    except Exception as e:  # 网络层失败
        return f"{type(e).__name__}", 0
    text = body.decode("utf-8", "replace")
    n = len(re.findall(r"<item[\s>]|<entry[\s>]", text))
    return f"HTTP {code}", n


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("list", help="名单 TSV")
    ap.add_argument("--out", default="profile.json")
    ap.add_argument("--merge", action="store_true", help="与已有 --out 合并（保留 paused/dropped 行）")
    ap.add_argument("--check", action="store_true", help="真去抓一遍，报状态与条目数")
    ap.add_argument("--dry-run", action="store_true", help="只打印，不写文件")
    ap.add_argument("--window-hours", type=int, default=720)
    ap.add_argument("--max-items", type=int, default=15)
    a = ap.parse_args()

    rows = read_list(a.list)
    if not rows:
        raise SystemExit("名单是空的")

    old_sources: list[dict] = []
    if a.merge and Path(a.out).exists():
        old = json.loads(Path(a.out).read_text(encoding="utf-8"))
        old_sources = old.get("sources", [])

    seen_id = {s["source_id"] for s in old_sources}
    seen_feed: dict[str, str] = {}
    for s in old_sources:
        if s.get("status", "active") == "active":
            seen_feed[norm_feed(s["feed"])] = s["source_id"]

    sources, report, bad = [], [], 0
    for r in rows:
        feed = r["feed"].strip()
        if not feed.startswith(("http://", "https://")):
            report.append((r["line"], r["name"], feed, "✗ 非 http(s)", "-"))
            bad += 1
            continue
        nf = norm_feed(feed)
        if nf in seen_feed:
            report.append((r["line"], r["name"], feed, f"✗ 同址重复 → {seen_feed[nf]}", "-"))
            bad += 1
            continue
        sid = id_from_url(feed)
        base, i = sid, 2
        while sid in seen_id:
            sid = f"{base[:60]}-{i}"
            i += 1
        seen_id.add(sid)
        seen_feed[nf] = sid

        if a.check:
            state, n = probe(feed)
            if not state.endswith("200") and "HTTP 200" not in state:
                bad += 1
                report.append((r["line"], r["name"], feed, f"✗ {state}", sid))
                continue
            if n == 0:
                report.append((r["line"], r["name"], feed, f"⚠ {state} 但 0 条", sid))
            else:
                report.append((r["line"], r["name"], feed, f"✓ {state} {n} 条", sid))
        else:
            report.append((r["line"], r["name"], feed, "· 未校验", sid))

        item = {"source_id": sid, "name": r["name"], "feed": feed,
                "status": "active", "window_hours": a.window_hours, "max_items": a.max_items}
        if r["group"]:
            item["group"] = r["group"]
        sources.append(item)

    w = max((len(str(x[1])) for x in report), default=8)
    print(f"{'行':>4}  {'名称':<{w}}  {'判定':<18} source_id   地址")
    for ln, name, feed, verdict, sid in report:
        print(f"{ln:>4}  {name:<{w}}  {verdict:<18} {sid:<12} {feed}")

    add = [s for s in sources]
    origin = [s for s in old_sources if s.get("status", "active") != "active"]
    out = {"version": 1,
           "defaults": {"window_hours": a.window_hours, "content_age_hours": 24},
           "sources": origin + [s for s in old_sources if s.get("status", "active") == "active"] + add}
    print(f"\n新增 {len(add)} 条，保留存量 active {sum(1 for s in old_sources if s.get('status','active')=='active')} 条，"
          f"存档行 {len(origin)} 条；判死/跳过 {bad} 条")

    if a.dry_run:
        return 0
    if not out["sources"]:
        raise SystemExit("结果里一条 active 源都没有，不写文件")
    Path(a.out).write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"已写 {a.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
