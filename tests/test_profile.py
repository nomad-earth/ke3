"""profile 夹具：空 profile 必须起不来，profile 不能变成 core 的 if 后门。"""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ke3 import profile as P
from ke3.state import State

CASES = []


def case(fn):
    CASES.append(fn)
    return fn


def _write(doc) -> str:
    fd, path = tempfile.mkstemp(suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False)
    return path


def _base(sources):
    return {"version": 1, "defaults": {"window_hours": 24}, "sources": sources}


FAKE = {"source_id": "demo-a", "name": "示例甲", "feed": "https://example.invalid/a.xml"}


@case
def empty_profile_refuses_to_start():
    """空 profile：必须报「无源可跑」，不许静默空跑。"""
    prof = P.load(_write(_base([])))
    try:
        prof.require_runnable()
    except P.NoSourcesError as e:
        assert "无源可跑" in str(e)
        return
    raise AssertionError("空 profile 竟然启动了")


@case
def all_paused_is_also_no_sources():
    """全是 paused/dropped 也算无源可跑。"""
    prof = P.load(_write(_base([{**FAKE, "status": "paused"}])))
    try:
        prof.require_runnable()
    except P.NoSourcesError:
        return
    raise AssertionError("全 paused 竟然启动了")


@case
def missing_feed_rejected():
    doc = _base([{"source_id": "demo-b", "name": "缺地址"}])
    try:
        P.load(_write(doc))
    except P.ProfileError as e:
        assert "feed" in str(e)
        return
    raise AssertionError("缺 feed 竟然通过")


@case
def unknown_field_rejected():
    """表外字段要报错：想加开关必须先改 schema。"""
    doc = _base([{**FAKE, "translate_body": True}])
    try:
        P.load(_write(doc))
    except P.ProfileError as e:
        assert "表外字段" in str(e)
        return
    raise AssertionError("表外字段竟然通过")


@case
def duplicate_active_feed_rejected():
    """同址两条 active，进库之前就要拦（I3 前移）。"""
    doc = _base([FAKE, {**FAKE, "source_id": "demo-a2", "feed": "http://www.example.invalid/a.xml/"}])
    try:
        P.load(_write(doc))
    except P.ProfileError as e:
        assert "I3" in str(e)
        return
    raise AssertionError("同址重复竟让进库")


@case
def good_profile_syncs_and_is_idempotent():
    """正常 profile：进库后无违规，且跑两次指纹一致。"""
    prof = P.load(_write(_base([FAKE, {"source_id": "demo-c", "name": "示例丙",
                                       "feed": "https://example.invalid/c.xml",
                                       "group": "甲板/子栏", "status": "paused",
                                       "note": "暂不需要"}])))
    prof.require_runnable()
    db = tempfile.mktemp(suffix=".db")
    st = State(db)
    prof.sync(st)
    assert st.violations() == [], st.violations()
    fp1 = st.fingerprint()
    prof.sync(st)
    assert st.fingerprint() == fp1, "第二次 sync 改动了状态，幂等性破"
    assert prof.check(st) == [], prof.check(st)
    st.close()


@case
def account_drift_is_reported():
    """库里有、profile 没有的 active 源＝账外订阅，必须报出来。"""
    prof = P.load(_write(_base([FAKE])))
    db = tempfile.mktemp(suffix=".db")
    st = State(db)
    prof.sync(st)
    st.apply([{"op": "add_source", "source_id": "ghost", "name": "幽灵源",
               "feed": "https://example.invalid/ghost.xml"}])
    bad = prof.check(st)
    assert any("账外订阅：ghost" in b for b in bad), bad
    st.close()


@case
def dropped_source_stays_on_record():
    """dropped 不删行：人还在账上，只是不跑。"""
    prof = P.load(_write(_base([FAKE, {"source_id": "demo-d", "name": "旧源",
                                       "feed": "https://example.invalid/d.xml",
                                       "status": "dropped", "note": "内容停了"}])))
    db = tempfile.mktemp(suffix=".db")
    st = State(db)
    prof.sync(st)
    assert [s["source_id"] for s in prof.active] == ["demo-a"]
    row = st.get("demo-d")
    assert row is not None and row["status"] == "dropped", row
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
