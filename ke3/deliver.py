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


class SmtpOutbox:
    """真投递：发邮件到 Kindle 邮箱。配置全从环境变量取（KE3_ 前缀），不写进任何文件。

    需要的变量：KE3_SMTP_HOST / KE3_SMTP_PORT(默认465) / KE3_SMTP_USER / KE3_SMTP_PASS
                KE3_MAIL_FROM(默认同 USER) / KE3_KINDLE_TO(收件地址) / KE3_MAIL_SUBJECT_PREFIX(默认[KE3])
    """

    DEFAULT_MAX_BYTES = 50 * 1024 * 1024

    def __init__(self, max_bytes: int = DEFAULT_MAX_BYTES, env: dict | None = None,
                 smtp_factory=None):
        import os
        self.env = env if env is not None else os.environ
        self.max_bytes = max_bytes
        self._smtp_factory = smtp_factory or self._default_smtp

    @property
    def subject_prefix(self) -> str:
        return self.env.get("KE3_MAIL_SUBJECT_PREFIX", "[KE3]")

    def _need(self, key: str) -> str:
        v = self.env.get(key, "").strip()
        if not v:
            raise DeliveryError(f"投递配置缺失：环境变量 {key} 未设置")
        return v

    def _default_smtp(self, host: str, port: int):
        import smtplib
        if port == 465:
            return smtplib.SMTP_SSL(host, port, timeout=60)
        return smtplib.SMTP(host, port, timeout=60)

    def deliver(self, epub_path: str | Path, issue_id: str) -> dict:
        from email.message import EmailMessage

        src = Path(epub_path)
        if not src.exists():
            raise DeliveryError(f"投递失败：文件不存在 {src.name}")
        size = src.stat().st_size
        if size < 1024:
            raise DeliveryError(f"投递失败：文件过小 {src.name}（{size}B）")
        if size > self.max_bytes:
            raise DeliveryError(f"投递失败：超过体积上限 {self.max_bytes}B，{src.name} 有 {size}B")

        host = self._need("KE3_SMTP_HOST")
        port = int(self.env.get("KE3_SMTP_PORT", "465"))
        user = self._need("KE3_SMTP_USER")
        pwd = self._need("KE3_SMTP_PASS")
        sender = self.env.get("KE3_MAIL_FROM", user).strip() or user
        to = [x.strip() for x in self._need("KE3_KINDLE_TO").split(",") if x.strip()]

        msg = EmailMessage()
        msg["Subject"] = f"{self.subject_prefix} KindleAir {issue_id}"
        msg["From"] = sender
        msg["To"] = ", ".join(to)
        msg.set_content("附件为本期简报。若为多册，会分多封发送。")
        msg.add_attachment(src.read_bytes(), maintype="application", subtype="epub+zip",
                           filename=src.name)

        try:
            conn = self._smtp_factory(host, port)
            try:
                conn.login(user, pwd)
                conn.send_message(msg)
            finally:
                try:
                    conn.quit()
                except Exception:
                    pass
        except DeliveryError:
            raise
        except Exception as e:
            raise DeliveryError(f"投递失败：{redact(str(e))}") from e

        return {"issue_id": issue_id, "file": src.name, "bytes": size,
                "to": to, "via": "smtp"}
