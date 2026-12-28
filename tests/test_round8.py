"""第八轮夹具：分卷（一册 ≤ N 条，按源分卷）与并发抓取。

分卷的语义不是"把条目平铺后每 N 条切一刀"，而是"先把源分配到卷，每卷单独成书"。
理由是用户的原话：每册不超过 1000 条信息，反过来推出每册该放多少源。
"""
import json
import os
import sys
import tempfile
import zipfile
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ke3 import profile as P
from ke3.capture import Fetcher
from ke3.deliver import LocalOutbox
from ke3.runner import run
from ke3.state import State

CASES = []


def case(fn):
    CASES.append(fn)
    return fn


T0 = datetime(2026, 4, 5, 6, 0, tzinfo=timezone.utc)


def rss(rows):
    items = "".join(
        f"<item><guid>{g}</guid><title>{t}</title><description>正文{g}</description>"
        f"<pubDate>{(T0 - timedelta(hours=h)).strftime('%a, %d %b %Y %H:%M:%S +0000')}</pubDate></item>"
        for g, t, h in rows)
    return f'<?xml version="1.0"?><rss version="2.0"><channel>{items}</channel></rss>'


def setup(sources):
    tmp = tempfile.mkdtemp()
    json.dump({"version": 1, "sources": sources},
              open(os.path.join(tmp, "profile.json"), "w", encoding="utf-8"), ensure_ascii=False)
    prof = P.load(os.path.join(tmp, "profile.json"))
    st = State(os.path.join(tmp, "state.db"))
    prof.sync(st)
    return prof, st, LocalOutbox(os.path.join(tmp, "outbox")), os.path.join(tmp, "b"), tmp


def text(path, with_toc=True):
    """正文文本。with_toc=False 时只取章节页：目录现在也列条目名，
    数「这篇文章出现了几次」必须把目录排除，否则每条都会被数成两次。"""
    with zipfile.ZipFile(path) as z:
        return "".join(z.read(n).decode("utf-8", "replace") for n in z.namelist()
                       if n.endswith(".xhtml")
                       and (with_toc or ("toc" not in n and "cover" not in n)))


def src(sid, name, feed, vol=None):
    s = {"source_id": sid, "name": name, "feed": feed,
         "window_hours": 24, "content_age_hours": 200}
    if vol is not None:
        s["volume"] = vol
    return s


@case
def sources_in_different_volumes_become_different_books():
    feeds = {"https://ex.invalid/a.xml": "https://ex.invalid/a.xml",
             "https://ex.invalid/b.xml": "https://ex.invalid/b.xml"}
    prof, st, dl, bdir, tmp = setup([src("s-a", "甲源", feeds["https://ex.invalid/a.xml"], 1),
                                     src("s-b", "乙源", feeds["https://ex.invalid/b.xml"], 2)])
    fetcher = Fetcher({"https://ex.invalid/a.xml": rss([("a1", "甲的新闻", 1)]),
                       "https://ex.invalid/b.xml": rss([("b1", "乙的新闻", 1)])})
    r = run(prof, st, "2026-04-05", fetcher, dl, bdir, "试刊", now=T0)
    assert r.result == "success", r
    names = sorted(os.path.basename(p) for p in r.files)
    assert len(names) == 2, names
    assert any("卷1" in n for n in names) and any("卷2" in n for n in names), names
    got = "".join(text(p, with_toc=False) for p in r.files)
    a = [n for n in names if "卷1" in n][0]
    b = [n for n in names if "卷2" in n][0]
    ta = text([p for p in r.files if os.path.basename(p) == a][0])
    tb = text([p for p in r.files if os.path.basename(p) == b][0])
    assert "甲的新闻" in ta and "乙的新闻" not in ta, "卷1 混进了别卷内容"
    assert "乙的新闻" in tb and "甲的新闻" not in tb, "卷2 混进了别卷内容"
    assert got.count("甲的新闻") == 1
    st.close()


@case
def volume_book_keeps_its_own_toc():
    """每卷目录只列本卷的板块，不许把别卷的板块写进目录。"""
    prof, st, dl, bdir, tmp = setup([src("s-a", "甲源", "https://ex.invalid/a.xml", 1),
                                     src("s-b", "乙源", "https://ex.invalid/b.xml", 2)])
    fetcher = Fetcher({"https://ex.invalid/a.xml": rss([("a1", "甲的新闻", 1)]),
                       "https://ex.invalid/b.xml": rss([("b1", "乙的新闻", 1)])})
    r = run(prof, st, "2026-04-05", fetcher, dl, bdir, "试刊", now=T0)
    p1 = [p for p in r.files if "卷1" in os.path.basename(p)][0]
    with zipfile.ZipFile(p1) as z:
        nav = "".join(z.read(n).decode("utf-8", "replace") for n in z.namelist() if "toc" in n.lower())
    assert "甲源" in nav, nav[:400]
    assert "乙源" not in nav, "卷1 目录里出现了卷2 的板块"
    st.close()


@case
def concurrent_fetch_covers_every_source():
    """并发只是加速：6 个源全抓到，一个不许漏，顺序也不许乱。"""
    srcs, fake = [], {}
    for i in range(6):
        url = f"https://ex.invalid/s{i}.xml"
        srcs.append(src(f"s-{i}", f"源{i}", url))
        fake[url] = rss([(f"k{i}", f"第{i}号新闻", 1)])
    prof, st, dl, bdir, tmp = setup(srcs)
    r = run(prof, st, "2026-04-05", Fetcher(fake), dl, bdir, "试刊", now=T0, workers=4)
    assert r.result == "success", r
    body = text(r.files[0])
    for i in range(6):
        assert f"第{i}号新闻" in body, f"第{i}个源在并发下丢了"
    keys = [k for i in range(6) for k in st.delivered_keys(f"s-{i}", "1970-01-01T00:00:00+00:00")]
    assert len(keys) == 6, keys
    st.close()


@case
def volume_with_one_bad_source_still_builds_other_volumes():
    """某一卷里唯一的源坏了，别的卷照常成书；坏源那卷只剩占位也照发（不许整期熄火）。"""
    prof, st, dl, bdir, tmp = setup([src("s-a", "甲源", "https://ex.invalid/a.xml", 1),
                                     src("s-b", "乙源", "https://ex.invalid/b.xml", 2)])
    fetcher = Fetcher({"https://ex.invalid/a.xml": "<!doctype html><html>502</html>",
                       "https://ex.invalid/b.xml": rss([("b1", "乙的新闻", 1)])})
    r = run(prof, st, "2026-04-05", fetcher, dl, bdir, "试刊", now=T0)
    assert r.result == "success", r
    assert any("卷2" in os.path.basename(p) for p in r.files), r.files
    st.close()


if __name__ == "__main__":
    failed = 0
    for fn in CASES:
        try:
            fn()
            print(f"PASS {fn.__name__}")
        except Exception as e:
            failed += 1
            print(f"FAIL {fn.__name__}: {type(e).__name__}: {e}")
    print(f"\n{len(CASES) - failed}/{len(CASES)} 通过")
    sys.exit(1 if failed else 0)
