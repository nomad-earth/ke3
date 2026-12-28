"""状态层夹具：不测"能跑"，只测契约里的不变式。

I1 幂等 / I2 无账外 / I3 无同址重复 active / 加上"不许删行""不许按名字删"。
跑法：python3 tests/test_state.py
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from ke3.state import State, ContractError, norm_feed  # noqa: E402

ok, fail = 0, 0


def check(name, cond, detail=""):
    global ok, fail
    if cond:
        ok += 1
        print(f"  PASS {name}")
    else:
        fail += 1
        print(f"  FAIL {name} {detail}")


def fresh():
    d = tempfile.mkdtemp()
    return State(Path(d) / "ke.db")


def t_idempotent():
    print("I1 幂等：同一批 ops 跑两次，状态不差一位")
    s = fresh()
    ops = [
        {"op": "add_source", "source_id": "sznews", "name": "深圳新闻", "feed": "https://www.sznews.com/rss.xml"},
        {"op": "add_source", "source_id": "cma", "name": "气象重要天气", "feed": "https://www.cma.gov.cn/rss.xml"},
        {"op": "set_status", "source_id": "cma", "status": "paused"},
        {"op": "mark_delivered", "source_id": "sznews", "item_key": "guid-1", "issue_id": "2026-12-28"},
    ]
    s.apply(ops)
    fp1 = s.fingerprint()
    s.apply(ops)
    check("两次结果一致", s.fingerprint() == fp1)


def t_no_delete():
    print("不许删行：只许 status 迁移")
    s = fresh()
    s.apply([{"op": "add_source", "source_id": "a", "feed": "https://a.example/rss"}])
    s.apply([{"op": "set_status", "source_id": "a", "status": "dropped"}])
    check("行还在，status=dropped", s.get("a")["status"] == "dropped")
    try:
        s.apply([{"op": "delete_source", "source_id": "a"}])
        check("删除 op 被拒", False)
    except ContractError:
        check("删除 op 被拒", True)
    try:
        s.apply([{"op": "set_status", "source_id": "ghost", "status": "dropped"}])
        check("对不存在的源改状态被拒", False)
    except ContractError:
        check("对不存在的源改状态被拒", True)


def t_same_host_dup():
    print("I3 同址重复：同规范化地址不能有两条 active")
    s = fresh()
    try:
        s.apply([{"op": "add_source", "source_id": "x1", "feed": "https://www.example.com/feed/"},
                 {"op": "add_source", "source_id": "x2", "feed": "http://example.com/feed"}])
        check("被当场拒绝", False, "居然没报 I3")
    except ContractError as e:
        check("被当场拒绝", "I3" in str(e))
        check("整批回滚，x2 没落库", s.get("x2") is None and s.get("x1") is None)


def t_same_host_ok_when_one_paused():
    print("I3 允许一条 active + 一条 paused")
    s = fresh()
    s.apply([
        {"op": "add_source", "source_id": "y1", "feed": "https://www.example.com/feed/"},
        {"op": "add_source", "source_id": "y2", "feed": "http://example.com/feed", "status": "paused"},
    ])
    check("不报违规", s.violations() == [])


def t_by_name_not_allowed():
    print("不许按名字删除：同名两条只改一条，另一条必须还在")
    s = fresh()
    s.apply([{"op": "add_source", "source_id": "appinn_769", "name": "小众软件（Appinn 镜像）", "feed": "https://a.example/f"},
             {"op": "add_source", "source_id": "appinn_772", "name": "小众软件（Appinn 镜像）", "feed": "https://b.example/f"},
             {"op": "set_status", "source_id": "appinn_772", "status": "dropped"}])
    rows = [r for r in s.sources() if r["name"] == "小众软件（Appinn 镜像）"]
    check("两条都还在", len(rows) == 2)
    check("只有 772 被 dropped", s.get("appinn_772")["status"] == "dropped" and s.get("appinn_769")["status"] == "active")


def t_ghost_subscription():
    print("I2 账外：已推记录指向不存在的源必须报错")
    s = fresh()
    s.apply([{"op": "add_source", "source_id": "z", "feed": "https://z.example/rss"}])
    s.conn.execute("INSERT INTO delivered(source_id,item_key,delivered_at,issue_id) VALUES('ghost','k','t','i')")
    check("被 violations 抓到", any("I2" in v for v in s.violations()))


def t_norm():
    print("规范化和实际 URL 分离")
    check("同址归一", norm_feed("https://www.Example.com/feed/") == norm_feed("http://example.com/feed"))
    check("子路径不算同址", norm_feed("https://example.com/a") != norm_feed("https://example.com/b"))


def t_fail_explicit():
    print("I7 失败显式：日志里 stage 失败必须 result=failed")
    s = fresh()
    s.apply([{"op": "log_run", "run_id": "r1", "stage": "capture", "result": "failed", "reason": "抓到 0 条"}])
    row = s.conn.execute("SELECT * FROM runs WHERE run_id='r1'").fetchone()
    check("记录如实", row["result"] == "failed" and "0 条" in row["reason"])


for fn in (t_idempotent, t_no_delete, t_same_host_dup, t_same_host_ok_when_one_paused,
           t_by_name_not_allowed, t_ghost_subscription, t_norm, t_fail_explicit):
    fn()

print(f"\n合计 {ok} 项通过，{fail} 项失败")
sys.exit(1 if fail else 0)
