"""profile 加载与校验：core 不认识源名，只认识这份 JSON。

设计要点（见 docs/03_profile_schema.md）：
1. 字段白名单 —— 表外字段直接报错，防 profile 变成 core 的 if 后门
2. 空 profile 启动必须报「无源可跑」，不许静默跑出一期空书
3. 同址 active 重复在进库之前就拦掉（I3 前移）
4. profile 是唯一权威账：库里多出来的 active 源就是账外订阅（I2）
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from .state import State, norm_feed

SID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,63}$")
STATUSES = ("active", "paused", "dropped")
DEFAULT_WINDOW = 720   # 去重账本保留期：契约 I4 的 30 天
DEFAULT_AGE = 24       # 只收多新的内容：契约 B5 的 24 小时（与去重窗口是两件事，别混用）

ALLOWED = {
    "source_id", "name", "name_en", "feed", "variant",
    "group", "volume", "status", "window_hours", "content_age_hours", "max_items", "note",
}
REQUIRED = ("source_id", "name", "feed")


class ProfileError(Exception):
    """profile 不合法。宁可起不来，不许带病上线。"""


class NoSourcesError(ProfileError):
    """profile 里没有可跑的源。"""


def _check_source(raw: dict, defaults: dict) -> dict:
    if not isinstance(raw, dict):
        raise ProfileError(f"一条源必须是对象：{raw!r}")
    unknown = set(raw) - ALLOWED
    if unknown:
        raise ProfileError(f"profile 出现表外字段：{sorted(unknown)}（要加开关先改 schema）")
    missing = [k for k in REQUIRED if not str(raw.get(k, "")).strip()]
    if missing:
        raise ProfileError(f"缺少必填字段 {missing}：{raw.get('source_id') or raw!r}")

    sid = raw["source_id"]
    if not SID_RE.match(sid):
        raise ProfileError(f"source_id 不合规（小写字母/数字/-/_，2–64 位）：{sid}")
    feed = raw["feed"].strip()
    if not feed.startswith(("http://", "https://")):
        raise ProfileError(f"feed 必须是 http(s) 地址：{sid} → {feed}")
    vol = raw.get("volume")
    if vol is not None and (not isinstance(vol, (int, str)) or str(vol).strip() == ""):
        raise ProfileError(f"volume 必须是整数或短字符串：{sid} → {vol!r}")
    status = raw.get("status", "active")
    if status not in STATUSES:
        raise ProfileError(f"非法 status：{sid} → {status}")
    wh = raw.get("window_hours", defaults.get("window_hours", DEFAULT_WINDOW))
    if not isinstance(wh, int) or wh < 24:
        raise ProfileError(f"window_hours 必须是 ≥24 的整数：{sid} → {wh}")
    age = raw.get("content_age_hours", defaults.get("content_age_hours", DEFAULT_AGE))
    if not isinstance(age, int) or not 1 <= age <= 720:
        raise ProfileError(f"content_age_hours 必须是 1–720 的整数：{sid} → {age}")
    mx = raw.get("max_items")          # 缺省＝不限。历史需求明确「24 小时有多少推多少」
    if mx is not None and (not isinstance(mx, int) or not 1 <= mx <= 5000):
        raise ProfileError(f"max_items 只能是空（不限）或 1–5000 的整数：{sid} → {mx}")
    return {
        "source_id": sid,
        "name": raw["name"].strip(),
        "name_en": (raw.get("name_en") or "").strip(),
        "feed": feed,
        "variant": (raw.get("variant") or "").strip(),
        "grp": (raw.get("group") or "").strip(),
        "volume": "" if vol is None else str(vol).strip(),
        "status": status,
        "window_hours": wh,
        "content_age_hours": age,
        "max_items": mx,
        "note": (raw.get("note") or "").strip(),
    }


class Profile:
    def __init__(self, sources: dict[str, dict], defaults: dict):
        self.sources = sources
        self.defaults = defaults

    # ---------- 读 ----------
    @property
    def active(self) -> list[dict]:
        return [s for s in self.sources.values() if s["status"] == "active"]

    def require_runnable(self) -> None:
        if not self.active:
            raise NoSourcesError("无源可跑：profile 里没有任何 active 源，内核拒绝启动")

    # ---------- 进库 ----------
    def to_ops(self) -> list[dict]:
        """生成 ops 交给 state.apply —— 不许别处直接写库。"""
        return [{"op": "add_source", **s} for s in self.sources.values()]

    def sync(self, state: State) -> None:
        state.apply(self.to_ops())

    # ---------- 对账（I2） ----------
    def check(self, state: State) -> list[str]:
        """返回问题清单，空表示一致。库里有、profile 没有的 active 源＝账外订阅。"""
        bad: list[str] = []
        in_state = {r["source_id"]: r for r in state.sources()}
        for sid in in_state:
            if sid not in self.sources:
                bad.append(f"I2 账外订阅：{sid} 在库但不在 profile")
        for sid, s in self.sources.items():
            r = in_state.get(sid)
            if r is None:
                bad.append(f"I2 profile 里的源没进库：{sid}")
            elif r["status"] != s["status"]:
                bad.append(f"I2 状态不一致：{sid} 库={r['status']} profile={s['status']}")
            elif r["feed"] and r["feed"] != s["feed"]:
                bad.append(f"I2 地址漂移：{sid} 库={r['feed']} profile={s['feed']}（改址必须留变更记录）")
        return bad


def load(path: str | Path) -> Profile:
    p = Path(path)
    if not p.exists():
        raise ProfileError(f"profile 不存在：{p}")
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise ProfileError(f"profile 不是合法 JSON：{e}") from e
    if not isinstance(doc, dict):
        raise ProfileError("profile 顶层必须是对象")
    unknown_top = set(doc) - {"version", "defaults", "sources"}
    if unknown_top:
        raise ProfileError(f"profile 顶层出现表外字段：{sorted(unknown_top)}")
    if doc.get("version") != 1:
        raise ProfileError(f"未知 profile 版本：{doc.get('version')!r}（只认 1）")
    defaults = doc.get("defaults") or {}
    if not isinstance(defaults, dict):
        raise ProfileError("defaults 必须是对象")
    unknown_def = set(defaults) - {"window_hours", "content_age_hours", "max_items"}
    if unknown_def:
        raise ProfileError(f"defaults 出现表外字段：{sorted(unknown_def)}")

    raw_list = doc.get("sources")
    if raw_list is None or not isinstance(raw_list, list):
        raise ProfileError("sources 必须是数组")

    out: dict[str, dict] = {}
    for raw in raw_list:
        s = _check_source(raw, defaults)
        if s["source_id"] in out:
            raise ProfileError(f"source_id 重复：{s['source_id']}")
        out[s["source_id"]] = s

    # I3：同址 active 只许一条
    seen: dict[str, str] = {}
    for s in out.values():
        if s["status"] != "active":
            continue
        key = norm_feed(s["feed"])
        if key in seen:
            raise ProfileError(f"I3 同址重复 active：{seen[key]} 与 {s['source_id']} 都是 {key}")
        seen[key] = s["source_id"]

    return Profile(out, defaults)
