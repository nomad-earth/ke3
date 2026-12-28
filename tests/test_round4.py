"""第四轮夹具：G1 分册（按条数切、每册独立书号/语言/目录、一条不丢、半发记 partial）。"""
import json
import os
import re
import sys
import tempfile
import zipfile
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ke3 import profile as P
from ke3.build import pack_volumes
from ke3.capture import Fetcher
from ke3.deliver import LocalOutbox
from ke3.runner import run
from ke3.state import State

CASES = []


def case(fn):
    CASES.append(fn)
    return fn


NOW = datetime(2026, 3, 1, 6, 0, tzinfo=timezone.utc)


def rss(n, prefix="中"):
    items = "".join(
        f"<item><guid>{prefix}{i}</guid><title>{prefix}文标题{i}</title>"
        f"<description>{prefix}文正文第{i}条，足够长的一段内容，用来占位。</description>"
        f"<pubDate>{(NOW - timedelta(minutes=i)).strftime('%a, %d %b %Y %H:%M:%S +0000')}</pubDate></item>"
        for i in range(n))
    return f'<?xml version="1.0"?><rss version="2.0"><channel>{items}</channel></rss>'


def setup(feeds, sources):
    tmp = tempfile.mkdtemp()
    doc = {"version": 1, "sources": sources}
    p = os.path.join(tmp, "profile.json")
    json.dump(doc, open(p, "w", encoding="utf-8"), ensure_ascii=False)
    prof = P.load(p)
    st = State(os.path.join(tmp, "state.db"))
    prof.sync(st)
    return prof, st, LocalOutbox(os.path.join(tmp, "outbox")), os.path.join(tmp, "b"), tmp


def z(path):
    with zipfile.ZipFile(path) as f:
        return {n: f.read(n).decode("utf-8", "replace") for n in f.namelist() if n.endswith((".xhtml", ".opf"))}


@case
def pack_never_loses_an_item():
    """切册只切位置，不切内容：切完总数必须等于切之前。"""
    secs = [{"name": f"板{i}", "items": [{"n": j} for j in range(k)]}
            for i, k in enumerate([5, 7, 3, 9])]
    vols = pack_volumes(secs, 6)
    assert len(vols) > 1
    assert sum(len(s["items"]) for v in vols for s in v) == 24
    for v in vols:
        assert sum(len(s["items"]) for s in v) <= 6, "有册超容量"
    flags = sorted(it["n"] for v in vols for s in v for it in s["items"])
    assert flags == sorted(j for _, k in enumerate([5, 7, 3, 9]) for j in range(k))


@case
def every_volume_has_own_id_language_and_nav():
    """每册独立：书号不相撞、语言按本册正文判、目录指向本册自己的章。"""
    feeds = {"https://ex.invalid/cn.xml": rss(4, "中"),
             "https://ex.invalid/en.xml": rss(4, "E")}
    feeds["https://ex.invalid/en.xml"] = (
        '<?xml version="1.0"?><rss version="2.0"><channel>' + "".join(
            f'<item><guid>en{i}</guid><title>English headline number {i}</title>'
            f'<description>This is an English paragraph with plenty of latin letters.</description>'
            f'<pubDate>{(NOW - timedelta(minutes=i)).strftime("%a, %d %b %Y %H:%M:%S +0000")}</pubDate></item>'
            for i in range(4)) + "</channel></rss>")
    prof, st, dl, bdir, tmp = setup(feeds, [
        {"source_id": "s-cn", "name": "中文板", "feed": "https://ex.invalid/cn.xml", "group": "甲"},
        {"source_id": "s-en", "name": "English Board", "name_en": "English Board",
         "feed": "https://ex.invalid/en.xml", "group": "乙"}])
    r = run(prof, st, "2026-03-01", Fetcher(feeds), dl, bdir, "试刊", now=NOW,
            items_per_volume=4)
    assert r.result == "success", r
    assert len(r.files) >= 2, r.files
    ids, langs = [], []
    for f in r.files:
        d = z(f)
        opf = d["OEBPS/content.opf"]
        ids.append(re.search(r"<dc:identifier id=\"bookid\">(.*?)</dc:identifier>", opf).group(1))
        langs.append(re.search(r"<dc:language>(.*?)</dc:language>", opf).group(1))
        toc = d["OEBPS/toc.xhtml"]
        chapter_ids = sorted(set(re.findall(r'href="(sec-\d+)\.xhtml"', toc)))
        assert chapter_ids, f"{os.path.basename(f)} 目录没指向任何章"
        for cid in chapter_ids:
            assert f"<li id=\"{cid}\">" in toc, "目录行缺锚点，返回目录会跳错位置"
    assert len(set(ids)) == len(ids), f"书号撞了：{ids}"
    assert set(langs) == {"zh", "en"}, f"语言没按本册判：{langs}"
    st.close()


@case
def partial_when_later_volume_fails():
    """第二册发不出去：必须记 partial，已发的那册如实落库，不许说"没发"。"""
    feeds = {"https://ex.invalid/a.xml": rss(8)}
    prof, st, _, bdir, tmp = setup(feeds, [
        {"source_id": "s-a", "name": "甲板", "feed": "https://ex.invalid/a.xml"}])

    class FailSecond(LocalOutbox):
        n = 0

        def deliver(self, epub, issue_id):
            FailSecond.n += 1
            if FailSecond.n == 2:
                raise RuntimeError("第二册 550 退信")
            return LocalOutbox.deliver(self, epub, issue_id)

    r = run(prof, st, "2026-03-01", Fetcher(feeds), FailSecond(os.path.join(tmp, "outbox")),
            bdir, "试刊", now=NOW, items_per_volume=4)
    assert r.result == "failed", r
    assert "部分成功" in r.reason, r.reason
    row = st.conn.execute("SELECT status, files FROM issues WHERE issue_id='2026-03-01'").fetchone()
    assert row["status"] == "partial", row["status"]
    assert len(json.loads(row["files"])) == 1, row["files"]
    assert st.last_complete_send() is None, "partial 不许推进水位"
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
