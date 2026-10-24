"""独立来源的管理页面、认证和受限管理操作。"""

import json
import os
import secrets
import time
from collections import OrderedDict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Lock

from flask import Flask, abort, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

from ..editor import ConfigEditor
from ..logs import read_tail


def initialize_credentials(path: Path) -> None:
    """独占创建私有凭据文件，初始密码只保存在文件中。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    password = secrets.token_urlsafe(24)
    credentials = {
        "username": "admin", "password": password,
        "password_hash": generate_password_hash(password, method="pbkdf2:sha256:1000000"),
        "secret_key": secrets.token_hex(32),
    }
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        json.dump(credentials, stream, ensure_ascii=False)


class LoginLimiter:
    """限制单来源和全局认证次数，避免密码推导占满共享线程。"""

    def __init__(self):
        self.lock = Lock()
        self.buckets = OrderedDict()
        self.global_attempts = []

    def allow(self, address):
        """按分钟计数，限制记录数量以保持内存有界。"""
        with self.lock:
            now = time.monotonic()
            self.global_attempts = [stamp for stamp in self.global_attempts if now - stamp < 60]
            attempts = [stamp for stamp in self.buckets.pop(address, []) if now - stamp < 60]
            self.buckets[address] = attempts
            if len(self.buckets) > 256:
                self.buckets.popitem(last=False)
            if len(attempts) >= 5 or len(self.global_attempts) >= 20:
                return False
            attempts.append(now)
            self.global_attempts.append(now)
            return True


class Plugin:
    """提供状态、配置、日志和静态发布管理，不提供远程命令执行。"""

    def __init__(self, context):
        self.context = context
        self.host = context.host
        credentials_path = (self.host.config.root / context.settings["credentials_file"]).resolve()
        if os.name != "nt" and credentials_path.stat().st_mode & 0o077:
            raise ValueError("管理凭据文件权限必须为 600 或更严格")
        self.credentials = json.loads(credentials_path.read_text(encoding="utf-8"))
        for key in ("username", "password_hash", "secret_key"):
            if not self.credentials.get(key):
                raise ValueError(f"管理凭据缺少 {key}")
        self.app = Flask(__name__, template_folder="templates", static_folder="assets")
        assets = Path(__file__).parent / "assets"
        self.asset_version = str(max(path.stat().st_mtime_ns for path in assets.iterdir() if path.is_file()))
        self.app.config.update(
            SECRET_KEY=self.credentials["secret_key"], SESSION_COOKIE_NAME="__Host-minihost",
            SESSION_COOKIE_SECURE=True, SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Strict",
            PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
            MAX_CONTENT_LENGTH=self.host.config.max_request_body_bytes,
            MAX_FORM_MEMORY_SIZE=128 * 1024, MAX_FORM_PARTS=12,
        )
        self.editor = ConfigEditor(self.host.config)
        self.limiter = LoginLimiter()
        self.authentication_lock = Lock()
        self.app.before_request(self.authorize)
        self.app.after_request(self.headers)
        self.app.context_processor(lambda: {"csrf": self.csrf, "asset_version": self.asset_version})
        self.app.register_error_handler(403, self.forbidden)
        self.app.add_template_filter(self.format_time, "date")
        self.app.add_url_rule("/login", view_func=self.login, methods=["GET", "POST"])
        self.app.add_url_rule("/logout", view_func=self.logout, methods=["POST"])
        self.app.add_url_rule("/", view_func=self.index)
        self.app.add_url_rule("/config", view_func=self.config, methods=["GET", "POST"])
        self.app.add_url_rule("/logs", view_func=self.logs)
        self.app.add_url_rule("/restart", view_func=self.restart, methods=["POST"])
        self.app.add_url_rule("/files", view_func=self.files, methods=["GET", "POST"])
        self.app.add_url_rule("/files/<slug>/delete", view_func=self.delete_file, methods=["POST"])
        self.app.add_url_rule("/robots.txt", view_func=self.robots)

    def format_time(self, value):
        """将发布时间统一显示为 UTC，避免服务器时区歧义。"""
        stamp = datetime.fromisoformat(value) if isinstance(value, str) else datetime.fromtimestamp(value, UTC)
        return stamp.strftime("%Y-%m-%d %H:%M UTC")

    def csrf(self):
        """为会话分配不可预测的表单令牌。"""
        if "csrf" not in session:
            session["csrf"] = secrets.token_urlsafe(32)
        return session["csrf"]

    def authorize(self):
        """所有修改都验证 CSRF；管理来源只接受 HTTPS。"""
        if not request.is_secure:
            abort(400, "管理页需要 HTTPS，请检查可信反代的 X-Forwarded-Proto 设置")
        if request.endpoint not in {"login", "static", "robots"} and not session.get("authenticated"):
            return redirect(url_for("login"), code=303)
        if request.endpoint == "files" and request.method == "POST":
            request.max_content_length = self._files_plugin().store.upload_limit + 1024 * 1024
        elif request.endpoint != "files":
            request.max_content_length = 256 * 1024
        if request.method == "POST":
            origin = request.headers.get("Origin")
            if origin and origin != request.host_url.rstrip("/"):
                self.context.logger.warning("安全校验拒绝 reason=origin_mismatch endpoint=%s", request.endpoint)
                abort(403, "请求来源验证失败，请从管理入口重新打开页面。")
            token = request.form.get("csrf", "")
            if not token or not secrets.compare_digest(token.encode(), session.get("csrf", "").encode()):
                self.context.logger.warning("安全校验拒绝 reason=csrf_invalid endpoint=%s", request.endpoint)
                abort(403, "当前页面的安全令牌已失效，请重新打开页面后再提交。")

    def headers(self, response):
        """禁止缓存管理数据和跨来源嵌入。"""
        response.headers.update({
            "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
            # 同源表单需要保留 Origin，跨来源仍不发送管理页面地址。
            "X-Frame-Options": "DENY", "Referrer-Policy": "same-origin",
            "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'",
        })
        return response

    def forbidden(self, error):
        """为拒绝的表单请求提供可操作提示，不展示认证字段。"""
        return render_template("error.html", message=error.description), 403

    def login(self):
        """验证固定管理员账户，成功后更新会话和 CSRF 令牌。"""
        error = None
        status = 200
        if request.method == "POST":
            if not self.limiter.allow(request.remote_addr):
                return render_template("login.html", error="尝试过于频繁，请一分钟后重试"), 429
            if not self.authentication_lock.acquire(blocking=False):
                return render_template("login.html", error="认证处理中，请稍后重试"), 429
            try:
                valid = check_password_hash(
                    self.credentials["password_hash"], request.form.get("password", "")[:1024]
                ) and secrets.compare_digest(
                    request.form.get("username", "").encode(), self.credentials["username"].encode()
                )
            finally:
                self.authentication_lock.release()
            if valid:
                session.clear()
                session["authenticated"] = True
                session.permanent = True
                self.context.logger.info("管理员登录成功")
                return redirect(url_for("index"), code=303)
            self.context.logger.warning("管理员认证失败")
            error, status = "账号或密码错误", 401
        return render_template("login.html", error=error), status

    def logout(self):
        """撤销当前浏览器会话。"""
        session.clear()
        return redirect(url_for("login"), code=303)

    def robots(self):
        """阻止搜索引擎收录管理来源的任何路径。"""
        return "User-agent: *\nDisallow: /\n", 200, {
            "Content-Type": "text/plain; charset=utf-8", "Cache-Control": "public, max-age=86400"
        }

    def index(self):
        """展示加载状态与最近任务结果。"""
        return render_template("index.html", status=self.host.status())

    def config(self):
        """编辑已登记配置，验证成功后保存并提示重启。"""
        key = request.args.get("key", "host")
        if key not in self.editor.paths:
            abort(404)
        message = None
        status = 200
        if request.method == "POST":
            try:
                self.editor.save(key, request.form.get("content", ""), request.form.get("revision", ""))
                self.context.logger.info("管理员保存配置 key=%s", key)
                message = "配置已保存，上一版保存在同目录 .bak 文件中；重启后生效。"
            except FileExistsError as exc:
                message, status = str(exc), 409
            except (ValueError, KeyError, OSError) as exc:
                message, status = f"未保存：{exc}", 400
        content, revision = self.editor.read(key)
        if status == 400:
            content = request.form.get("content", "")
        return render_template(
            "config.html", paths=self.editor.paths, key=key, content=content,
            revision=revision, message=message,
        ), status

    def logs(self):
        """查看宿主日志尾部，可按已加载插件过滤。"""
        plugin = request.args.get("plugin", "")
        ids = [item.context.id for item in self.host.plugins]
        if plugin and plugin not in ids:
            abort(400)
        directory = self.host.config.log_dir or self.host.config.root / "logs"
        return render_template("logs.html", text=read_tail(directory, plugin), ids=ids, plugin=plugin)

    def restart(self):
        """响应完成后由宿主关闭流程和 systemd 完成整体重启。"""
        if request.form.get("confirm") != "restart":
            abort(400)
        try:
            self.host.request_restart()
        except RuntimeError as exc:
            abort(409, str(exc))
        return render_template("message.html", message="宿主正在重启，请稍后重新打开管理页。"), 202

    def _files_plugin(self):
        loaded = self.host.get_plugin("static_files")
        if loaded is None or loaded.state != "running":
            abort(409, "静态发布插件尚未启用或启动失败")
        return loaded.instance

    def files(self):
        """通过认证管理入口上传文档并返回公共链接。"""
        plugin = self._files_plugin()
        error = None
        status = 200
        if request.method == "POST":
            upload = request.files.get("file")
            if upload is None or not upload.filename:
                abort(400)
            try:
                plugin.store.publish(
                    upload.stream, upload.filename, request.form.get("slug", ""),
                    int(request.form.get("days", "7")),
                )
                self.context.logger.info("管理员发布静态文档")
                return redirect(url_for("files"), code=303)
            except (ValueError, FileExistsError) as exc:
                error, status = str(exc), 400
        shares = plugin.store.list()
        return render_template(
            "files.html", shares=shares, base_url=plugin.base_url,
            upload_mb=plugin.store.upload_limit // (1024 * 1024), error=error,
        ), status

    def delete_file(self, slug):
        """删除明确选择的文档，不接受任意目录路径。"""
        plugin = self._files_plugin()
        try:
            plugin.store.delete(slug)
        except (ValueError, FileNotFoundError):
            abort(404)
        self.context.logger.info("管理员删除静态文档 slug=%s", slug)
        return redirect(url_for("files"), code=303)


def create_plugin(context):
    """创建管理插件，凭据缺失时拒绝启动。"""
    return Plugin(context)
