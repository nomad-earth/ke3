"""投递层：核心是「失败必须抛」，不许把没发出去写成发出去了。"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

from .capture import redact


class DeliveryError(Exception):
    """投递失败。必须抛，不许吞。"""


class LocalOutbox:
    """本地模拟投递：把 EPUB 落进发件箱目录并留回执。上线时换成真 SMTP，接口不变。"""

    DEFAULT_MAX_BYTES = 50 * 1024 * 1024   # 单封邮件 50MB 上限（AGENTS.md）

    def __init__(self, outbox: str | Path, max_bytes: int = DEFAULT_MAX_BYTES):
        self.outbox = Path(outbox)
        self.max_bytes = max_bytes

    def deliver(self, epub_path: str | Path, issue_id: str) -> dict:
        src = Path(epub_path)
        if not src.exists():
            raise DeliveryError(f"投递失败：文件不存在 {src.name}")
        if src.stat().st_size < 1024:
            raise DeliveryError(f"投递失败：文件过小 {src.name}（{src.stat().st_size}B）")
        if src.stat().st_size > self.max_bytes:
            raise DeliveryError(f"投递失败：超过体积上限 {self.max_bytes}B，{src.name} 有 {src.stat().st_size}B")
        self.outbox.mkdir(parents=True, exist_ok=True)
        dest = self.outbox / src.name
        shutil.copy2(src, dest)
        if not dest.exists() or dest.stat().st_size != src.stat().st_size:
            raise DeliveryError(f"投递失败：回执校验不一致 {src.name}")
        receipt = {"issue_id": issue_id, "file": dest.name, "bytes": dest.stat().st_size}
        (self.outbox / f"{src.stem}.receipt.json").write_text(
            json.dumps(receipt, ensure_ascii=False), encoding="utf-8")
        return receipt
