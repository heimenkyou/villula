"""按 Host 分发请求，保持应用的根路径语义。"""

import logging
import re

from .config import normalize_domain

logger = logging.getLogger("minihost.http")


class PathRouter:
    """在同一域名下挂载应用，保留 WSGI 路径前缀语义。"""

    def __init__(self, mounts):
        self.mounts = sorted(mounts, key=lambda item: len(item[0]), reverse=True)

    def __call__(self, environ, start_response):
        """按路径边界匹配，避免相似路径误入另一个应用。"""
        path = environ.get("PATH_INFO", "")
        for prefix, app in self.mounts:
            if not prefix or path == prefix or path.startswith(prefix + "/"):
                child = environ.copy()
                child["SCRIPT_NAME"] = environ.get("SCRIPT_NAME", "") + prefix
                child["PATH_INFO"] = path[len(prefix):]
                return app(child, start_response)
        return not_found(start_response)


def not_found(start_response):
    """统一返回未登记域名或路径的响应。"""
    body = b"Not Found\n"
    start_response("404 Not Found", [
        ("Content-Type", "text/plain; charset=utf-8"),
        ("Content-Length", str(len(body))),
    ])
    return [body]


class DomainRouter:
    """将明确登记的域名映射到 WSGI 应用。"""

    def __init__(self, applications: dict):
        self.applications = dict(applications)

    def __call__(self, environ, start_response):
        """拒绝未知 Host，不改变 PATH_INFO、SCRIPT_NAME 或请求体。"""
        host = environ.get("HTTP_HOST", "")
        match = re.fullmatch(r"([^:\s/]+)(?::([0-9]{1,5}))?", host)
        domain = None
        if match and (match[2] is None or 1 <= int(match[2]) <= 65535):
            try:
                domain = normalize_domain(match[1])
            except (ValueError, UnicodeError):
                pass
        app = self.applications.get(domain)
        if app is None:
            logger.info("未匹配域名 host=%.200r path=%.500r", host, environ.get("PATH_INFO", ""))
            return not_found(start_response)
        return app(environ, start_response)
