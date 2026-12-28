"""第二轮夹具：按 WorkBuddy 复核意见补的判定条件（G5/G6、正文解析、体积闸门、run 账不覆盖）。"""
import json
import os
import re
import sys
import tempfile
import zipfile
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ke3 import profile as P
from ke3.capture import Fetcher, parse_feed
from ke3.deliver import LocalOutbox
from ke3.runner import run
from ke3.state import State

CASES = []


def case(fn):
    CASES.append(fn)
    return fn


NOW = datetime(2026, 2, 5, 6, 0, tzinfo=timezone.utc)


def pd(days_ago):
    d = NOW - timedelta(days=days_ago)
    return f"<pubDate>{d.strftime('%a, %d %b %Y %H:%M:%S +0000')}</pubDate>"


def rss_with_content(desc: str, full: str, days_ago=0):
    return (f'<?xml version="1.0"?><rss version="2.0" '
            f'xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel>'
            f'<item><guid>1</guid><title>标题</title><description>{desc}</description>'
            f'<content:encoded><![CDATA[{full}]]></content:encoded>{pd(days_ago)}</item>'
            f'</channel></rss>')


def env(feeds, sources=None):
    tmp = tempfile.mkdtemp()
    doc = {"version": 1, "defaults": {}, "sources": sources or [
        {"source_id": "s-a", "name": "甲板", "feed": "https://ex.invalid/a.xml", "group": "科技"}]}
    p = os.path.join(tmp, "profile.json")
    json.dump(doc, open(p, "w", encoding="utf-8"), ensure_ascii=False)
    prof = P.load(p)
    st = State(os.path.join(tmp, "state.db"))
    prof.sync(st)
    return prof, st, Fetcher(feeds), LocalOutbox(os.path.join(tmp, "outbox")), tmp


def book_text(path):
    with zipfile.ZipFile(path) as z:
        return "".join(z.read(n).decode("utf-8", "replace") for n in z.namelist()
                       if n.endswith(".xhtml"))


@case
def content_encoded_wins_when_longer():
    """标准带 xmlns:content 的 RSS：正文必须是 content:encoded，不能退化成三字摘要。"""
    full = "这是完整正文，长度远超摘要，用来验证解析器取的是哪一份内容，而不是被三字摘要顶掉"
    items = parse_feed(rss_with_content("三字摘要", full))
    assert items and full in items[0]["body"], items[0]["body"]
    assert items[0]["body_src"] == "content", items[0]["body_src"]


@case
def content_age_hours_split_from_dedup_window():
    """三天前的条目：去重账本窗口 30 天，但内容只收 24 小时内 → 不许出现在书里。"""
    feed = (f'<?xml version="1.0"?><rss version="2.0"><channel>'
            f'<item><guid>old</guid><title>三天前的旧闻</title><description>旧</description>{pd(3)}</item>'
            f'<item><guid>new</guid><title>今天的新闻</title><description>新</description>{pd(0)}</item>'
            f'</channel></rss>')
    prof, st, ft, dl, tmp = env({"https://ex.invalid/a.xml": feed})
    r = run(prof, st, "2026-02-05", ft, dl, os.path.join(tmp, "b"), "测试刊", now=NOW)
    assert r.result == "success", r
    text = book_text(r.files[0])
    assert "今天的新闻" in text and "三天前的旧闻" not in text, text[:400]
    assert "丢弃窗口外旧条目 1 条" in r.reason, r.reason
    st.close()


@case
def all_sources_empty_refuses_book():
    """全源 0 条：不出书、不写成功，reason 必须说清是"全空"，不是"Succeeded"。"""
    empty = '<rss version="2.0"><channel></channel></rss>'
    prof, st, ft, dl, tmp = env({"https://ex.invalid/a.xml": empty})
    r = run(prof, st, "2026-02-05", ft, dl, os.path.join(tmp, "b"), "测试刊", now=NOW)
    assert r.result == "failed", r
    assert "无新内容" in r.reason, r.reason
    bdir = os.path.join(tmp, "b")
    assert not [f for f in os.listdir(bdir) if f.endswith(".epub")] if os.path.isdir(bdir) else True
    st.close()


@case
def partly_empty_keeps_placeholder_and_counts():
    """一源有条、一源全空：空的那源以占位出现，且条数断言把占位算清。"""
    feeds = {"https://ex.invalid/a.xml": '<rss version="2.0"><channel></channel></rss>',
             "https://ex.invalid/b.xml": (f'<?xml version="1.0"?><rss version="2.0"><channel>'
                                          f'<item><guid>x</guid><title>乙源一条</title>'
                                          f'<description>正文</description>{pd(0)}</item></channel></rss>')}
    prof, st, ft, dl, tmp = env(feeds, sources=[
        {"source_id": "s-a", "name": "甲板", "feed": "https://ex.invalid/a.xml"},
        {"source_id": "s-b", "name": "乙板", "feed": "https://ex.invalid/b.xml"}])
    r = run(prof, st, "2026-02-05", ft, dl, os.path.join(tmp, "b"), "测试刊", now=NOW)
    assert r.result == "success", r
    text = book_text(r.files[0])
    assert "甲板：本日无新增" in text and "乙源一条" in text, text[:400]
    st.close()


@case
def size_gate_blocks_oversize_epub():
    """体积闸门：超过上限必须投递失败，不许硬发出去。"""
    feed = (f'<?xml version="1.0"?><rss version="2.0"><channel>'
            f'<item><guid>x</guid><title>一条</title><description>正文</description>{pd(0)}</item>'
            f'</channel></rss>')
    tmp = tempfile.mkdtemp()
    doc = {"version": 1, "sources": [{"source_id": "s-a", "name": "甲板", "feed": "https://ex.invalid/a.xml"}]}
    p = os.path.join(tmp, "profile.json")
    json.dump(doc, open(p, "w", encoding="utf-8"), ensure_ascii=False)
    prof = P.load(p)
    st = State(os.path.join(tmp, "state.db"))
    prof.sync(st)
    r = run(prof, st, "2026-02-05", Fetcher({"https://ex.invalid/a.xml": feed}),
            LocalOutbox(os.path.join(tmp, "outbox"), max_bytes=1000),
            os.path.join(tmp, "b"), "测试刊", now=NOW)
    assert r.result == "failed" and "体积上限" in r.reason, r
    st.close()


@case
def same_second_runs_do_not_overwrite():
    """同一秒跑两次，runs 表必须留两条，不许 REPLACE 覆盖。"""
    feed1 = (f'<?xml version="1.0"?><rss version="2.0"><channel>'
             f'<item><guid>1</guid><title>第一轮</title><description>正文</description>{pd(0)}</item>'
             f'</channel></rss>')
    feed2 = (f'<?xml version="1.0"?><rss version="2.0"><channel>'
             f'<item><guid>2</guid><title>第二轮</title><description>正文</description>{pd(0)}</item>'
             f'</channel></rss>')
    prof, st, ft, dl, tmp = env({"https://ex.invalid/a.xml": feed1})
    r1 = run(prof, st, "2026-02-05", ft, dl, os.path.join(tmp, "b"), "测试刊", now=NOW)
    r2 = run(prof, st, "2026-02-05", Fetcher({"https://ex.invalid/a.xml": feed2}),
             dl, os.path.join(tmp, "b"), "测试刊", now=NOW)
    assert r1.run_id != r2.run_id, (r1.run_id, r2.run_id)
    n = st.conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
    assert n == 2, f"runs 应有 2 条，实际 {n}"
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
