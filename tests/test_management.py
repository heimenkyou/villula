import io
import json
import logging
import re
import time
from dataclasses import replace
from threading import Event
from zipfile import ZipFile

import pytest
from flask import request, session
from werkzeug.test import Client
from werkzeug.wrappers import Response

from minihost.builtins.control import initialize_credentials
from minihost.config import load_config
from minihost.host import Host
from minihost.logs import attach_file_log, read_tail

ADMIN = "https://admin.example.test"
PUBLIC = "https://public.example.test"


@pytest.fixture(scope="session")
def admin_credentials(tmp_path_factory):
    path = tmp_path_factory.mktemp("admin-credentials") / "credentials.json"
    initialize_credentials(path)
    return path.read_text(encoding="utf-8")


@pytest.fixture
def managed(tmp_path, repository, admin_credentials):
    credentials = tmp_path / "credentials.json"
    credentials.write_text(admin_credentials, encoding="utf-8")
    credentials.chmod(0o600)
    (tmp_path / "control.toml").write_text('credentials_file="credentials.json"', encoding="utf-8")
    (tmp_path / "files.toml").write_text(f'base_url="{PUBLIC}/s"', encoding="utf-8")
    config_path = tmp_path / "host.toml"
    config_path.write_text(f'''
root = "."
[[plugins]]
path = "{(repository / 'examples/hello').as_posix()}"
domains = ["public.example.test"]
[[plugins]]
path = "{(repository / 'builtin_plugins/control').as_posix()}"
domains = ["admin.example.test"]
settings = "control.toml"
[[plugins]]
path = "{(repository / 'builtin_plugins/static_files').as_posix()}"
domains = ["public.example.test"]
prefix = "/s"
settings = "files.toml"
''', encoding="utf-8")
    restart = Event()
    host = Host(load_config(config_path), restart_callback=restart.set)
    host.start()
    try:
        yield host, Client(host.app, Response), json.loads(admin_credentials), restart
    finally:
        host.close()


def token(response):
    """读取表单中的 CSRF 令牌。"""
    return re.search(r'name="csrf" value="([^"]+)"', response.text)[1]


def login(managed):
    """以测试凭据登录，不向真实服务器发送认证请求。"""
    _, client, credentials, _ = managed
    response = client.get("/login", base_url=ADMIN)
    response = client.post("/login", base_url=ADMIN, headers={"Origin": ADMIN}, data={
        "csrf": token(response), "username": "admin", "password": credentials["password"],
    })
    assert response.status_code == 303
    return token(client.get("/", base_url=ADMIN))


def test_authentication_and_cookie_flags(managed):
    _, client, _, _ = managed
    assert client.get("/", base_url=ADMIN).status_code == 303
    assert client.get("/login", base_url="http://admin.example.test").status_code == 400
    page = client.get("/login", base_url=ADMIN)
    cookie = page.headers["Set-Cookie"]
    assert "Secure" in cookie and "HttpOnly" in cookie and "SameSite=Strict" in cookie
    assert "Domain=" not in cookie
    assert client.post("/login", base_url=ADMIN, data={"password": "wrong"}).status_code == 403
    assert client.post("/login", base_url=ADMIN, data={
        "csrf": token(page), "username": "admin", "password": "wrong",
    }).status_code == 401
    assert login(managed) != token(page)
    dashboard = client.get("/", base_url=ADMIN)
    assert dashboard.status_code == 200
    assert "static_files" in dashboard.text and "running" in dashboard.text
    assert "frame-ancestors 'none'" in dashboard.headers["Content-Security-Policy"]


def test_form_referrer_policy_preserves_same_origin(managed):
    _, client, _, _ = managed
    page = client.get("/login", base_url=ADMIN)
    assert page.headers["Referrer-Policy"] == "same-origin"
    response = client.post("/login", base_url=ADMIN, headers={
        "Origin": ADMIN, "Sec-Fetch-Site": "same-origin",
    }, data={"csrf": token(page), "username": "admin", "password": "wrong"})
    assert response.status_code == 401
    assert "账号或密码错误" in response.text


def test_opaque_origin_is_rejected_with_valid_token(managed, caplog):
    _, client, _, _ = managed
    page = client.get("/login", base_url=ADMIN)
    response = client.post("/login", base_url=ADMIN, headers={"Origin": "null"}, data={
        "csrf": token(page), "username": "admin", "password": "not-logged-password",
    })
    assert response.status_code == 403
    assert "请求来源验证失败" in response.text
    assert "返回管理入口" in response.text
    assert "reason=origin_mismatch" in caplog.text
    assert "not-logged-password" not in caplog.text


def test_expired_form_has_actionable_error(managed, caplog):
    _, client, _, _ = managed
    response = client.post("/login", base_url=ADMIN, headers={"Origin": ADMIN}, data={
        "csrf": "expired", "username": "admin", "password": "not-logged-password",
    })
    assert response.status_code == 403
    assert "安全令牌已失效" in response.text
    assert "reason=csrf_invalid" in caplog.text
    assert "not-logged-password" not in response.text


def test_management_assets_and_templates(managed):
    _, client, _, _ = managed
    page = client.get("/login", base_url=ADMIN)
    assert 'class="login-shell"' in page.text
    assert "/assets/control.css?v=" in page.text
    assert "/assets/control.js?v=" in page.text
    assert "noindex" in page.text
    assert client.get("/assets/control.js", base_url=ADMIN).status_code == 200
    robots = client.get("/robots.txt", base_url=ADMIN)
    assert robots.status_code == 200 and "Disallow: /" in robots.text
    login(managed)
    for path in ("/", "/config", "/logs", "/files"):
        response = client.get(path, base_url=ADMIN)
        assert response.status_code == 200
        assert 'class="sidebar"' in response.text


def test_rate_limit(managed):
    _, client, _, _ = managed
    csrf = token(client.get("/login", base_url=ADMIN))
    for _ in range(5):
        assert client.post("/login", base_url=ADMIN, data={
            "csrf": csrf, "username": "admin", "password": "wrong",
        }).status_code == 401
    assert client.post("/login", base_url=ADMIN, data={
        "csrf": csrf, "username": "admin", "password": "wrong",
    }).status_code == 429


def test_restart_csrf_origin_and_confirmation(managed):
    _, client, _, restart = managed
    csrf = login(managed)
    assert client.get("/restart", base_url=ADMIN).status_code == 405
    assert client.post("/restart", base_url=ADMIN, data={"confirm": "restart"}).status_code == 403
    assert client.post("/restart", base_url=ADMIN, headers={"Origin": PUBLIC}, data={
        "csrf": csrf, "confirm": "restart",
    }).status_code == 403
    assert not restart.is_set()
    assert client.post("/restart", base_url=ADMIN, data={"csrf": csrf}).status_code == 400
    assert client.post("/restart", base_url=ADMIN, data={
        "csrf": csrf, "confirm": "restart",
    }).status_code == 202
    assert restart.is_set()


def test_config_validation_backup_and_conflict(managed):
    host, client, _, _ = managed
    csrf = login(managed)
    editor = host.get_plugin("control").instance.editor
    old, revision = editor.read("host")
    response = client.post("/config", base_url=ADMIN, data={
        "csrf": csrf, "revision": revision, "content": "[invalid",
    })
    assert response.status_code == 400
    assert editor.read("host")[0] == old
    response = client.post("/config", base_url=ADMIN, data={
        "csrf": csrf, "revision": revision, "content": old + "\n# 配置说明\n",
    })
    assert response.status_code == 200
    assert host.config.source_path.with_suffix(".toml.bak").read_text(encoding="utf-8") == old
    assert client.post("/config", base_url=ADMIN, data={
        "csrf": csrf, "revision": revision, "content": old,
    }).status_code == 409
    assert client.get("/config?key=../../credentials.json", base_url=ADMIN).status_code == 404


def test_management_origin_must_be_exclusive(managed):
    host, _, _, _ = managed
    content = host.config.source_path.read_text(encoding="utf-8")
    with pytest.raises(ValueError, match="独占|重复"):
        load_config(host.config.source_path, content=content.replace(
            "admin.example.test", "public.example.test"
        ))


def test_upload_public_view_and_delete(managed):
    host, client, _, _ = managed
    assert client.post("/files", base_url=ADMIN).status_code == 303
    csrf = login(managed)
    response = client.post("/files", base_url=ADMIN, data={
        "csrf": csrf, "file": (io.BytesIO(b"<h1>Document</h1>"), "index.html"),
        "slug": "notes", "days": "7",
    })
    assert response.status_code == 303
    page = client.get("/files", base_url=ADMIN)
    assert f"{PUBLIC}/s/notes/" in page.text
    public = Client(host.app, Response)
    response = public.get("/s/notes/", base_url=PUBLIC, follow_redirects=True)
    assert response.status_code == 200 and "Document" in response.text
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert public.get("/s/notes/meta.json", base_url=PUBLIC).status_code == 404
    assert public.get("/s/notes/../../credentials.json", base_url=PUBLIC).status_code == 404
    assert public.get("/api/echo", base_url=PUBLIC).json["service"] == "hello"
    assert client.post("/files/notes/delete", base_url=ADMIN, data={"csrf": csrf}).status_code == 303
    assert public.get("/s/notes/index.html", base_url=PUBLIC).status_code == 404


def test_zip_relative_assets(managed):
    _, client, _, _ = managed
    csrf = login(managed)
    buffer = io.BytesIO()
    with ZipFile(buffer, "w") as package:
        package.writestr("docs/index.html", '<link rel="stylesheet" href="style.css"><h1>Docs</h1>')
        package.writestr("docs/style.css", "body {color: green}")
    buffer.seek(0)
    response = client.post("/files", base_url=ADMIN, data={
        "csrf": csrf, "file": (buffer, "docs.zip"), "slug": "docs", "days": "1",
    })
    assert response.status_code == 303
    response = client.get("/s/docs/", base_url=PUBLIC, follow_redirects=True)
    assert response.status_code == 200 and "style.css" in response.text
    assert client.get("/s/docs/docs/style.css", base_url=PUBLIC).status_code == 200


def test_plugin_failure_keeps_management_available(managed, tmp_path):
    host, _, _, _ = managed
    broken = tmp_path / "broken"
    broken.mkdir()
    (broken / "plugin.toml").write_text('id="broken"\napp="missing:app"', encoding="utf-8")
    content = host.config.source_path.read_text(encoding="utf-8") + '\n[[plugins]]\npath="broken"\n'
    second = Host(load_config(host.config.source_path, content=content))
    try:
        second.start()
        plugin = next(item for item in second.status()["plugins"] if item["id"] == "broken")
        assert plugin["state"] == "failed"
        assert Client(second.app, Response).get("/login", base_url=ADMIN).status_code == 200
    finally:
        second.close()


def test_log_tail_and_sensitive_request_data(managed, tmp_path):
    _, client, _, _ = managed
    directory = tmp_path / "test-logs"
    handler = attach_file_log(directory)
    try:
        client.post("/api/echo?password=query-secret", base_url=PUBLIC, json={"password": "body-secret"})
        logging.getLogger("minihost.plugins.control").info("test management event")
        text = read_tail(directory)
        assert "/api/echo" in text
        assert "query-secret" not in text and "body-secret" not in text
        assert "test management event" in read_tail(directory, "control")
    finally:
        logging.getLogger().removeHandler(handler)
        handler.close()


def test_task_error_is_visible(managed):
    host, _, _, _ = managed
    context = host.get_plugin("hello").context

    def fail():
        raise ValueError("task failure")

    context.add_job("failure", fail, trigger="date")
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        jobs = host.status()["jobs"]
        job = next((item for item in jobs if item["id"] == "hello:failure"), None)
        if job and job["state"] == "error":
            break
        time.sleep(0.01)
    assert job["state"] == "error"
    assert job["error"] == "ValueError"


def test_credentials_are_not_overwritten(tmp_path):
    path = tmp_path / "credentials.json"
    path.write_text("existing", encoding="utf-8")
    with pytest.raises(FileExistsError):
        initialize_credentials(path)
    assert path.read_text() == "existing"


def test_upload_limit_tracks_plugin_configuration(managed):
    host, _, _, _ = managed
    control = host.get_plugin("control").instance
    host.get_plugin("static_files").instance.store.upload_limit = 30 * 1024 * 1024
    with control.app.test_request_context("/files", method="POST", base_url=ADMIN, data={"csrf": "test"}):
        session["authenticated"] = True
        session["csrf"] = "test"
        assert control.authorize() is None
        assert request.max_content_length == 31 * 1024 * 1024


def test_insufficient_body_limit_is_reported(managed):
    host, _, _, _ = managed
    second = Host(replace(host.config, max_request_body_bytes=20 * 1024 * 1024))
    try:
        second.start()
        plugin = second.get_plugin("static_files")
        assert plugin.state == "failed" and "上限" in plugin.error
        assert Client(second.app, Response).get("/login", base_url=ADMIN).status_code == 200
    finally:
        second.close()
