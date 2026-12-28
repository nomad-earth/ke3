"""第六轮夹具：真投递（SMTP 发 Kindle），配置缺失与服务器拒绝都必须显式失败。"""
import json
import os
import sys
import tempfile
import zipfile
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ke3 import profile as P
from ke3.capture import Fetcher
from ke3.deliver import DeliveryError, SmtpOutbox
from ke3.runner import run
from ke3.state import State

CASES = []


def case(fn):
    CASES.append(fn)
    return fn


NOW = datetime(2026, 5, 1, 6, 0, tzinfo=timezone.utc)
ENV = {"KE3_SMTP_HOST": "smtp.invalid", "KE3_SMTP_PORT": "465",
       "KE3_SMTP_USER": "bot@invalid", "KE3_SMTP_PASS": "p",
       "KE3_KINDLE_TO": "kindle@kindle.com"}


class FakeSmtp:
    def __init__(self, log, fail_send=False):
        self.log, self.fail_send, self.msgs = log, fail_send, []

    def login(self, u, p):
        self.log.append(("login", u))

    def send_message(self, msg):
        if self.fail_send:
            raise RuntimeError("550 5.7.1 发件人未在白名单")
        self.msgs.append(msg)
        self.log.append(("send", msg["Subject"]))

    def quit(self):
        self.log.append(("quit", None))


def make_epub(tmp, name="2026-01-01_试刊_1.epub", pad=2000):
    p = os.path.join(tmp, name)
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("mimetype", "application/epub+zip")
        z.writestr("OEBPS/x.xhtml", "<html><body>" + "字" * pad + "</body></html>")
    return p


@case
def smtp_sends_epub_with_prefixed_subject():
    tmp = tempfile.mkdtemp()
    log = []
    holder = {}

    def factory(host, port):
        log.append(("connect", f"{host}:{port}"))
        holder["c"] = FakeSmtp(log)
        return holder["c"]

    rec = SmtpOutbox(env=dict(ENV), smtp_factory=factory).deliver(make_epub(tmp), "2026-05-01")
    assert ("connect", "smtp.invalid:465") in log, log
    assert ("login", "bot@invalid") in log, log
    msg = holder["c"].msgs[0]
    assert msg["Subject"] == "[KE3] KindleAir 2026-05-01", msg["Subject"]
    assert msg["To"] == "kindle@kindle.com", msg["To"]
    parts = [p for p in msg.walk() if p.get_content_type() == "application/epub+zip"]
    assert parts and parts[0].get_filename().endswith(".epub"), "附件没挂上"
    assert rec["via"] == "smtp" and rec["to"] == ["kindle@kindle.com"], rec


@case
def missing_env_names_the_variable():
    """少一个变量就必须报出变量名，不许发一封半成品或静默跳过。"""
    tmp = tempfile.mkdtemp()
    env = dict(ENV)
    env.pop("KE3_KINDLE_TO")
    try:
        SmtpOutbox(env=env).deliver(make_epub(tmp), "2026-05-01")
    except DeliveryError as e:
        assert "KE3_KINDLE_TO" in str(e), e
    else:
        raise AssertionError("缺配置居然发成功了")


@case
def server_rejection_is_explicit_failure():
    """服务器拒收（未加白名单）必须抛，且带上原因。"""
    tmp = tempfile.mkdtemp()
    o = SmtpOutbox(env=dict(ENV), smtp_factory=lambda h, p: FakeSmtp([], fail_send=True))
    try:
        o.deliver(make_epub(tmp), "2026-05-01")
    except DeliveryError as e:
        assert "550" in str(e), e
    else:
        raise AssertionError("服务器拒收居然算成功")


@case
def runner_end_to_end_with_smtp():
    """整条链路接到真投递器：抓 → 装配 → 发信 → 记账，一次跑通。"""
    tmp = tempfile.mkdtemp()
    feed = ('<?xml version="1.0"?><rss version="2.0"><channel>'
            f'<item><guid>k</guid><title>一条真新闻</title><description>正文内容</description>'
            f'<pubDate>{(NOW - timedelta(minutes=1)).strftime("%a, %d %b %Y %H:%M:%S +0000")}'
            '</pubDate></item></channel></rss>')
    p = os.path.join(tmp, "profile.json")
    json.dump({"version": 1, "sources": [
        {"source_id": "s-a", "name": "甲板", "feed": "https://ex.invalid/a.xml"}]},
        open(p, "w", encoding="utf-8"), ensure_ascii=False)
    prof = P.load(p)
    st = State(os.path.join(tmp, "state.db"))
    prof.sync(st)
    log = []
    holder = {}

    def factory(h, port):
        holder["c"] = FakeSmtp(log)
        return holder["c"]

    r = run(prof, st, "2026-05-01", Fetcher({"https://ex.invalid/a.xml": feed}),
            SmtpOutbox(env=dict(ENV), smtp_factory=factory), os.path.join(tmp, "b"), "试刊",
            now=NOW)
    assert r.result == "success", r
    assert holder["c"].msgs and holder["c"].msgs[0]["Subject"].startswith("[KE3]"), log
    row = st.conn.execute("SELECT status FROM issues WHERE issue_id='2026-05-01'").fetchone()
    assert row["status"] == "delivered"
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
