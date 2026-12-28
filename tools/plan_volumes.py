#!/usr/bin/env python3
"""按「每册不超过 N 条信息」反推分卷：先量出每个源一期能出多少条，再把源分到各卷。

为什么按源分卷、而不是把条目平铺后每 N 条切一刀：
  条数切刀会把同一个源劈到两卷，读者在卷 1 看到半截、卷 2 再看到半截，
  而按源分卷则每卷自成一套完整的板块结论——这也正是「反推每册该有多少源」的意思。

用法：
    python3 tools/plan_volumes.py 名单.tsv --out profile.json --per-volume 1000 --workers 12
    python3 tools/plan_volumes.py 名单.tsv --dry-run        # 只量不写
"""
from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ke3.capture import Fetcher, capture  # noqa: E402
from ke3.runner import _parse_pub  # noqa: E402
from ke3.state import norm_feed  # noqa: E402
from import_sources import id_from_url  # noqa: E402


def read_list(path: str) -> list[dict]:
    import re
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
            continue
        rows.append({"name": cols[0], "feed": cols[1],
                     "group": cols[2] if len(cols) > 2 else "", "line": ln})
    return rows


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("list")
    ap.add_argument("--out", default="profile.json")
    ap.add_argument("--per-volume", type=int, default=1000, help="每册条数上限（按实测产出反推源数）")
    ap.add_argument("--per-source", type=int, default=0,
                    help="单源一期条数上限（0 = 不限，按 24 小时实有）")
    ap.add_argument("--workers", type=int, default=12)
    ap.add_argument("--window-hours", type=int, default=720)
    ap.add_argument("--age-hours", type=int, default=24)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    rows = read_list(a.list)
    if not rows:
        raise SystemExit("名单是空的")
    now = datetime.now(timezone.utc)
    fetcher = Fetcher()

    def measure(r):
        src = {"source_id": id_from_url(r["feed"]), "name": r["name"], "feed": r["feed"],
               "window_hours": a.window_hours, "content_age_hours": a.age_hours,
               "max_items": a.per_source or None}
        try:
            got = capture(src, fetcher)
        except Exception as e:
            return r, 0, f"{type(e).__name__}: {str(e)[:60]}"
        cutoff = now - timedelta(hours=a.age_hours)
        keep = 0
        for it in got["items"]:
            pub = _parse_pub(it.get("published", ""))
            if pub is not None and pub < cutoff:
                continue
            keep += 1
        if a.per_source:
            keep = min(keep, a.per_source)
        return r, keep, None if keep else ("0 条" if not got["items"] else "全在时间窗外")

    with ThreadPoolExecutor(max_workers=a.workers) as ex:
        measured = list(ex.map(measure, rows))

    live = [m for m in measured if m[2] is None]
    dead = [m for m in measured if m[2] is not None and m[1] == 0]
    total = sum(m[1] for m in live)
    print(f"量完 {len(measured)} 个源：有产出 {len(live)} 个，合计 {total} 条/期；"
          f"无产出或抓不到 {len(dead)} 个")
    if dead:
        for r, n, why in dead[:15]:
            print(f"  ✗ {r['name']}  {r['feed']}  → {why}")
        if len(dead) > 15:
            print(f"  … 另有 {len(dead) - 15} 个")

    # 分卷：按名单原顺序装卷，装到超过上限就开下一卷（源不劈卷）
    vols: list[list] = [[]]
    counts: list[int] = [0]
    seen = set()
    for r, n, why in live:
        nf = norm_feed(r["feed"])
        if nf in seen:
            continue
        seen.add(nf)
        if counts[-1] and counts[-1] + n > a.per_volume:
            vols.append([])
            counts.append(0)
        vols[-1].append((r, n))
        counts[-1] += n

    print(f"\n分卷方案（每册 ≤ {a.per_volume} 条）：")
    for i, (v, c) in enumerate(zip(vols, counts), 1):
        print(f"  卷 {i}：{len(v)} 个源，预计 {c} 条")
    print(f"  合计 {len(vols)} 卷 / {len(live)} 个源 / {total} 条")

    if a.dry_run:
        return 0

    sources, used = [], set()
    for vi, vol in enumerate(vols, 1):
        for r, n in vol:
            sid = id_from_url(r["feed"])
            base, k = sid, 2
            while sid in used:
                sid = f"{base[:60]}-{k}"
                k += 1
            used.add(sid)
            item = {"source_id": sid, "name": r["name"], "feed": r["feed"],
                    "status": "active", "volume": vi,
                    "window_hours": a.window_hours, "content_age_hours": a.age_hours}
            if a.per_source:
                item["max_items"] = a.per_source
            if r["group"]:
                item["group"] = r["group"]
            sources.append(item)
    # 抓不到的源留在 profile 里但标 paused：不删行（A2），也不每天白等 20 秒
    for r, n, why in dead:
        sid = id_from_url(r["feed"])
        base, k = sid, 2
        while sid in used:
            sid = f"{base[:60]}-{k}"
            k += 1
        used.add(sid)
        item = {"source_id": sid, "name": r["name"], "feed": r["feed"],
                "status": "paused", "volume": len(vols),
                "window_hours": a.window_hours, "content_age_hours": a.age_hours,
                "note": f"探活失败：{why}"[:120]}
        sources.append(item)

    out = {"version": 1,
           "defaults": {"window_hours": a.window_hours, "content_age_hours": a.age_hours},
           "sources": sources}
    Path(a.out).write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"\n已写 {a.out}：active {len(live)} 条（{len(vols)} 卷），paused {len(dead)} 条")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
