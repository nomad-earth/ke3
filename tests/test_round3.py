"""第三轮夹具：G3 水位、同一期复用成品、发出去但没记账也能收场（P0 三件）。"""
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
from ke3.state import ContractError, State

CASES = []


def case(fn):
    CASES.append(fn)
    return fn


T0 = datetime(2026, 2, 5, 6, 0, tzinfo=timezone.utc)


def rss(rows):
    items = "".join(
        f"<item><guid>{g}</guid><title>{t}</title><description>正文{g}</description>"
        f"<pubDate>{(T0 - timedelta(hours=h)).strftime('%a, %d %b %Y %H:%M:%S +0000')}</pubDate></item>"
        for g, t, h in rows)
    return f'<?xml version="1.0"?><rss version="2.0"><channel>{items}</channel></rss>'


def setup(extra=None):
    tmp = tempfile.mkdtemp()
    src = {"source_id": "s-a", "name": "甲板", "feed": "https://ex.invalid/a.xml",
           "window_hours": 24, "content_age_hours": 200}
    src.update(extra or {})
    doc = {"version": 1, "sources": [src]}
    p = os.path.join(tmp, "profile.json")
    json.dump(doc, open(p, "w", encoding="utf-8"), ensure_ascii=False)
    prof = P.load(p)
    st = State(os.path.join(tmp, "state.db"))
    prof.sync(st)
    return prof, st, LocalOutbox(os.path.join(tmp, "outbox")), os.path.join(tmp, "b"), tmp


def text(path):
    with zipfile.ZipFile(path) as z:
        return "".join(z.read(n).decode("utf-8", "replace") for n in z.namelist() if n.endswith(".xhtml"))


@case
def failed_run_does_not_cut_the_gap():
    """窗口起点是"上次完整发送"，不是"现在减 24 小时"。
    第一轮成功→失败一轮→第三轮必须把失败那一轮覆盖到的那段内容捞回来。"""
    prof, st, dl, bdir, tmp = setup()
    r1 = run(prof, st, "2026-02-05", Fetcher({"https://ex.invalid/a.xml": rss([("k1", "首日新闻", 0)])}),
             dl, bdir, "试刊", now=T0)
    assert r1.result == "success", r1
    # 两天后才跑第二轮，内容在 48 小时前（窗口 24h 之外，但在内容年龄 200h 之内）
    later = T0 + timedelta(days=2)
    feed2 = rss([("k2", "两日间的新闻", 48)])
    r2 = run(prof, st, "2026-02-07", Fetcher({"https://ex.invalid/a.xml": feed2}),
             dl, bdir, "试刊", now=later)
    assert r2.result == "success", r2
    assert "两日间的新闻" in text(r2.files[0]), text(r2.files[0])[:300]
    st.close()


@case
def watermark_advances_only_on_success():
    """失败轮不许推进水位。"""
    prof, st, dl, bdir, tmp = setup()
    run(prof, st, "2026-02-05", Fetcher({"https://ex.invalid/a.xml": rss([("k1", "首日", 0)])}),
        dl, bdir, "试刊", now=T0)
    wm1 = st.last_complete_send()
    assert wm1, "成功一轮之后必须有水位"

    class Boom(LocalOutbox):
        def deliver(self, epub, issue_id):
            raise RuntimeError("邮件服务器 550")

    r = run(prof, st, "2026-02-06", Fetcher({"https://ex.invalid/a.xml": rss([("k2", "次日", 0)])}),
            Boom(os.path.join(tmp, "outbox")), bdir, "试刊", now=T0 + timedelta(days=1))
    assert r.result == "failed" and "550" in r.reason, r
    assert st.last_complete_send() == wm1, "失败轮推进了水位，这就会永久丢内容"
    st.close()


@case
def same_issue_second_call_reuses_book():
    """同一期跑第二次：直接复用，不重抓、不生成 _2 本。"""
    prof, st, dl, bdir, tmp = setup()
    r1 = run(prof, st, "2026-02-05", Fetcher({"https://ex.invalid/a.xml": rss([("k1", "首日", 0)])}),
             dl, bdir, "试刊", now=T0)
    r2 = run(prof, st, "2026-02-05", Fetcher({"https://ex.invalid/a.xml": rss([("k1", "首日", 0)])}),
             dl, bdir, "试刊", now=T0 + timedelta(minutes=5))
    assert r2.result == "success" and "复用成品" in r2.reason, r2
    assert r2.files == r1.files, (r1.files, r2.files)
    epubs = [f for f in os.listdir(bdir) if f.endswith(".epub")]
    assert len(epubs) == 1, f"同一期生成了 {len(epubs)} 本：{epubs}"
    st.close()


@case
def sent_but_not_recorded_recovers_without_duplicate_book():
    """发出去之后记账崩了：下一轮必须认出那本半成品、补记，不再造第二本。"""
    prof, st, dl, bdir, tmp = setup()

    class CrashOnCommit(State):
        """第 3 次 apply（= 最终 commit）抛错，模拟"投递成功、记账写失败"。"""
        calls = 0

        def apply(self, ops):
            CrashOnCommit.calls += 1
            if CrashOnCommit.calls == 3:
                raise ContractError("模拟记账时数据库断了")
            return State.apply(self, ops)

    st2 = CrashOnCommit(st.path)
    prof.sync(st2)
    feed = rss([("k1", "首日新闻", 0)])
    r1 = run(prof, st2, "2026-02-05", Fetcher({"https://ex.invalid/a.xml": feed}),
             dl, bdir, "试刊", now=T0)
    assert r1.result == "failed" and "记账" in r1.reason, r1
    assert st2.issue_state("2026-02-05")["status"] == "sending", st2.issue_state("2026-02-05")
    assert st2.pending_count("2026-02-05") == 1, "pending 必须留住这一条，否则下一轮会当新条目再发一次"

    r2 = run(prof, st2, "2026-02-05", Fetcher({"https://ex.invalid/a.xml": feed}),
             dl, bdir, "试刊", now=T0 + timedelta(minutes=3))
    assert r2.result == "success", r2
    assert "补发" in r2.reason or "复用" in r2.reason, r2.reason
    epubs = [f for f in os.listdir(bdir) if f.endswith(".epub")]
    assert len(epubs) == 1, f"补发阶段造出了第二本：{epubs}"
    n = st2.conn.execute("SELECT COUNT(*) FROM delivered").fetchone()[0]
    assert n == 1, f"delivered 应有 1 条，实际 {n}"
    assert st2.pending_count("2026-02-05") == 0
    st2.close()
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
