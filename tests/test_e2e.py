"""最短闭环 + 七类坑。全用假源，不碰网络、不碰任何真实源名。"""
import json
import os
import re
import sys
import tempfile
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ke3 import profile as P
from ke3.capture import Fetcher, redact
from ke3.deliver import LocalOutbox
from ke3.runner import run
from ke3.state import State

CASES = []


def case(fn):
    CASES.append(fn)
    return fn


def rss(items):
    body = "".join(
        f"<item><guid>{g}</guid><title>{t}</title><link>{l}</link>"
        f"<description>{d}</description></item>" for g, t, l, d in items)
    return f'<?xml version="1.0" encoding="utf-8"?><rss version="2.0"><channel>{body}</channel></rss>'


FEED_A = rss([("a1", "Alpha 上线", "https://ex.invalid/a1", "正文甲一"),
              ("a2", "Alpha 停服", "https://ex.invalid/a2", "正文甲二 &lt;img src='x.png'&gt;")])
FEED_B = rss([("b1", "Beta 双周报", "https://ex.invalid/b1", "正文乙一")])
FEED_C = rss([("c1", "Gamma 周刊", "https://ex.invalid/c1", "正文丙一 &lt;img src='y.png'/&gt;&lt;img src='z.png'/&gt;")])


def env(feeds=None, sources=None, book="测试刊"):
    tmp = tempfile.mkdtemp()
    prof_doc = {"version": 1, "defaults": {"window_hours": 24}, "sources": sources or [
        {"source_id": "fake-a", "name": "假源甲", "name_en": "Fake A",
         "feed": "https://ex.invalid/a.xml", "group": "科技"},
        {"source_id": "fake-b", "name": "假源乙", "name_en": "Fake B", "feed": "https://ex.invalid/b.xml"},
        {"source_id": "fake-c", "name": "假源丙", "feed": "https://ex.invalid/c.xml", "group": "科技/子栏"},
    ]}
    p = os.path.join(tmp, "profile.json")
    json.dump(prof_doc, open(p, "w", encoding="utf-8"), ensure_ascii=False)
    prof = P.load(p)
    st = State(os.path.join(tmp, "state.db"))
    prof.sync(st)          # 导源：profile 是唯一权威账，先进库再跑
    fetcher = Fetcher(feeds or {"https://ex.invalid/a.xml": FEED_A, "https://ex.invalid/b.xml": FEED_B, "https://ex.invalid/c.xml": FEED_C})
    delivery = LocalOutbox(os.path.join(tmp, "outbox"))
    return prof, st, fetcher, delivery, tmp


def epub_files(path):
    """把整本书读进内存再关，别把 zip 句柄带出 with。"""
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        mime = z.read("mimetype").decode()
        data = {n: z.read(n).decode("utf-8", "replace") for n in names if n.endswith(("xhtml", "opf", "ncx", "xml"))}
    return names, mime, data


@case
def closed_loop_works():
    """3 假源 → 1 期 EPUB → 本地投递 → 记账，四步全成。"""
    prof, st, fetcher, delivery, tmp = env()
    r = run(prof, st, "2026-01-01", fetcher, delivery, os.path.join(tmp, "build"), "测试刊")
    assert r.result == "success", r
    n = st.conn.execute("SELECT COUNT(*) FROM delivered").fetchone()[0]
    assert n == 4, f"delivered 应为 4（甲2+乙1+丙1），实际 {n}"
    row = st.conn.execute("SELECT status, files FROM issues WHERE issue_id='2026-01-01'").fetchone()
    import json as _json
    files = _json.loads(row["files"])
    assert row["status"] == "delivered" and files and files[0].endswith(".epub"), row
    names, mime, data = epub_files(r.files[0])
    assert mime == "application/epub+zip", mime
    assert "META-INF/container.xml" in names and "OEBPS/toc.ncx" in names
    assert st.violations() == [], st.violations()
    st.close()


@case
def no_new_content_is_not_success():
    """同一批内容跑第二次：不许再出一本书，也不许写成成功。"""
    prof, st, fetcher, delivery, tmp = env()
    run(prof, st, "2026-01-01", fetcher, delivery, os.path.join(tmp, "build"), "测试刊")
    r2 = run(prof, st, "2026-01-02", fetcher, delivery, os.path.join(tmp, "build"), "测试刊")
    assert r2.result == "failed" and "无新内容" in r2.reason, r2
    st.close()


@case
def pit1_account_drift_blocks_run():
    """坑一：库里有账外订阅 → 启动前就拒跑。"""
    prof, st, fetcher, delivery, tmp = env()
    st.apply([{"op": "add_source", "source_id": "ghost", "name": "幽灵",
               "feed": "https://ex.invalid/ghost.xml"}])
    r = run(prof, st, "2026-01-01", fetcher, delivery, os.path.join(tmp, "build"), "测试刊")
    assert r.result == "failed" and "账外订阅" in r.reason, r
    st.close()


@case
def pit2_same_name_only_one_dropped():
    """坑二：同名双条，按 id 停用只停一条，另一条仍在账上。"""
    prof, st, fetcher, delivery, tmp = env(sources=[
        {"source_id": "twin-769", "name": "同名源", "feed": "https://ex.invalid/tw1.xml"},
        {"source_id": "twin-772", "name": "同名源", "feed": "https://ex.invalid/tw2.xml"},
    ])
    prof.sync(st)
    st.apply([{"op": "set_status", "source_id": "twin-769", "status": "dropped"}])
    alive = [s["source_id"] for s in st.sources() if s["status"] == "active"]
    assert alive == ["twin-772"], alive
    st.close()


@case
def pit3_temp_override_ignored():
    """坑三：工作目录里躺着 window_override.json，窗口不许被它改。"""
    cwd = os.getcwd()
    tmp = tempfile.mkdtemp()
    open(os.path.join(tmp, "window_override.json"), "w").write('{"window_hours": 1}')
    os.chdir(tmp)
    try:
        prof, st, fetcher, delivery, t2 = env()
        run(prof, st, "2026-01-01", fetcher, delivery, os.path.join(t2, "build"), "测试刊")
        r2 = run(prof, st, "2026-01-02", fetcher, delivery, os.path.join(t2, "build"), "测试刊")
        assert r2.result == "failed" and "无新内容" in r2.reason, r2
        st.close()
    finally:
        os.chdir(cwd)


@case
def pit4_images_stripped():
    """坑四：源里带图 → 书里 <img> 必须为 0，且占位数等于原图数。"""
    prof, st, fetcher, delivery, tmp = env()
    r = run(prof, st, "2026-01-01", fetcher, delivery, os.path.join(tmp, "build"), "测试刊")
    names, mime, data = epub_files(r.files[0])
    # 封面是唯一的例外：它必须有图（kindle 靠封面认书）。
    # 这里查的是正文——源里的图一律换占位，正文 xhtml 里不许出现 <img>。
    text = "".join(v for k, v in data.items()
                   if k.endswith(".xhtml") and not k.endswith("cover.xhtml"))
    assert len(re.findall(r"<img\b", text)) == 0, "书里还有 <img>"
    assert text.count("［图］") == 3, text.count("［图］")  # 1 + 2 张
    st.close()


@case
def pit5_back_to_toc_anchor_hits_own_row():
    """坑五：章内「返回目录」必须落到本文在目录里的那一行，不是目录首页。"""
    prof, st, fetcher, delivery, tmp = env()
    r = run(prof, st, "2026-01-01", fetcher, delivery, os.path.join(tmp, "build"), "测试刊")
    names, mime, data = epub_files(r.files[0])
    toc = data["OEBPS/toc.xhtml"]
    for n in names:
        if re.match(r"OEBPS/sec-\d+\.xhtml", n):
            sec_id = os.path.basename(n).replace(".xhtml", "")
            body = data[n]
            assert f'href="toc.xhtml#{sec_id}"' in body, f"{n} 返回目录没带锚点"
            assert f'id="{sec_id}"' in toc, f"目录里没有 {sec_id} 这一行的锚点"
    assert " / " in toc, "目录不是双语"
    st.close()


@case
def pit6_fetch_failure_fails_loudly():
    """坑六：抓取/解析失败 → 必须 failed，且不许留下书。
    （注意：抓到 0 条**不算**失败，那是另一个夹具的事——用户要求无新增源也出现。）"""
    prof, st, fetcher, delivery, tmp = env(feeds={
        "https://ex.invalid/a.xml": "<rss><channel><item>"  # 非法 XML
    })
    r = run(prof, st, "2026-01-01", fetcher, delivery, os.path.join(tmp, "build"), "测试刊")
    assert r.result == "failed" and r.reason, r
    row = st.conn.execute("SELECT result FROM runs WHERE run_id=?", (r.run_id,)).fetchone()
    assert row["result"] == "failed", row
    bdir = os.path.join(tmp, "build")
    assert not [f for f in os.listdir(bdir) if f.endswith(".epub")] if os.path.isdir(bdir) else True
    st.close()


@case
def pit6b_zero_item_source_keeps_placeholder():
    """抓到 0 条的源不许从书里消失，要留占位；占位不进已推账。"""
    prof, st, fetcher, delivery, tmp = env(feeds={
        "https://ex.invalid/a.xml": '<rss version="2.0"><channel></channel></rss>',
        "https://ex.invalid/b.xml": FEED_B, "https://ex.invalid/c.xml": FEED_C})
    r = run(prof, st, "2026-01-01", fetcher, delivery, os.path.join(tmp, "build"), "测试刊")
    assert r.result == "success", r
    text = "".join(v for k, v in epub_files(r.files[0])[2].items() if k.endswith(".xhtml"))
    assert "假源甲：本日无新增" in text, text[:400]
    keys = [x[0] for x in st.conn.execute("SELECT item_key FROM delivered")]
    assert not [k for k in keys if k.startswith("placeholder:")], keys
    st.close()


@case
def pit7_token_never_in_outputs():
    """坑七：地址里带令牌 → 日志、runs、回执里都搜不到它。"""
    secret = "sk_live_9f3a7c2e5b1d4f8a0c6e"
    prof, st, fetcher, delivery, tmp = env(sources=[
        {"source_id": "fake-a", "name": "假源甲", "feed": f"https://ex.invalid/a.xml?token={secret}"}])
    r = run(prof, st, "2026-01-01", fetcher, delivery, os.path.join(tmp, "build"),
            "测试刊", log_dir=os.path.join(tmp, "logs"))
    dumped = json.dumps([dict(x) for x in st.conn.execute("SELECT * FROM runs")], ensure_ascii=False)
    logdir = os.path.join(tmp, "logs")
    logs = "".join(open(os.path.join(logdir, f)).read()
                   for f in os.listdir(logdir)) if os.path.isdir(logdir) else ""
    assert secret not in dumped and secret not in logs, "令牌外泄"
    assert secret not in r.reason and secret not in redact(f"x?token={secret}") + secret[:0]
    st.close()


def main():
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
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())
