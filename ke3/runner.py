"""编排层：capture → 去重 → build → deliver → 记账。内核唯一的一条主流程。"""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse
from pathlib import Path

from .build import build_books, build_epub
from .capture import CaptureError, Fetcher, capture, redact
from .state import ContractError, State


class RunResult:
    def __init__(self, run_id: str, result: str, reason: str = "", files: list[str] | None = None):
        self.run_id, self.result, self.reason = run_id, result, reason
        self.files = files or []

    def __repr__(self) -> str:
        return f"RunResult({self.run_id}, {self.result}, {self.reason!r}, {self.files})"


def _run_id(now: datetime) -> str:
    return now.strftime("%Y%m%dT%H%M%S%f")   # 到微秒：同秒两次运行也不许互相覆盖


def _write_log(log_dir, rid: str, stage: str, result: str, reason: str, keep=()) -> None:
    if not log_dir:
        return
    d = Path(log_dir)
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{rid}.log").write_text(f"{stage} {result}: {redact(reason, keep=keep)}\n", encoding="utf-8")


def _parse_pub(s: str) -> datetime | None:
    """尽力解析发布时间；解析不出来就当没有日期。"""
    if not s:
        return None
    s = s.strip()
    for fmt in ("%a, %d %b %Y %H:%M:%S %z", "%a, %d %b %Y %H:%M:%S %Z",
                "%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(s, fmt)
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    try:  # 收尾兜一层 ISO 变体
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _files_field(paths: list[str]) -> str:
    return json.dumps(paths, ensure_ascii=False)


def _files_from(field: str) -> list[str]:
    """issues.files 是 JSON 数组；早期单册行是裸路径，兼容读。"""
    if not field:
        return []
    try:
        v = json.loads(field)
        return [str(x) for x in v] if isinstance(v, list) else [field]
    except (ValueError, TypeError):
        return [field]


def run(profile, state: State, issue_id: str, fetcher: Fetcher, delivery,
        build_dir: str | Path, book_name: str, log_dir: str | Path | None = None,
        now: datetime | None = None, items_per_volume: int | None = 60,
        workers: int | None = 6) -> RunResult:
    now = now or datetime.now(timezone.utc)
    rid = _run_id(now)
    base, n = rid, 2
    while state.has_run(rid):      # 同一毫秒重放也不许互相覆盖
        rid, n = f"{base}-{n}", n + 1
    started = now.isoformat(timespec="seconds")
    notes: list[str] = []
    ids = [s["source_id"] for s in profile.active]   # 源 id 不当密，脱敏时保留

    def _fail(stage: str, reason: str) -> RunResult:
        reason = redact(reason, keep=ids)
        state.apply([{"op": "log_run", "run_id": rid, "started": started,
                      "finished": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                      "stage": stage, "result": "failed", "reason": reason}])
        _write_log(log_dir, rid, stage, "failed", reason, keep=ids)
        return RunResult(rid, "failed", reason)

    # 0. 启动前硬检查：没源不跑；库里有账外源/地址漂移不跑
    try:
        profile.require_runnable()
    except Exception as e:
        return _fail("preflight", str(e))
    drift = profile.check(state)
    if drift:
        return _fail("preflight", "；".join(drift))

    # 0.5 同一期只许有一本书：已发完就复用，半途就复用半成品，绝不重开一本新的
    prev = state.issue_state(issue_id)
    # 复用前必须确认成品还在：账上写着「已发」，但 build 目录被清过（换封面、重装、
    # 手工归档都会发生），此时直接复用等于本轮悄悄不投递却报 success。
    _prev_files = _files_from(prev["files"]) if prev and prev["files"] else []
    if prev and prev["status"] in ("delivered", "partial") and _prev_files \
            and not all(Path(f).exists() for f in _prev_files):
        state.apply([{"op": "release_issue", "issue_id": issue_id},
                     {"op": "log_run", "run_id": rid, "started": started,
                      "finished": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                      "stage": "reuse", "result": "success",
                      "reason": "成品文件已不在，本期记账退回并重新生成"}])
        prev = None
    if prev and prev["status"] in ("delivered", "partial") and prev["files"]:
        reason = f"复用成品：{issue_id} 已于此前完成（{prev['status']}），本轮不重抓、不重生成"
        state.apply([{"op": "log_run", "run_id": rid, "started": started,
                      "finished": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                      "stage": "reuse", "result": "success", "reason": reason}])
        _write_log(log_dir, rid, "reuse", "success", reason)
        return RunResult(rid, "success", reason, _files_from(prev["files"]))
    reuse_files = _files_from(prev["files"]) if prev and prev["status"] == "sending" else []
    reuse_files = [f for f in reuse_files if Path(f).exists()]
    reuse_file = reuse_files[0] if len(reuse_files) == 1 else ""

    # 1. 抓取
    # 单源故障隔离：一个源地址改错、返回 HTML 或坏 XML，只损失这个源，不许拖垮整期。
    # 只有「全部源都失败」才算整轮失败——那种情况本身就说明网络或配置坏了。
    collected: list[dict] = []
    src_errors: dict[str, str] = {}
    # 窗口起点：正常取「新近 N 小时」；上一轮失败积压时，起点回退到上次完整发送，
    # 不许把故障期间到货的条目当成旧闻丢掉。只由成功发送推进，partial 不推进。
    watermark = state.last_complete_send()
    wm = None
    if watermark:
        try:
            wm = datetime.fromisoformat(watermark)
        except ValueError:
            wm = None
    # 并发抓取：源上千个时串行跑不完一期（2353 个源串行 20s 超时就是十几个小时）。
    # 并发只影响"谁先抓到"，不影响结果集合：按 profile 原顺序回填。
    active = list(profile.active)

    def _fetch_one(src):
        try:
            return src, capture(src, fetcher), None
        except (CaptureError, Exception) as e:  # noqa: B014  解析器的锅也要隔离
            return src, None, str(e)

    workers = max(1, int(workers or 1))
    results: list = [None] * len(active)
    if workers == 1:
        results = [_fetch_one(src) for src in active]
    else:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            for i, r in enumerate(ex.map(_fetch_one, active)):
                results[i] = r
    for src, got, err in results:
        if err is not None:
            src_errors[src["source_id"]] = err
            continue
        if got["blocked"]:
            notes.append(f"{src['source_id']} 拦下疑似注入 {len(got['blocked'])} 条")
        items = got["items"]
        # B5：只收窗口内的新内容，防止"带 30 天历史的源"首次整段重推
        keep, old = [], 0
        cutoff = now - timedelta(hours=src["content_age_hours"])
        if wm is not None and wm < cutoff:
            cutoff = wm          # 故障积压：从上次成功那一刻起都算新
        for it in items:
            pub = _parse_pub(it.get("published", ""))
            if pub is not None and pub < cutoff:
                old += 1
                continue
            keep.append(it)
        if old:
            notes.append(f"{src['source_id']} 丢弃窗口外旧条目 {old} 条")
        if src.get("max_items") and len(keep) > src["max_items"]:
            notes.append(f"{src['source_id']} 按显式上限截到 {src['max_items']} 条")
            keep = keep[:src["max_items"]]
        if got["empty"]:
            notes.append(f"{src['source_id']} 本日 0 条（书里保留占位）")
        collected += keep

    if src_errors:
        if len(src_errors) >= len(profile.active):
            return _fail("capture", "全部源抓取失败：" +
                         "；".join(f"{k}：{v}" for k, v in src_errors.items()))
        notes.append(f"源抓取失败 {len(src_errors)} 个（本轮跳过，书里保留占位）：" +
                     "；".join(f"{k}：{v}" for k, v in src_errors.items()))

    notes_skip: list[str] = []
    # 2. 去重：账本永久，不看时间窗（看时间窗就会把刚发的当成没发，第二天重推一遍）
    fresh: list[dict] = []
    for src in profile.active:
        seen = state.delivered_keys(src["source_id"]) | state.pending_keys(src["source_id"])
        covered_threads = state.thread_keys(src["source_id"])
        for it in collected:
            if it["source_id"] != src["source_id"]:
                continue
            if it.get("is_thread"):
                if it["thread"] in covered_threads:
                    notes_skip.append(f'{src["source_id"]} 旧帖 {it["thread"]} 不再追')
                    continue
            elif it["item_key"] in seen:
                continue
            fresh.append(it)
    if notes_skip:
        n_t = len(notes_skip)
        notes.append(f"旧帖不再追踪：跳过 {n_t} 条楼层")
    if not fresh:
        if reuse_file and Path(reuse_file).exists():
            try:
                receipt = delivery.deliver(Path(reuse_file), issue_id)
            except Exception as e:
                return _fail("deliver", str(e))
            reason = f"补发上次中断的成品 {Path(reuse_file).name}（{receipt['file']}）"
            try:
                state.apply([{"op": "commit_issue", "issue_id": issue_id,
                              "delivered_at": now.isoformat(timespec="seconds")},
                             {"op": "close_issue", "issue_id": issue_id, "status": "delivered",
                              "files": str(reuse_file)},
                             {"op": "log_run", "run_id": rid, "started": started,
                              "finished": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                              "stage": "deliver", "result": "success", "reason": reason}])
            except ContractError as e:
                return _fail("commit", str(e))
            _write_log(log_dir, rid, "deliver", "success", reason, keep=ids)
            return RunResult(rid, "success", reason, [str(reuse_file)])
        return _fail("dedup", "窗口内全是已推条目，本轮无新内容（不出一本空书）")
    # 无新增的源不许从书里消失：给占位条目（不进 delivered 账）
    has_fresh = {it["source_id"] for it in fresh}
    for src in profile.active:
        if src["source_id"] not in has_fresh:
            err = src_errors.get(src["source_id"])
            body = (f"该源本轮抓取失败，未纳入：{err}" if err
                    else "该源今日没有新内容（0 条，或窗口内均已推送）。")
            fresh.append({"source_id": src["source_id"],
                          "item_key": f"placeholder:{issue_id}:{src['source_id']}",
                          "title": f"{src['name']}：本日无新增" if not err else f"{src['name']}：本轮抓取失败",
                          "body": body,
                          "placeholder": True})

    # 3. 装配：板块归属来自 profile 的 group，父子用 "/" 分层
    buckets: dict[str, dict] = {}
    # 没有 group 的源若同名（旧版 769/772），不许并成一块：各自独立成块，后面靠域名区分
    bare_names = [s["name"] for s in profile.active if not s["grp"]]
    for src in profile.active:
        path = [p.strip() for p in (src["grp"] or src["name"]).split("/") if p.strip()]
        key = "/".join(path)
        if not src["grp"] and bare_names.count(src["name"]) > 1:
            key = f'{key}\x00{src["source_id"]}'
            path = path[:-1] + [src["name"]]
        if src.get("volume"):
            key = f'vol{src["volume"]}\x00{key}'      # 分卷：同一板块在不同卷里必须各自成块
        buckets.setdefault(key, {"name": path[-1], "parent": "/".join(path[:-1]),
                                 "full": " / ".join(path),
                                 "name_en": src["name_en"], "volume": src.get("volume", ""),
                                 "domain": urlparse(src["feed"]).hostname or "", "items": []})
    for it in fresh:
        src = next(s for s in profile.active if s["source_id"] == it["source_id"])
        path = [p.strip() for p in (src["grp"] or src["name"]).split("/") if p.strip()]
        key = "/".join(path)
        if not src["grp"] and bare_names.count(src["name"]) > 1:
            key = f'{key}\x00{src["source_id"]}'
        if src.get("volume"):
            key = f'vol{src["volume"]}\x00{key}'
        buckets[key]["items"].append(it)
    sections = [b for b in buckets.values() if b["items"]]
    # 断言：装进书里的条目数必须等于收集到的条目数，分册也不许静默丢源
    n_in_book = sum(len(b["items"]) for b in sections)
    if n_in_book != len(fresh):
        return _fail("build", f"条目丢失：收集 {len(fresh)} 条，入书 {n_in_book} 条")
    if reuse_file and Path(reuse_file).exists() and not fresh:
        epub = Path(reuse_file)
        notes.append("复用上次中断的半成品，不重新生成")
    else:
        if reuse_file:
            notes.append(f"上次中断留下的成品 {Path(reuse_file).name} 与本次内容不一致，本次重新生成")
        # 分卷：profile 给了 volume 的源按卷各自成书；没给就沿用「一期一书/按条数切册」
        vols: list[str] = []
        for b in sections:
            v = str(b.get("volume") or "")
            if v and v not in vols:
                vols.append(v)
        try:
            if vols:
                epubs = []
                # 每卷各调一次 build_books，必须把「在整期里第几册、共几册」传进去，
                # 否则装配层每次只看到一册，封面/书名里的卷号全是 1/1。
                order = sorted(vols, key=lambda x: (0, int(x)) if x.isdigit() else (1, x))
                for i, v in enumerate(order, 1):
                    secs = [b for b in sections if str(b.get("volume") or "") == v]
                    epubs += build_books(issue_id, f"{book_name}-卷{v}", secs,
                                         build_dir, items_per_volume,
                                         volume_no=i, volume_total=len(order))
            else:
                epubs = build_epub(issue_id, book_name, sections, build_dir, items_per_volume)
        except Exception as e:
            return _fail("build", str(e))
        epub = epubs[0]

    # 3.5 先落库：这一期在发 + 这批条目已占位（pending）。崩在中途，下一轮认得出这本、
    #     不会因为这些条目"没记账"而重抓重发，也不会凭空多出一本内容和它不一样的书。
    try:
        state.apply([{"op": "stage_items", "issue_id": issue_id,
                      "items": [{"source_id": it["source_id"], "item_key": it["item_key"]}
                                for it in fresh if not it.get("placeholder")]},
                     {"op": "update_issue", "issue_id": issue_id, "status": "sending",
                      "files": _files_field([str(p) for p in epubs]),
                      "built_at": now.isoformat(timespec="seconds")}])
    except ContractError as e:
        return _fail("precommit", str(e))

    # 4. 投递：逐册投。中途中止 → 记 partial，已发出的册必须如实落库，不许当成没发
    sent: list[str] = []
    receipt = None
    for p in epubs:
        try:
            receipt = delivery.deliver(p, issue_id)
            sent.append(str(p))
        except Exception as e:
            if sent:
                state.apply([{"op": "close_issue", "issue_id": issue_id, "status": "partial",
                              "files": _files_field(sent)},
                             {"op": "log_run", "run_id": rid, "started": started,
                              "finished": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                              "stage": "deliver", "result": "failed",
                              "reason": f"分册投递中断：已发 {len(sent)} 册，{Path(p).name} 失败：{e}"}])
                return RunResult(rid, "failed", f"部分成功（{len(sent)}/{len(epubs)} 册已发）：{e}", sent)
            return _fail("deliver", str(e))

    # 5. 记账（一次性提交）
    sent = [str(p) for p in epubs]
    reason = f"{len(fresh)} 条 → {len(epubs)} 册：" + "、".join(Path(p).name for p in epubs) + ("；" + "；".join(notes) if notes else "")
    ops = [{"op": "commit_issue", "issue_id": issue_id,
            "delivered_at": now.isoformat(timespec="seconds")},
           {"op": "close_issue", "issue_id": issue_id, "status": "delivered",
            "files": _files_field(sent)},   # JSON 数组：下一轮复用要能直接打开
           {"op": "log_run", "run_id": rid, "started": started,
             "finished": datetime.now(timezone.utc).isoformat(timespec="seconds"),
             "stage": "deliver", "result": "success", "reason": redact(reason, keep=ids)}]
    try:
        state.apply(ops)
    except ContractError as e:
        return _fail("commit", str(e))
    _write_log(log_dir, rid, "deliver", "success", reason)
    return RunResult(rid, "success", redact(reason, keep=ids), sent)
