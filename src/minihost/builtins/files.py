"""限额静态发布、到期清理及安全路径处理。"""

import json
import mimetypes
import re
import shutil
import stat
import tempfile
import time
from pathlib import Path, PurePosixPath
from threading import RLock
from urllib.parse import urlsplit
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

from flask import Flask, abort, redirect, send_from_directory, url_for


def safe_relative(value: str) -> Path:
    """拒绝隐藏路径、跨目录路径和平台特殊文件名。"""
    path = PurePosixPath(value)
    if not value or "\\" in value or ":" in value or path.is_absolute():
        raise ValueError("文件路径无效")
    for part in value.rstrip("/").split("/"):
        if not part or part.startswith(".") or part.endswith((" ", ".")) or any(
            ord(character) < 32 for character in part
        ):
            raise ValueError("不支持隐藏文件或特殊路径")
        if re.fullmatch(r"CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9]", part.split(".")[0], re.IGNORECASE):
            raise ValueError("不支持平台保留文件名")
    return Path(*path.parts)


class FileStore:
    """将每份文档保存到独立目录，完整校验后才公开链接。"""

    def __init__(self, root: Path, settings: dict):
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self.upload_limit = self._limit(settings, "max_upload_mb", 20) * 1024 * 1024
        self.expanded_limit = self._limit(settings, "max_expanded_mb", 50) * 1024 * 1024
        self.total_limit = self._limit(settings, "max_total_mb", 256) * 1024 * 1024
        self.max_files = self._limit(settings, "max_files", 1000)
        self.max_shares = self._limit(settings, "max_shares", 200)
        self.lock = RLock()

    def _limit(self, settings, key, default):
        value = settings.get(key, default)
        if type(value) is not int or value < 1:
            raise ValueError(f"静态发布限制 {key} 必须为正整数")
        return value

    def _slug(self, slug):
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", slug):
            raise ValueError("名称只能包含小写字母、数字、短横线和下划线，最长 64 字符")
        safe_relative(slug)
        return slug

    def list(self) -> list[dict]:
        """返回已完整发布的文档，不列出临时目录。"""
        with self.lock:
            return [json.loads(path.read_text(encoding="utf-8"))
                    for path in sorted(self.root.glob("*/meta.json"))
                    if not path.parent.name.startswith(".")]

    def get(self, slug: str) -> dict:
        """到期链接立即失效，不依赖清理任务是否已经执行。"""
        self._slug(slug)
        with self.lock:
            path = self.root / slug / "meta.json"
            if not path.is_file():
                raise FileNotFoundError(slug)
            meta = json.loads(path.read_text(encoding="utf-8"))
            if meta["expires_at"] <= time.time():
                raise FileNotFoundError(slug)
            return meta

    def delete(self, slug: str) -> None:
        """只移除经过名称校验的文档目录。"""
        self._slug(slug)
        with self.lock:
            path = self.root / slug
            if not path.is_dir() or path.is_symlink():
                raise FileNotFoundError(slug)
            removed = self.root / f".delete-{uuid4().hex}"
            path.rename(removed)
            shutil.rmtree(removed)

    def purge_expired(self) -> None:
        """清理到期目录，释放发布额度。"""
        with self.lock:
            for meta in self.list():
                if meta["expires_at"] <= time.time():
                    self.delete(meta["slug"])

    def _copy(self, source, destination, limit):
        total = 0
        with destination.open("xb") as output:
            while chunk := source.read(65536):
                total += len(chunk)
                if total > limit:
                    raise ValueError("文件大小超过限制")
                output.write(chunk)
        return total

    def publish(self, stream, filename: str, slug: str = "", days: int = 7) -> dict:
        """支持单文件和 ZIP，限制压缩前后大小、文件数和总容量。"""
        slug = self._slug(slug or uuid4().hex[:12])
        if not 1 <= days <= 365:
            raise ValueError("有效期必须在 1 至 365 天之间")
        relative = safe_relative(filename)
        if len(relative.parts) != 1:
            raise ValueError("上传文件名不能包含目录")
        with self.lock:
            self.purge_expired()
            shares = self.list()
            if len(shares) >= self.max_shares:
                raise ValueError("文档数量已达到限制")
            if (self.root / slug).exists():
                raise FileExistsError("名称已存在，请使用其他名称")
            with tempfile.TemporaryDirectory(prefix=".upload-", dir=self.root) as temporary:
                staging = Path(temporary)
                archive = staging / "upload"
                self._copy(stream, archive, self.upload_limit)
                content = staging / "content"
                content.mkdir()
                if filename.lower().endswith(".zip"):
                    try:
                        with ZipFile(archive) as package:
                            infos = package.infolist()
                            if len(infos) > self.max_files or sum(
                                item.file_size for item in infos
                            ) > self.expanded_limit:
                                raise ValueError("ZIP 文件数量或解压大小超过限制")
                            size = 0
                            seen = set()
                            for item in infos:
                                name = safe_relative(item.filename)
                                mode = stat.S_IFMT(item.external_attr >> 16)
                                if mode not in (0, stat.S_IFREG, stat.S_IFDIR) or item.flag_bits & 1:
                                    raise ValueError("ZIP 不支持链接、特殊文件或加密内容")
                                identity = name.as_posix().casefold()
                                if identity in seen:
                                    raise ValueError("ZIP 内存在重复路径")
                                seen.add(identity)
                                target = content / name
                                if item.is_dir():
                                    target.mkdir(parents=True, exist_ok=True)
                                else:
                                    target.parent.mkdir(parents=True, exist_ok=True)
                                    with package.open(item) as source:
                                        size += self._copy(source, target, self.expanded_limit - size)
                    except BadZipFile as exc:
                        raise ValueError("ZIP 文件损坏") from exc
                    if not any(path.is_file() for path in content.rglob("*")):
                        raise ValueError("ZIP 中没有可发布文件")
                    entry = "index.html" if (content / "index.html").is_file() else ""
                    if not entry:
                        children = list(content.iterdir())
                        if len(children) == 1 and children[0].is_dir() and (
                            children[0] / "index.html"
                        ).is_file():
                            entry = children[0].name + "/index.html"
                    if not entry:
                        raise ValueError("ZIP 需要根目录或单层目录中的 index.html")
                else:
                    archive.rename(content / filename)
                    size = (content / filename).stat().st_size
                    entry = filename
                if sum(meta["size"] for meta in shares) + size > self.total_limit:
                    raise ValueError("静态文件总容量已达到限制")
                meta = {
                    "slug": slug, "entry": entry, "size": size, "filename": filename,
                    "created_at": time.time(), "expires_at": time.time() + days * 86400,
                }
                (staging / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
                archive.unlink(missing_ok=True)
                staging.rename(self.root / slug)
                return meta


class Plugin:
    """公开静态内容，上传和删除操作仅由独立管理插件提供。"""

    def __init__(self, context):
        self.context = context
        self.store = FileStore(context.data_dir, context.settings)
        if self.store.upload_limit + 1024 * 1024 > context.host.config.max_request_body_bytes:
            raise ValueError("宿主请求体上限需至少比上传限制大 1 MiB")
        self.base_url = context.settings["base_url"].rstrip("/")
        parsed = urlsplit(self.base_url)
        spec = context.host.get_plugin(context.id).spec
        if parsed.port is not None and not 1 <= parsed.port <= 65535:
            raise ValueError("静态发布端口无效")
        if parsed.scheme not in {"http", "https"} or parsed.username or parsed.password or (
            parsed.hostname not in spec.domains or parsed.path != spec.prefix
            or parsed.query or parsed.fragment
        ):
            raise ValueError("静态发布 base_url 必须匹配插件域名与路径前缀")
        self.app = Flask(__name__)
        self.app.add_url_rule("/<slug>/", view_func=self.index)
        self.app.add_url_rule("/<slug>/<path:filename>", view_func=self.file)
        self.app.after_request(self.headers)

    def start(self):
        """清理历史到期内容，并注册共享的小时清理任务。"""
        self.store.purge_expired()
        self.context.add_job("cleanup", self.store.purge_expired, hours=1)

    def headers(self, response):
        """限制浏览器嗅探和嵌入，不向公共来源开放管理认证。"""
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = "frame-ancestors 'none'; object-src 'none'"
        response.headers["Cache-Control"] = "no-store"
        return response

    def index(self, slug):
        """默认访问入口文件；不提供目录列表。"""
        try:
            meta = self.store.get(slug)
        except (ValueError, FileNotFoundError):
            abort(404)
        if not meta["entry"]:
            abort(404, "此文档没有根目录 index.html，请使用具体文件链接")
        return redirect(url_for("file", slug=slug, filename=meta["entry"]), code=302)

    def file(self, slug, filename):
        """仅发送文档内容目录中的普通文件，保持相对资源路径可用。"""
        try:
            self.store.get(slug)
            relative = safe_relative(filename)
        except (ValueError, FileNotFoundError):
            abort(404)
        directory = self.store.root / slug / "content"
        target = (directory / relative).resolve()
        if not target.is_relative_to(directory.resolve()) or not target.is_file():
            abort(404)
        suffix = target.suffix.lower()
        inline = suffix in {
            ".html", ".htm", ".css", ".js", ".mjs", ".json", ".txt", ".md", ".svg",
            ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".pdf", ".woff", ".woff2", ".ttf",
        }
        mime = "text/plain; charset=utf-8" if suffix == ".md" else mimetypes.guess_type(target)[0]
        return send_from_directory(
            directory, relative.as_posix(), as_attachment=not inline,
            mimetype=mime or "application/octet-stream",
        )


def create_plugin(context):
    """创建静态发布插件。"""
    return Plugin(context)
