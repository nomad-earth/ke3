"""第十轮夹具：目录要能跳到每一条。

用户看到封面写「965 条 · 85 个板块」，翻开目录只有 85 行，问「目录上只有 80 个什么意思」。
答案是这个目录只列了板块，没有列条目——一本九百多条的书，找某一篇只能一页页翻。
"""
import os
import re
import sys
import tempfile
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ke3.build import build_books

CASES = []


def case(fn):
    CASES.append(fn)
    return fn


def sections(n=3):
    return [{"name": "甲源", "parent": "科技", "full": "科技 / 甲源", "name_en": "A",
             "volume": "1", "domain": "x.invalid",
             "items": [{"source_id": "s-a", "item_key": f"k{i}",
                        "title": f"第{i}篇新闻标题", "body": "正文" * 20}
                       for i in range(n)]}]


def book(secs=None, cap=60):
    tmp = tempfile.mkdtemp()
    p = build_books("2026-05-05", "试刊", secs or sections(), tmp, cap)[0]
    z = zipfile.ZipFile(p)
    return {n: z.read(n).decode() for n in z.namelist() if n.endswith((".xhtml", ".ncx"))}


@case
def toc_lists_every_article():
    """目录里每一条都要有名字，不是只列板块。"""
    d = book()
    nav = d["OEBPS/toc.xhtml"]
    for i in range(3):
        assert f"第{i}篇新闻标题" in nav, f"目录里没有第{i}条：{nav[:400]}"


@case
def every_toc_article_link_lands_on_a_real_anchor():
    """目录里的 #aN 必须在正文页里真实存在，否则点了跳不动。"""
    d = book()
    nav = d["OEBPS/toc.xhtml"]
    links = re.findall(r'href="(sec-\d+\.xhtml)#(a\d+)"', nav)
    assert len(links) == 3, links
    for sec, anchor in links:
        page = d[f"OEBPS/{sec}"]
        assert f'id="{anchor}"' in page, f"{sec} 里没有锚点 {anchor}"


@case
def ncx_carries_articles_too():
    """Kindle 的「前往 > 目录」用的是 NCX；它只写板块的话，设备上仍然只看到几个位置。"""
    d = book()
    ncx = d["OEBPS/toc.ncx"]
    assert ncx.count("<navPoint") == 4, ncx.count("<navPoint")  # 1 板块 + 3 条
    assert ncx.count('src="sec-1.xhtml#a') == 3
    # playOrder 必须严格递增，否则 Kindle 目录顺序会乱
    orders = [int(x) for x in re.findall(r'playOrder="(\d+)"', ncx)]
    assert orders == sorted(set(orders)), orders


@case
def toc_does_not_get_swamped_by_placeholders():
    """占位条目（某源今天没有新内容）也要进目录可点，但不许让目录崩掉 XML。"""
    secs = sections(2)
    secs[0]["items"].append({"source_id": "s-b", "item_key": "ph",
                             "title": "乙源 今日没有新内容", "body": "该源今日没有新内容。",
                             "is_placeholder": True})
    d = book(secs)
    nav = d["OEBPS/toc.xhtml"]
    assert "乙源 今日没有新内容" in nav
    assert nav.count("<li") == 5, nav.count("<li")


@case
def missing_artifacts_are_rebuilt_not_reported_success():
    """账上写着已发，成品文件被删掉（换封面、归档、重装都会发生）→ 必须重做。

    原实现在这条路径上直接 return success 并且一本书都不出：用户以为发了，
    设备上什么也没有。今天归档旧成品后就踩到了。
    """
    import json
    from datetime import datetime, timedelta, timezone
    from ke3 import profile as P
    from ke3.capture import Fetcher
    from ke3.deliver import LocalOutbox
    from ke3.runner import run
    from ke3.state import State

    T0 = datetime(2026, 4, 5, 6, 0, tzinfo=timezone.utc)
    def rss(rows):
        items = "".join(
            f"<item><guid>{g}</guid><title>{t}</title><description>正文{g}</description>"
            f"<pubDate>{(T0 - timedelta(hours=h)).strftime('%a, %d %b %Y %H:%M:%S +0000')}</pubDate></item>"
            for g, t, h in rows)
        return f'<?xml version="1.0"?><rss version="2.0"><channel>{items}</channel></rss>'

    tmp = tempfile.mkdtemp()
    json.dump({"version": 1, "sources": [{"source_id": "s-a", "name": "甲源",
               "feed": "https://ex.invalid/a.xml", "window_hours": 24, "content_age_hours": 200}]},
              open(os.path.join(tmp, "profile.json"), "w", encoding="utf-8"), ensure_ascii=False)
    prof = P.load(os.path.join(tmp, "profile.json"))
    st = State(os.path.join(tmp, "state.db"))
    prof.sync(st)
    bdir = os.path.join(tmp, "b")
    dl = LocalOutbox(os.path.join(tmp, "outbox"))
    fetcher = Fetcher({"https://ex.invalid/a.xml": rss([("a1", "甲的新闻", 1)])})

    r1 = run(prof, st, "2026-04-05", fetcher, dl, bdir, "试刊", now=T0)
    assert r1.result == "success" and r1.files, r1
    for f in r1.files:
        os.remove(f)                      # 成品被清掉，账本还在
    r2 = run(prof, st, "2026-04-05", fetcher, dl, bdir, "试刊", now=T0)
    assert r2.result == "success", r2
    assert r2.files and all(os.path.exists(f) for f in r2.files), "账上说发了，却一本书都没出"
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
