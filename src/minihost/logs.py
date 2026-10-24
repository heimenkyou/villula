"""宿主文件日志及有界日志读取。"""

import logging
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path


def attach_file_log(directory: Path):
    """保留控制台日志，同时按大小轮转文件，限制磁盘使用。"""
    directory.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(
        directory / "host.log", maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8"
    )
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    root = logging.getLogger()
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    return handler


def read_tail(directory: Path, plugin: str = "") -> str:
    """最多读取当前日志尾部 256 KiB，不接受客户端提供的文件路径。"""
    path = directory / "host.log"
    if not path.exists():
        return ""
    with path.open("rb") as stream:
        stream.seek(0, 2)
        size = stream.tell()
        offset = max(0, size - 256 * 1024)
        stream.seek(offset)
        if offset:
            stream.readline()
        text = stream.read(256 * 1024).decode("utf-8", errors="replace")
    if plugin:
        text = "\n".join(line for line in text.splitlines() if (
            f".plugins.{plugin}." in line or f".plugins.{plugin} " in line
        ))
    return text


class AccessLog:
    """记录状态、耗时和路径，不记录查询串、请求体或认证信息。"""

    def __init__(self, app, plugin_id):
        self.app = app
        self.logger = logging.getLogger(f"minihost.plugins.{plugin_id}.http")

    def __call__(self, environ, start_response):
        """流式传递响应，在关闭迭代器时记录请求结果。"""
        status = "500"
        started = time.monotonic()

        def begin(value, headers, exc_info=None):
            nonlocal status
            status = value.split(" ", 1)[0]
            return start_response(value, headers, exc_info)

        response = None
        try:
            response = self.app(environ, begin)
            yield from response
        finally:
            if response is not None and hasattr(response, "close"):
                response.close()
            self.logger.info(
                "%s %.500r status=%s duration_ms=%.1f", environ.get("REQUEST_METHOD", ""),
                environ.get("SCRIPT_NAME", "") + environ.get("PATH_INFO", ""),
                status, (time.monotonic() - started) * 1000,
            )
