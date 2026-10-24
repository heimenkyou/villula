import http.client
import logging
import socket
from dataclasses import replace
from threading import Event, Thread

from minihost.cli import serve


def test_shutdown_finishes_active_response(project, monkeypatch):
    config = project([{"manifest": 'id="one"\napp="app:app"', "domains": ["one.test"]}])
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    config = replace(config, port=port)
    ready = Event()
    entered = Event()
    release = Event()
    shutdown = Event()
    body = b"a" * (2 * 1024 * 1024)
    result = []
    errors = []

    def application(environ, start_response):
        entered.set()
        assert release.wait(5)
        start_response("200 OK", [("Content-Length", str(len(body)))])
        return [body]

    monkeypatch.setattr("minihost.host.load_entry", lambda *_: application)
    from minihost import cli
    original = cli.create_server

    def create(*args, **kwargs):
        server = original(*args, **kwargs)
        ready.set()
        return server

    monkeypatch.setattr(cli, "create_server", create)

    def run():
        try:
            serve(config, shutdown)
        except Exception as exc:
            logging.getLogger(__name__).exception("测试服务执行失败")
            errors.append(exc)

    def request():
        try:
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                connection.request("GET", "/", headers={"Host": "one.test"})
                result.append(connection.getresponse().read())
            finally:
                connection.close()
        except Exception as exc:
            logging.getLogger(__name__).exception("测试请求执行失败")
            errors.append(exc)

    server_thread = Thread(target=run)
    request_thread = Thread(target=request)
    server_thread.start()
    try:
        assert ready.wait(3)
        request_thread.start()
        assert entered.wait(3)
        shutdown.set()
        assert server_thread.is_alive()
        release.set()
    finally:
        release.set()
        shutdown.set()
        if request_thread.ident is not None:
            request_thread.join(7)
        server_thread.join(7)
    assert not server_thread.is_alive()
    assert not request_thread.is_alive()
    assert not errors
    assert result == [body]
