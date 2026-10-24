import logging
import smtplib
import socket
import time
from dataclasses import replace
from threading import Event

import pytest
from werkzeug.test import Client
from werkzeug.wrappers import Response

from minihost.config import load_config
from minihost.host import Host
from minihost.loader import create_namespace, load_entry, unload_namespace


@pytest.fixture
def monitor_module(repository):
    namespace = "_test_monitor"
    create_namespace(namespace, repository / "examples/intranet_watch")
    try:
        cls = load_entry(namespace, "monitor:Monitor")
        yield cls
    finally:
        unload_namespace(namespace)


@pytest.fixture
def monitor(monitor_module):
    return monitor_module({
        "failure_threshold": 2,
        "targets": [{"name": "线路", "kind": "tcp", "host": "localhost", "port": 80}],
    }, logging.getLogger("test.monitor"), Event())


def fail(_):
    """模拟有限时探测失败。"""
    raise OSError("unreachable")


def test_threshold_recovery_and_stale(monitor, monkeypatch):
    assert monitor.snapshot()["status"] == "unknown"
    monkeypatch.setattr(monitor, "probe", fail)
    monitor.check()
    assert monitor.snapshot()["status"] == "unknown"
    monitor.check()
    assert monitor.snapshot()["status"] == "down"
    monkeypatch.setattr(monitor, "probe", lambda _: None)
    monitor.check()
    assert monitor.snapshot()["status"] == "up"
    assert monitor.snapshot()["targets"][0]["consecutive_failures"] == 0
    monitor._checked_monotonic["线路"] -= 121
    assert monitor.snapshot()["status"] == "unknown"


def test_mail_retry_and_no_duplicate(monitor, monkeypatch):
    monitor.mail = {"enabled": True}
    sent = []
    monkeypatch.setattr(monitor, "probe", fail)
    monkeypatch.setattr(monitor, "send_mail", lambda *args: sent.append(args))
    monitor.check()
    monitor.check()
    monitor.check()
    assert sent == [("线路", "down")]
    monkeypatch.setattr(monitor, "probe", lambda _: None)
    monitor.check()
    monitor.check()
    assert sent == [("线路", "down"), ("线路", "up")]


def test_failed_mail_retried_without_losing_state(monitor, monkeypatch):
    monitor.mail = {"enabled": True}
    monkeypatch.setattr(monitor, "probe", fail)
    def send(*_):
        raise smtplib.SMTPException("unavailable")
    monkeypatch.setattr(monitor, "send_mail", send)
    monitor.check()
    monitor.check()
    assert monitor.snapshot()["status"] == "down"
    assert monitor.snapshot()["mail_error"] == "SMTPException"
    sent = []
    monkeypatch.setattr(monitor, "send_mail", lambda *args: sent.append(args))
    monitor.check()
    assert sent == [("线路", "down")]
    assert monitor.snapshot()["mail_error"] is None


def test_stop_signal_prevents_probing(monitor, monkeypatch):
    def unexpected(_):
        pytest.fail("停止后不应探测")
    monkeypatch.setattr(monitor, "probe", unexpected)
    monitor.stop_event.set()
    monitor.check()
    assert monitor.snapshot()["status"] == "unknown"


def test_snapshot_is_independent(monitor):
    result = monitor.snapshot()
    result["targets"][0]["name"] = "changed"
    assert monitor.snapshot()["targets"][0]["name"] == "线路"


def test_invalid_target_rejected(monitor_module):
    with pytest.raises(ValueError):
        monitor_module({"targets": []}, logging.getLogger("test"), Event())


def test_monitor_plugin_runs_in_host(repository, tmp_path):
    config = load_config(repository / "config/host.toml")
    with socket.socket() as target:
        target.bind(("127.0.0.1", 0))
        target.listen()
        port = target.getsockname()[1]
        spec = replace(
            config.plugins[0], id="intranet_watch", root=repository / "examples/intranet_watch",
            app=None, factory="plugin:create_plugin", domains=("watch.test",),
            settings={"targets": [
                {"name": "本机测试线路", "kind": "tcp", "host": "127.0.0.1", "port": port}
            ]},
        )
        host = Host(replace(config, data_dir=tmp_path, plugins=(spec,)))
        try:
            host.start()
            client = Client(host.app, Response)
            deadline = time.monotonic() + 3
            while True:
                response = client.get("/api/status", base_url="http://watch.test")
                if response.json["status"] == "up" or time.monotonic() > deadline:
                    break
                time.sleep(0.01)
            assert response.json["status"] == "up"
            assert response.headers["Cache-Control"] == "no-store"
            page = client.get("/", base_url="http://watch.test")
            assert "本机测试线路" in page.text
        finally:
            host.close()


def test_http_probe_checks_body_and_read_limit(monitor, monkeypatch):
    import sys
    module = sys.modules[monitor.__class__.__module__]
    reads = []

    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def read(self, limit):
            reads.append(limit)
            return b"healthy"

    monkeypatch.setattr(module, "urlopen", lambda *args, **kw: Response())
    target = {"kind": "http", "url": "https://example.invalid", "expected_text": "healthy"}
    monitor.probe(target)
    assert reads == [65536]
    with pytest.raises(ValueError, match="内容不符"):
        monitor.probe(dict(target, expected_text="different"))


def test_smtp_uses_tls_and_password_environment(monitor, monkeypatch):
    import sys
    module = sys.modules[monitor.__class__.__module__]
    calls = []

    class SMTP:
        def __init__(self, *args, **kwargs):
            calls.append((args, kwargs))

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def starttls(self, *, context):
            assert context.check_hostname
            calls.append("tls")

        def login(self, username, password):
            calls.append((username, password))

        def send_message(self, message):
            calls.append(message["Subject"])
            return {}

    monkeypatch.setenv("TEST_SMTP_PASSWORD", "test-password")
    monkeypatch.setattr(module.smtplib, "SMTP", SMTP)
    monitor.mail = {
        "host": "mail.invalid", "port": 587, "security": "starttls",
        "username": "test", "password_env": "TEST_SMTP_PASSWORD",
        "sender": "sender@example.invalid", "recipients": ["to@example.invalid"],
    }
    monitor.send_mail("线路", "down")
    assert "tls" in calls
    assert ("test", "test-password") in calls
    assert calls[-1] == "[MiniHost] 线路 断连"
