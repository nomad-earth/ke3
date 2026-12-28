"""第七轮夹具：单源故障隔离。

来源是实测事故：172 个真实源跑一期，其中 1 个源返回坏 XML（mereith.com），
整期直接 failed——那意味着任何一个源地址改错、服务器返 HTML 错误页、
或者 XML 里混进一个非法字符，全库几百个源一起陪葬，那一期永远发不出去。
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


T0 = datetime(2026, 3, 5, 6, 0, tzinfo=timezone.utc)
GOOD = "https://ex.invalid/good.xml"
BAD_XML = "https://ex.invalid/bad.xml"
BAD_HTML = "https://ex.invalid/html.xml"


def rss(rows):
    items = "".join(
        f"<item><guid>{g}</guid><title>{t}</title><description>正文{g}</description>"
        f"<pubDate>{(T0 - timedelta(hours=h)).strftime('%a, %d %b %Y %H:%M:%S +0000')}</pubDate></item>"
        for g, t, h in rows)
    return f'<?xml version="1.0"?><rss version="2.0"><channel>{items}</channel></rss>'


BAD_XML_BODY = '<?xml version="1.0"?><rss><channel><item><title>坏\x01字符</title>'
BAD_HTML_BODY = "<!doctype html><html><body><h1>502 Bad Gateway</h1></body></html>"


def setup(sources):
    tmp = tempfile.mkdtemp()
    doc = {"version": 1, "sources": sources}
    p = os.path.join(tmp, "profile.json")
    json.dump(doc, open(p, "w", encoding="utf-8"), ensure_ascii=False)
    prof = P.load(p)
    st = State(os.path.join(tmp, "state.db"))
    prof.sync(st)
    return prof, st, LocalOutbox(os.path.join(tmp, "outbox")), os.path.join(tmp, "b"), tmp


def text(path):
    with zipfile.ZipFile(path) as z:
        return "".join(z.read(n).decode("utf-8", "replace") for n in z.namelist() if n.endswith(".xhtml"))


def src(sid, name, feed):
    return {"source_id": sid, "name": name, "feed": feed,
            "window_hours": 24, "content_age_hours": 200}


@case
def one_bad_source_does_not_kill_the_issue():
    """坏源只损失自己：好的源照常出书，账只记好的那条。"""
    prof, st, dl, bdir, tmp = setup([src("s-good", "好源", GOOD),
                                     src("s-bad", "坏源", BAD_XML)])
    fetcher = Fetcher({GOOD: rss([("g1", "好源头条", 1)]), BAD_XML: BAD_XML_BODY})
    r = run(prof, st, "2026-03-05", fetcher, dl, bdir, "试刊", now=T0)
    assert r.result == "success", r
    body = text(r.files[0])
    assert "好源头条" in body, body[:400]
    assert "坏源" in body, "坏源必须在书里保留占位，不许静默消失"
    keys = st.delivered_keys("s-good", "1970-01-01T00:00:00+00:00")
    assert any("好源头条" not in k for k in keys) or keys, keys
    assert not st.delivered_keys("s-bad", "1970-01-01T00:00:00+00:00"), "坏源不许记成已推"
    st.close()


@case
def html_error_page_is_isolated_too():
    """服务器返回 HTML 错误页（最常见的"地址还在但内容没了"）也不许拖垮整期。"""
    prof, st, dl, bdir, tmp = setup([src("s-good", "好源", GOOD),
                                     src("s-bad", "坏源", BAD_HTML)])
    fetcher = Fetcher({GOOD: rss([("g1", "好源头条", 1)]), BAD_HTML: BAD_HTML_BODY})
    r = run(prof, st, "2026-03-05", fetcher, dl, bdir, "试刊", now=T0)
    assert r.result == "success", r
    assert "好源头条" in text(r.files[0])
    st.close()


@case
def all_sources_bad_fails_loudly_without_an_empty_book():
    """全源都失败才算整轮失败，而且不许产出一本空书。"""
    prof, st, dl, bdir, tmp = setup([src("s-bad1", "坏源一", BAD_XML),
                                     src("s-bad2", "坏源二", BAD_HTML)])
    fetcher = Fetcher({BAD_XML: BAD_XML_BODY, BAD_HTML: BAD_HTML_BODY})
    r = run(prof, st, "2026-03-05", fetcher, dl, bdir, "试刊", now=T0)
    assert r.result == "failed", r
    assert "全部源抓取失败" in r.reason, r.reason
    assert not os.path.exists(bdir) or not [f for f in os.listdir(bdir) if f.endswith(".epub")], \
        "全源失败不许留成品"
    st.close()


@case
def long_source_id_survives_redaction():
    """脱敏只打令牌，不许把台账里的 source_id 打成 ***：
    事故复盘时要能一眼看出是哪个源坏了。"""
    long_id = "note-noxussj-top-rss-feed"
    prof, st, dl, bdir, tmp = setup([src(long_id, "长 id 源", BAD_XML)])
    fetcher = Fetcher({BAD_XML: BAD_XML_BODY})
    r = run(prof, st, "2026-03-05", fetcher, dl, bdir, "试刊", now=T0)
    assert r.result == "failed", r
    assert long_id in r.reason, f"源 id 被脱敏打成 ***：{r.reason}"
    assert "token=" not in r.reason
    st.close()


@case
def real_token_is_still_masked():
    """反过来：真令牌形态必须照样打成 ***，别为了保 id 泄了密钥。"""
    from ke3.capture import redact
    assert redact("https://x.invalid/f?token=abcdef123456&a=1").endswith("token=***&a=1")
    secret = "a" * 40
    assert "***" in redact(f"boom {secret}") and secret not in redact(f"boom {secret}")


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
