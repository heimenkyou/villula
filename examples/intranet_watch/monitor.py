"""有限时探测、状态转换及邮件通知。"""

import math
import os
import smtplib
import socket
import ssl
import time
from copy import deepcopy
from datetime import UTC, datetime
from email.message import EmailMessage
from threading import Lock
from urllib.parse import urlsplit
from urllib.request import Request, urlopen


class Monitor:
    """将线路探测与页面读取分离，避免页面访问触发网络操作。"""

    def __init__(self, settings: dict, logger, stop_event):
        self.settings = settings
        self.logger = logger
        self.stop_event = stop_event
        self.interval = float(settings.get("interval_seconds", 30))
        self.timeout = float(settings.get("timeout_seconds", 5))
        self.stale_after = float(settings.get("stale_after_seconds", 120))
        self.threshold = settings.get("failure_threshold", 3)
        self.targets = settings.get("targets", [])
        if not all(math.isfinite(x) and x > 0 for x in (
            self.interval, self.timeout, self.stale_after
        )) or not isinstance(self.threshold, int) or self.threshold < 1:
            raise ValueError("监控间隔、超时、过期时间及失败阈值必须为正数")
        if not self.targets:
            raise ValueError("至少配置一个探测目标")
        names = set()
        for target in self.targets:
            name = target["name"]
            if not name or name in names:
                raise ValueError("探测目标名称不能为空或重复")
            names.add(name)
            if target["kind"] == "http":
                if urlsplit(target["url"]).scheme not in {"http", "https"}:
                    raise ValueError("HTTP 探测仅支持 http/https")
            elif target["kind"] == "tcp":
                if not target["host"] or not 1 <= target["port"] <= 65535:
                    raise ValueError("TCP 探测地址或端口无效")
            else:
                raise ValueError(f"未知探测类型：{target['kind']}")
        self.mail = settings.get("mail", {})
        if self.mail.get("enabled"):
            if self.mail.get("security") not in {"ssl", "starttls"}:
                raise ValueError("邮件连接必须使用 ssl 或 starttls")
            for key in ("host", "port", "sender", "recipients"):
                if not self.mail.get(key):
                    raise ValueError(f"邮件配置缺少 {key}")
            if self.mail.get("username") and not os.environ.get(self.mail["password_env"]):
                raise ValueError("邮件密码环境变量未设置")
        self._lock = Lock()
        self._states = {
            target["name"]: {
                "name": target["name"], "status": "unknown", "checked_at": None,
                "consecutive_failures": 0, "last_error": None, "last_probe_ok": None,
            }
            for target in self.targets
        }
        self._checked_monotonic = {}
        self._notified_down: set[str] = set()
        self._mail_error: str | None = None

    def probe(self, target: dict) -> None:
        """执行一次有限时探测，失败时交由状态机累计次数。"""
        if target["kind"] == "tcp":
            with socket.create_connection((target["host"], target["port"]), self.timeout):
                return
        request = Request(target["url"], headers={"User-Agent": "MiniHost-Monitor/0.1"})
        with urlopen(request, timeout=self.timeout) as response:
            if response.status != target.get("expected_status", 200):
                raise ValueError(f"HTTP 状态不符：{response.status}")
            expected = target.get("expected_text")
            if expected is not None:
                # 限制响应读取量，避免探测接口返回大文件占用宿主内存。
                body = response.read(65536).decode("utf-8", errors="replace")
                if expected not in body:
                    raise ValueError("HTTP 响应内容不符")

    def check(self) -> None:
        """累计失败并按状态通知，邮件失败保留通知条件以便下次重试。"""
        for target in self.targets:
            if self.stop_event.is_set():
                break
            name = target["name"]
            error = None
            try:
                self.probe(target)
            except (OSError, ValueError) as exc:
                error = f"{type(exc).__name__}: {exc}"
            with self._lock:
                state = self._states[name]
                previous = state["status"]
                state["checked_at"] = datetime.now(UTC).isoformat()
                self._checked_monotonic[name] = time.monotonic()
                state["last_error"] = error
                state["last_probe_ok"] = error is None
                state["consecutive_failures"] = 0 if error is None else (
                    state["consecutive_failures"] + 1
                )
                if error is None:
                    state["status"] = "up"
                elif state["consecutive_failures"] >= self.threshold:
                    state["status"] = "down"
                status = state["status"]
                if status != previous:
                    self.logger.info("线路 %s 状态：%s → %s", name, previous, status)
            if not self.mail.get("enabled"):
                continue
            should_notify = (status == "down" and name not in self._notified_down) or (
                status == "up" and name in self._notified_down
            )
            if should_notify and not self.stop_event.is_set():
                try:
                    self.send_mail(name, status)
                except (OSError, smtplib.SMTPException, ValueError) as exc:
                    with self._lock:
                        self._mail_error = type(exc).__name__
                    self.logger.exception("线路 %s 邮件发送失败", name)
                else:
                    with self._lock:
                        self._mail_error = None
                    if status == "down":
                        self._notified_down.add(name)
                    else:
                        self._notified_down.discard(name)

    def send_mail(self, name: str, status: str) -> None:
        """通过验证证书的加密 SMTP 连接发送状态通知。"""
        mail = self.mail
        message = EmailMessage()
        label = "断连" if status == "down" else "恢复"
        message["Subject"] = f"[MiniHost] {name} {label}"
        message["From"] = mail["sender"]
        message["To"] = ", ".join(mail["recipients"])
        message.set_content(f"线路：{name}\n状态：{label}\n请查看监控页面了解当前状态。")
        context = ssl.create_default_context()
        if mail["security"] == "ssl":
            client = smtplib.SMTP_SSL(
                mail["host"], mail["port"], timeout=self.timeout, context=context
            )
        else:
            client = smtplib.SMTP(mail["host"], mail["port"], timeout=self.timeout)
        with client:
            if mail["security"] == "starttls":
                client.starttls(context=context)
            if mail.get("username"):
                client.login(mail["username"], os.environ[mail["password_env"]])
            refused = client.send_message(message)
            if refused:
                raise smtplib.SMTPException("部分收件人被拒绝")

    def snapshot(self) -> dict:
        """复制当前状态，并将过期结果标记为未知。"""
        with self._lock:
            states = deepcopy(list(self._states.values()))
            now = time.monotonic()
            for state in states:
                checked = self._checked_monotonic.get(state["name"])
                state["stale"] = checked is None or now - checked > self.stale_after
                if state["stale"]:
                    state["status"] = "unknown"
            statuses = {state["status"] for state in states}
            if statuses == {"up"}:
                overall = "up"
            elif statuses == {"down"}:
                overall = "down"
            elif "up" in statuses:
                overall = "degraded"
            else:
                overall = "unknown"
            return {"status": overall, "targets": states, "mail_error": self._mail_error}
