"""命令行入口：内核唯一对外的手。没有第三条路径。"""
from __future__ import annotations

import argparse
import sys

from .capture import Fetcher
import os

from .deliver import LocalOutbox, SmtpOutbox
from .profile import load
from .runner import run
from .state import State


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="ke3", description="抓取 → 装配 → 投递 → 记账")
    ap.add_argument("--profile", required=True, help="profile.json 路径（唯一允许出现源名的地方）")
    ap.add_argument("--state", default="state.db")
    ap.add_argument("--issue", required=True, help="期号，北京时间日期 YYYY-MM-DD")
    ap.add_argument("--build-dir", default="build")
    ap.add_argument("--outbox", default="outbox")
    ap.add_argument("--log-dir", default="logs")
    ap.add_argument("--book", default="KindleAir", help="刊名（也是 EPUB 文件名的一部分）")
    ap.add_argument("--deliver", choices=("auto", "outbox", "smtp"), default="auto",
                    help="auto：有 KE3_SMTP_HOST 就真发信，否则落本地发件箱")
    ap.add_argument("--workers", type=int, default=6,
                    help="并发抓取源数（源上千时串行跑不完；1 = 串行）")
    ap.add_argument("--items-per-volume", type=int, default=60,
                    help="每册最多多少条（超过就分册；0 = 不分册）")
    a = ap.parse_args(argv)

    prof = load(a.profile)
    st = State(a.state)
    prof.sync(st)                       # 导源：profile → 状态层
    mode = a.deliver
    if mode == "auto":
        mode = "smtp" if os.environ.get("KE3_SMTP_HOST", "").strip() else "outbox"
    delivery = SmtpOutbox() if mode == "smtp" else LocalOutbox(a.outbox)
    print(f"投递方式：{mode}")
    r = run(prof, st, a.issue, Fetcher(), delivery, a.build_dir, a.book, a.log_dir,
            items_per_volume=a.items_per_volume or None, workers=a.workers)
    print(f"[{r.result}] {r.reason}")
    st.close()
    return 0 if r.result == "success" else 2


if __name__ == "__main__":
    sys.exit(main())
