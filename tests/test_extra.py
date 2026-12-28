"""补充夹具：B3 / B5 / B7 / C3 / 地址漂移 / 单期上限。恒用假源。"""
import json
import os
import re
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


NOW = datetime(2026, 1, 10, 6, 0, tzinfo=timezone.utc)


def rss(items):
    body = "".join(f"<item><guid>{g}</guid><title>{t}</title><link>{l}</link>"
                   f"<description>{d}</description>{pub}</item>"
                   for g, t, l, d, pub in items)
    return f'<?xml version="1.0" encoding="utf-8"?><rss version="2.0"><channel>{body}</channel></rss>'


def pd(days_ago):
    d = NOW - timedelta(days=days_ago)
    return f"<pubDate>{d.strftime('%a, %d %b %Y %H:%M:%S +0000')}</pubDate>"


def env(feeds, sources=None):
    tmp = tempfile.mkdtemp()
    doc = {"version": 1, "defaults": {"window_hours": 720}, "sources": sources or [
        {"source_id": "s-a", "name": "甲板", "name_en": "Board A", "feed": "https://ex.invalid/a.xml",
         "group": "科技"}]}
    p = os.path.join(tmp, "profile.json")
    json.dump(doc, open(p, "w", encoding="utf-8"), ensure_ascii=False)
    prof = P.load(p)
    st = State(os.path.join(tmp, "state.db"))
    prof.sync(st)
    return prof, st, Fetcher(feeds), LocalOutbox(os.path.join(tmp, "outbox")), tmp


def read(path):
    with zipfile.ZipFile(path) as z:
        return {n: z.read(n).decode("utf-8", "replace") for n in z.namelist()
                if n.endswith((".xhtml", ".opf", ".ncx"))}


@case
def b5_thirty_day_history_not_replayed():
    """坑：带 30 天历史的源，首次只准出窗口内的新内容。"""
    feed = rss([("h1", "旧闻一", "https://ex.invalid/1", "正文", pd(30)),
                ("h2", "旧闻二", "https://ex.invalid/2", "正文", pd(3)),
                ("h3", "今日要闻", "https://ex.invalid/3", "正文", pd(0))])
    prof, st, ft, dl, tmp = env({"https://ex.invalid/a.xml": feed},
                                sources=[{"source_id": "s-a", "name": "甲板", "name_en": "Board A",
                                          "feed": "https://ex.invalid/a.xml", "group": "科技",
                                          "window_hours": 24}])
    r = run(prof, st, "2026-01-10", ft, dl, os.path.join(tmp, "b"), "测试刊", now=NOW)
    assert r.result == "success", r
    text = "".join(v for k, v in read(r.files[0]).items() if k.endswith(".xhtml"))
    assert "今日要闻" in text and "旧闻一" not in text and "旧闻二" not in text, text[:300]
    assert "丢弃窗口外旧条目 2 条" in r.reason, r.reason
    st.close()


@case
def max_items_caps_one_issue():
    """单源单期上限生效，防止某源一次刷出上百条。"""
    items = [(f"x{i}", f"条目{i}", f"https://ex.invalid/{i}", "正文", pd(0)) for i in range(20)]
    prof, st, ft, dl, tmp = env({"https://ex.invalid/a.xml": rss(items)},
                                sources=[{"source_id": "s-a", "name": "甲板",
                                          "feed": "https://ex.invalid/a.xml", "max_items": 5}])
    r = run(prof, st, "2026-01-10", ft, dl, os.path.join(tmp, "b"), "测试刊", now=NOW)
    assert r.result == "success" and "截到 5 条" in r.reason, r
    assert st.conn.execute("SELECT COUNT(*) FROM delivered").fetchone()[0] == 5
    st.close()


@case
def b7_injection_entry_blocked():
    """坑：疑似注入条目整条拦掉，不许进书，也不许算成功推送。"""
    feed = rss([("ok", "正常一条", "https://ex.invalid/ok", "正常正文", pd(0)),
                ("bad", "标题", "https://ex.invalid/bad",
                 "&lt;img src=x onerror=alert(1)&gt;正文", pd(0))])
    prof, st, ft, dl, tmp = env({"https://ex.invalid/a.xml": feed})
    r = run(prof, st, "2026-01-10", ft, dl, os.path.join(tmp, "b"), "测试刊", now=NOW)
    text = "".join(v for k, v in read(r.files[0]).items() if k.endswith(".xhtml"))
    assert "正常一条" in text and "onerror" not in text, text[:300]
    assert "拦下疑似注入 1 条" in r.reason, r.reason
    st.close()


@case
def b3_media_becomes_link_only():
    """坑：视频/播放器不许嵌进书，只准留链接。"""
    feed = rss([("v1", "有视频的一条", "https://ex.invalid/v1",
                 "&lt;iframe src='https://ex.invalid/embed/1'&gt;&lt;/iframe&gt;正文", pd(0))])
    prof, st, ft, dl, tmp = env({"https://ex.invalid/a.xml": feed})
    r = run(prof, st, "2026-01-10", ft, dl, os.path.join(tmp, "b"), "测试刊", now=NOW)
    text = "".join(v for k, v in read(r.files[0]).items() if k.endswith(".xhtml"))
    assert "<iframe" not in text and "［视频/媒体链接：https://ex.invalid/embed/1］" in text
    st.close()


@case
def c3_nested_group_appears_in_toc():
    """坑：父子板块要在目录里体现层级，不许平铺。"""
    feeds = {"https://ex.invalid/a.xml": rss([("a", "母板块一条", "https://ex.invalid/a", "正文", pd(0))]),
             "https://ex.invalid/c.xml": rss([("c", "子板块一条", "https://ex.invalid/c", "正文", pd(0))])}
    prof, st, ft, dl, tmp = env(feeds, sources=[
        {"source_id": "s-a", "name": "甲", "name_en": "A", "feed": "https://ex.invalid/a.xml", "group": "科技"},
        {"source_id": "s-c", "name": "丙", "name_en": "C", "feed": "https://ex.invalid/c.xml", "group": "科技/子栏"}])
    r = run(prof, st, "2026-01-10", ft, dl, os.path.join(tmp, "b"), "测试刊", now=NOW)
    toc = read(r.files[0])["OEBPS/toc.xhtml"]
    assert re.search(r"<span>科技</span><ol>", toc), toc
    st.close()


@case
def feed_drift_blocks_run():
    """坑：profile 里改了地址但库里没变更记录 → 启动前就拒跑。"""
    prof, st, ft, dl, tmp = env({"https://ex.invalid/a.xml": rss([("a", "条", "https://ex.invalid/a", "正文", pd(0))])})
    p = os.path.join(tmp, "profile.json")
    doc = json.load(open(p, encoding="utf-8"))
    doc["sources"][0]["feed"] = "https://ex.invalid/moved.xml"
    json.dump(doc, open(p, "w", encoding="utf-8"), ensure_ascii=False)
    changed = P.load(p)
    r = run(changed, st, "2026-01-10", ft, dl, os.path.join(tmp, "b"), "测试刊", now=NOW)
    assert r.result == "failed" and "地址漂移" in r.reason, r
    st.close()


@case
def unsolicited_second_book_same_day_gets_unique_name():
    """同日第二本（另开一期）命名不许复用：要带新序号。
    注意：同一 issue_id 跑第二次是"重发"，必须复用同一本，不在此列（见 test_round3）。"""
    feed1 = {"https://ex.invalid/a.xml": rss([("a", "第一批", "https://ex.invalid/a", "正文", pd(0))])}
    prof, st, ft, dl, tmp = env(feed1)
    r1 = run(prof, st, "2026-01-10", ft, dl, os.path.join(tmp, "b"), "测试刊", now=NOW)
    ft2 = Fetcher({"https://ex.invalid/a.xml": rss([("b", "第二批", "https://ex.invalid/b", "正文", pd(0))])})
    r2 = run(prof, st, "2026-01-10-2", ft2, dl, os.path.join(tmp, "b"), "测试刊",
             now=NOW + timedelta(hours=1))
    assert r1.files[0] != r2.files[0], (r1.files, r2.files)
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
