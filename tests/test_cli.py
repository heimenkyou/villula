import json
import logging
import socket
import time
from dataclasses import replace
from threading import Event, Thread
from urllib.error import URLError
from urllib.request import Request, urlopen

from minihost.cli import lock_dependencies, main, serve
from minihost.config import load_config


def test_check_does_not_import_plugin(project, tmp_path):
    project([{"manifest": 'id="one"\napp="missing:app"'}])
    assert main(["--config", str(tmp_path / "host.toml"), "check"]) == 0


def test_lock_includes_host_and_all_plugins(project, tmp_path, monkeypatch):
    config = project([
        {"manifest": f'id="{name}"\napp="app:app"\nrequirements="requirements.txt"',
         "files": {"requirements.txt": requirement}}
        for name, requirement in (("one", "Flask<3"), ("two", "Flask>=3"))
    ])
    output = tmp_path / "requirements.lock"
    calls = []
    monkeypatch.setattr("minihost.cli.shutil.which", lambda _: "uv")
    monkeypatch.setattr("minihost.cli.subprocess.run", lambda *args, **kw: calls.append(args[0]))
    lock_dependencies(config, output)
    text = (tmp_path / "host-requirements.in").read_text(encoding="utf-8")
    assert "APScheduler" in text
    assert "waitress" in text
    assert not any(line.startswith("pytest") for line in text.splitlines())
    assert all(str(spec.requirements) in calls[0] for spec in config.plugins)
    assert calls[0][:3] == ["uv", "pip", "compile"]
    assert "--generate-hashes" in calls[0]


def test_real_http_and_clean_shutdown(repository, tmp_path):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    config = replace(
        load_config(repository / "config/host.toml"), port=port, data_dir=tmp_path / "data"
    )
    shutdown = Event()
    errors = []
    def run():
        try:
            serve(config, shutdown)
        except Exception as exc:
            logging.getLogger(__name__).exception("测试服务执行失败")
            errors.append(exc)
    thread = Thread(target=run)
    thread.start()
    try:
        request = Request(
            f"http://127.0.0.1:{port}/api/echo?key=value",
            data=b'{"message":"hello"}',
            headers={"Host": "hello.localhost", "Content-Type": "application/json",
                     "X-Forwarded-Proto": "https"},
        )
        deadline = time.monotonic() + 5
        while True:
            try:
                with urlopen(request, timeout=1) as response:
                    result = json.load(response)
                break
            except URLError:
                if errors or time.monotonic() > deadline:
                    raise
                time.sleep(0.05)
        assert result["path"] == "/api/echo"
        assert result["query"] == {"key": "value"}
        assert result["body"] == {"message": "hello"}
        assert result["scheme"] == "https"
    finally:
        shutdown.set()
        thread.join(5)
    assert not thread.is_alive()
    assert not errors


def test_managed_restart_exit_code(project, tmp_path, monkeypatch):
    project([])
    monkeypatch.setattr("minihost.cli.serve", lambda *_: True)
    assert main(["--config", str(tmp_path / "host.toml"), "run"]) == 75
