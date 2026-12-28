"""状态层：唯一写入口。别处一律只读。

设计约束（来自旧项目踩过的坑，见 docs/01_内核契约.md）：
1. 不许删行 —— 只有 active/paused/dropped 三种 status 迁移
2. 不许按名字删除 —— 只认 source_id
3. apply 必须幂等 —— 同一批 ops 跑两次，状态不差一位
4. 不许有第二个写入口 —— 任何脚本改动库都只能生成 ops 交给 apply
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

STATUSES = ("active", "paused", "dropped")

SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (
  source_id TEXT PRIMARY KEY,
  status    TEXT NOT NULL CHECK (status IN ('active','paused','dropped')),
  name      TEXT NOT NULL DEFAULT '',
  feed      TEXT NOT NULL DEFAULT '',
  variant   TEXT NOT NULL DEFAULT '',
  grp       TEXT NOT NULL DEFAULT '',
  added_at  TEXT NOT NULL DEFAULT '',
  note      TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS delivered (
  source_id    TEXT NOT NULL,
  item_key     TEXT NOT NULL,
  delivered_at TEXT NOT NULL,
  issue_id     TEXT NOT NULL,
  PRIMARY KEY (source_id, item_key)
);
CREATE TABLE IF NOT EXISTS pending (
  issue_id   TEXT NOT NULL,
  source_id  TEXT NOT NULL,
  item_key   TEXT NOT NULL,
  staged_at  TEXT NOT NULL,
  PRIMARY KEY (source_id, item_key)
);
CREATE TABLE IF NOT EXISTS issues (
  issue_id TEXT PRIMARY KEY,
  built_at TEXT NOT NULL DEFAULT '',
  files    TEXT NOT NULL DEFAULT '',
  status   TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS runs (
  run_id   TEXT PRIMARY KEY,
  started  TEXT NOT NULL DEFAULT '',
  finished TEXT NOT NULL DEFAULT '',
  stage    TEXT NOT NULL DEFAULT '',
  result   TEXT NOT NULL DEFAULT '',
  reason   TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS changelog (
  seq       INTEGER PRIMARY KEY AUTOINCREMENT,
  at        TEXT NOT NULL,
  source_id TEXT NOT NULL,
  op        TEXT NOT NULL,
  before    TEXT NOT NULL DEFAULT '',
  after     TEXT NOT NULL DEFAULT ''
);
"""


class ContractError(Exception):
    """违反契约。宁可显式失败，不许静默容忍。"""


def norm_feed(url: str) -> str:
    """只用于对账的规范化，绝不回写实际抓取 URL。"""
    u = (url or "").strip().lower()
    for p in ("https://", "http://"):
        if u.startswith(p):
            u = u[len(p):]
    if u.startswith("www."):
        u = u[4:]
    return u.rstrip("/")


class State:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.conn = sqlite3.connect(self.path)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    # ---------- 只读 ----------
    def sources(self) -> list[dict]:
        return [dict(r) for r in self.conn.execute("SELECT * FROM sources ORDER BY source_id")]

    def get(self, source_id: str) -> dict | None:
        r = self.conn.execute("SELECT * FROM sources WHERE source_id=?", (source_id,)).fetchone()
        return dict(r) if r else None

    def active_feeds(self) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for r in self.conn.execute("SELECT source_id, feed FROM sources WHERE status='active'"):
            out.setdefault(norm_feed(r["feed"]), []).append(r["source_id"])
        return out

    def delivered_keys(self, source_id: str, since: str | None = None) -> set[str]:
        """已推条目。只读，供去重用（B4）。

        账是永久的，不按时间切：一条发出去过就永远不再发。
        曾经按 `delivered_at>=since` 过滤，而 since 取的是「上一轮跑完的时间」，
        必然晚于本轮记账时间，正好把刚发出去的条目切在窗外 → 第二天整批重发。
        since 参数保留只为兼容旧调用，传了也不参与筛选。
        """
        rows = self.conn.execute(
            "SELECT item_key FROM delivered WHERE source_id=?", (source_id,)
        )
        return {r["item_key"] for r in rows}

    def thread_keys(self, source_id: str) -> set[str]:
        """已覆盖过的帖子（含 pending）。旧帖不再追踪，所以不设时间窗。"""
        out = set()
        for r in self.conn.execute("SELECT item_key FROM delivered WHERE source_id=?", (source_id,)):
            out.add(r["item_key"].split("::")[0])
        for r in self.conn.execute("SELECT item_key FROM pending WHERE source_id=?", (source_id,)):
            out.add(r["item_key"].split("::")[0])
        return out

    def pending_keys(self, source_id: str) -> set[str]:
        """已装进某本、但还没确认发出去（sending 中断）的条目。去重要把它们也算成已占位。"""
        rows = self.conn.execute(
            "SELECT item_key FROM pending WHERE source_id=?", (source_id,))
        return {r["item_key"] for r in rows}

    def pending_count(self, issue_id: str) -> int:
        return self.conn.execute(
            "SELECT COUNT(*) AS n FROM pending WHERE issue_id=?", (issue_id,)).fetchone()["n"]

    def issue_state(self, issue_id: str) -> dict | None:
        """这一期现在是什么状态：open/sending/delivered/partial。只读。"""
        r = self.conn.execute(
            "SELECT issue_id, built_at, files, status FROM issues WHERE issue_id=?", (issue_id,)
        ).fetchone()
        return dict(r) if r else None

    def last_complete_send(self) -> str | None:
        """上一次「完整发送」的时间。窗口起点只由它推进，不由墙钟推。
        partial（只发出去一部分册）不算完整发送，不许推进水位。"""
        r = self.conn.execute(
            "SELECT MAX(finished) AS f FROM runs WHERE stage='deliver' AND result='success'"
        ).fetchone()
        return r["f"] if r and r["f"] else None

    def has_run(self, run_id: str) -> bool:
        return self.conn.execute("SELECT 1 FROM runs WHERE run_id=?", (run_id,)).fetchone() is not None

    def fingerprint(self) -> str:
        """四张表的稳定快照，用于幂等性断言。"""
        payload = {
            t: [dict(r) for r in self.conn.execute(f"SELECT * FROM {t} ORDER BY 1,2")]
            for t in ("sources", "delivered", "issues", "runs")
        }
        return json.dumps(payload, ensure_ascii=False, sort_keys=True)

    # ---------- 唯一写入口 ----------
    def apply(self, ops: Iterable[dict[str, Any]]) -> None:
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.conn:  # 单事务：要么全成，要么全不成
            for op in ops:
                kind = op.get("op")
                if kind == "add_source":
                    self._add(op, now)
                elif kind == "set_status":
                    self._set_status(op, now)
                elif kind == "mark_delivered":
                    self._mark_delivered(op, now)
                elif kind == "open_issue":
                    self.conn.execute(
                        "INSERT OR IGNORE INTO issues(issue_id, built_at, files, status) VALUES(?,?,?,?)",
                        (op["issue_id"], op.get("built_at", now), "", op.get("status", "open")),
                    )
                elif kind == "stage_items":
                    iid = op["issue_id"]
                    for it in op["items"]:
                        self.conn.execute(
                            "INSERT OR IGNORE INTO pending(issue_id, source_id, item_key, staged_at)"
                            " VALUES(?,?,?,?)", (iid, it["source_id"], it["item_key"], now))
                elif kind == "commit_issue":
                    iid = op["issue_id"]
                    at = op.get("delivered_at") or now
                    rows = list(self.conn.execute(
                        "SELECT source_id, item_key FROM pending WHERE issue_id=?", (iid,)))
                    for r in rows:
                        self.conn.execute(
                            "INSERT OR IGNORE INTO delivered(source_id, item_key, delivered_at, issue_id)"
                            " VALUES(?,?,?,?)", (r["source_id"], r["item_key"], at, iid))
                    self.conn.execute("DELETE FROM pending WHERE issue_id=?", (iid,))
                elif kind == "release_issue":
                    # 成品没了而账上说已发：把这一期的记账整体退回，允许重抓重发。
                    # 只退这一期，别的期不受影响。
                    iid = op["issue_id"]
                    self.conn.execute("DELETE FROM delivered WHERE issue_id=?", (iid,))
                    self.conn.execute("DELETE FROM pending WHERE issue_id=?", (iid,))
                    self.conn.execute("DELETE FROM issues WHERE issue_id=?", (iid,))
                elif kind == "update_issue":
                    self.conn.execute(
                        "INSERT INTO issues(issue_id, built_at, files, status) VALUES(?,?,?,?)"
                        " ON CONFLICT(issue_id) DO UPDATE SET"
                        " status=excluded.status, files=excluded.files,"
                        " built_at=CASE WHEN excluded.built_at='' THEN issues.built_at"
                        "               ELSE excluded.built_at END",
                        (op["issue_id"], op.get("built_at", ""), op.get("files", ""),
                         op.get("status", "open")),
                    )
                elif kind == "close_issue":
                    self.conn.execute(
                        "UPDATE issues SET status=?, files=? WHERE issue_id=?",
                        (op.get("status", "delivered"), op.get("files", ""), op["issue_id"]),
                    )
                elif kind == "log_run":
                    self.conn.execute(
                        "INSERT OR REPLACE INTO runs(run_id, started, finished, stage, result, reason)"
                        " VALUES(?,?,?,?,?,?)",
                        (op["run_id"], op.get("started", now), op.get("finished", now),
                         op.get("stage", ""), op["result"], op.get("reason", "")),
                    )
                else:
                    raise ContractError(f"未知 op：{kind}（内核只有这几种写法）")
            self._raise_if_violated()

    def _log(self, at: str, source_id: str, op: str, before: str, after: str) -> None:
        self.conn.execute(
            "INSERT INTO changelog(at, source_id, op, before, after) VALUES(?,?,?,?,?)",
            (at, source_id, op, before, after),
        )

    def _add(self, op: dict, now: str) -> None:
        sid = op["source_id"]
        if not sid:
            raise ContractError("source_id 不许为空")
        cur = self.get(sid)
        row = {
            "status": op.get("status", "active"),
            "name": op.get("name", ""),
            "feed": op.get("feed", ""),
            "variant": op.get("variant", ""),
            "grp": op.get("grp", ""),
            "added_at": op.get("added_at", now),
            "note": op.get("note", ""),
        }
        if row["status"] not in STATUSES:
            raise ContractError(f"非法 status：{row['status']}")
        if cur is None:
            self.conn.execute(
                "INSERT INTO sources(source_id,status,name,feed,variant,grp,added_at,note)"
                " VALUES(?,?,?,?,?,?,?,?)",
                (sid, row["status"], row["name"], row["feed"], row["variant"],
                 row["grp"], row["added_at"], row["note"]),
            )
            self._log(now, sid, "add", "", json.dumps(row, ensure_ascii=False))
            return
        # 已存在：字段变了才算变更；没变就是空操作（幂等）
        changed = {k: v for k, v in row.items() if cur.get(k) != v and k != "added_at"}
        if changed:
            self.conn.execute(
                "UPDATE sources SET " + ",".join(f"{k}=?" for k in changed) + " WHERE source_id=?",
                (*changed.values(), sid),
            )
            self._log(now, sid, "update", json.dumps({k: cur.get(k) for k in changed}, ensure_ascii=False),
                      json.dumps(changed, ensure_ascii=False))

    def _set_status(self, op: dict, now: str) -> None:
        sid, st = op["source_id"], op["status"]
        if st not in STATUSES:
            raise ContractError(f"非法 status：{st}")
        cur = self.get(sid)
        if cur is None:
            raise ContractError(f"不存在的 source_id：{sid}（不许用删除表达意图，只许改 status）")
        if cur["status"] == st:
            return  # 幂等
        self.conn.execute("UPDATE sources SET status=?, note=? WHERE source_id=?",
                          (st, op.get("note", cur["note"]), sid))
        self._log(now, sid, "status", cur["status"], st)

    def _mark_delivered(self, op: dict, now: str) -> None:
        self.conn.execute(
            "INSERT OR IGNORE INTO delivered(source_id,item_key,delivered_at,issue_id) VALUES(?,?,?,?)",
            (op["source_id"], op["item_key"], op.get("delivered_at", now), op.get("issue_id", "")),
        )

    # ---------- 不变式 ----------
    def violations(self) -> list[str]:
        bad: list[str] = []
        # I2：库里每条订阅都能在 sources 找到（这里以 sources 内部一致性代替运行库对账）
        for r in self.conn.execute("SELECT source_id FROM delivered WHERE source_id NOT IN (SELECT source_id FROM sources)"):
            bad.append(f"I2 已推记录指向不存在的源：{r['source_id']}")
        # I3：同一规范化 feed 只允许一条 active
        for feed, sids in self.active_feeds().items():
            if feed and len(sids) > 1:
                bad.append(f"I3 同址重复 active：{feed} → {', '.join(sids)}")
        # 空 feed 的 active 源
        for r in self.conn.execute("SELECT source_id FROM sources WHERE status='active' AND feed=''"):
            bad.append(f"active 源没有 feed：{r['source_id']}")
        return bad

    def _raise_if_violated(self) -> None:
        bad = self.violations()
        if bad:
            raise ContractError("；".join(bad))

    def close(self) -> None:
        self.conn.close()
