"""第五轮夹具：论坛楼层模型（旧帖不追）、重名板块加域名区分。"""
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


NOW = datetime(2026, 4, 1, 6, 0, tzinfo=timezone.utc)


def feed(rows, host="https://bbs.invalid", base=NOW):
    items = "".join(
        f'<item><guid>{g}</guid><title>{t}</title><link>{host}/{p}</link>'
        f'<description>正文{g}</description>'
        f'<pubDate>{(base - timedelta(minutes=k)).strftime("%a, %d %b %Y %H:%M:%S +0000")}</pubDate></item>'
        for g, t, p, k in rows)
    return f'<?xml version="1.0"?><rss version="2.0"><channel>{items}</channel></rss>'


def setup(feeds, sources):
    tmp = tempfile.mkdtemp()
    p = os.path.join(tmp, "profile.json")
    json.dump({"version": 1, "sources": sources}, open(p, "w", encoding="utf-8"), ensure_ascii=False)
    prof = P.load(p)
    st = State(os.path.join(tmp, "state.db"))
    prof.sync(st)
    return prof, st, LocalOutbox(os.path.join(tmp, "outbox")), os.path.join(tmp, "b"), tmp


def text(path):
    with zipfile.ZipFile(path) as z:
        return "".join(z.read(n).decode("utf-8", "replace") for n in z.namelist() if n.endswith(".xhtml"))


@case
def old_thread_is_never_tracked_again():
    """帖一：首轮把当时已有的楼层全带上；下一轮这个帖的新楼层不许再进书。"""
    src = [{"source_id": "s-f", "name": "论坛板", "feed": "https://bbs.invalid/feed.xml",
            "variant": "forum"}]
    day1 = {"https://bbs.invalid/feed.xml": feed([
        ("g1", "帖一楼主", "t/1", 0), ("g2", "帖一 2 楼", "t/1#c2", 1),
        ("g3", "帖二楼主", "t/2", 2)])}
    prof, st, dl, bdir, tmp = setup(day1, src)
    r1 = run(prof, st, "2026-04-01", Fetcher(day1), dl, bdir, "试刊", now=NOW)
    assert r1.result == "success", r1
    t1 = text(r1.files[0])
    assert "帖一楼主" in t1 and "帖一 2 楼" in t1 and "帖二楼主" in t1

    day2 = {"https://bbs.invalid/feed.xml": feed([
        ("g9", "帖一 9 楼新回复", "t/1#c9", 0), ("g10", "帖三楼主", "t/3", 1)],
        base=NOW + timedelta(days=1))}
    r2 = run(prof, st, "2026-04-02", Fetcher(day2), dl, bdir, "试刊", now=NOW + timedelta(days=1))
    assert r2.result == "success", r2
    t2 = text(r2.files[0])
    assert "帖三楼主" in t2, "新帖必须进书"
    assert "帖一 9 楼新回复" not in t2, "旧帖的新楼层不该追"
    assert "旧帖不再追踪" in r2.reason, r2.reason
    st.close()


@case
def duplicate_section_names_get_domain():
    """两个源同名（旧版 769/772）：标题后加域名，不许两行一模一样分不清。"""
    f = {"https://a.invalid/x.xml": feed([("a1", "甲的稿", "1", 0)], "https://a.invalid"),
         "https://b.invalid/y.xml": feed([("b1", "乙的稿", "2", 0)], "https://b.invalid")}
    src = [{"source_id": "s-a", "name": "小众软件", "feed": "https://a.invalid/x.xml"},
           {"source_id": "s-b", "name": "小众软件", "feed": "https://b.invalid/y.xml"}]
    prof, st, dl, bdir, tmp = setup(f, src)
    r = run(prof, st, "2026-04-01", Fetcher(f), dl, bdir, "试刊", now=NOW)
    assert r.result == "success", r
    t = text(r.files[0])
    assert "小众软件（a.invalid）" in t and "小众软件（b.invalid）" in t, t[:600]
    st.close()


if __name__ == "__main__":
    ok = fail = 0
    for fn in CASES:
        try:
            fn()
            print(f"PASS  {fn.__name__}")
            ok += 1
        except Exception as e:
            print(f"FAIL  {fn.__name__}: {type(e).__name__}: {e}")
            fail += 1
    print(f"\n{ok} 过 / {fail} 挂")
    sys.exit(1 if fail else 0)
