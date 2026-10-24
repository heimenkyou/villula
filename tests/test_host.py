import sys
from threading import Event

import pytest
from werkzeug.test import Client
from werkzeug.wrappers import Response

from minihost.host import Host


def simple_plugin(plugin_id, domain, text):
    """生成同名模块，验证命名空间隔离。"""
    return {
        "manifest": f'id="{plugin_id}"\napp="app:app"',
        "domains": [domain],
        "files": {
            "value.py": f'TEXT = "{text}"',
            "app.py": (
                'from flask import Flask, request, url_for, redirect, render_template\n'
                'from .value import TEXT\n'
                'app = Flask(__name__)\n'
                '@app.route("/api/echo", methods=["GET", "POST"])\n'
                'def echo():\n'
                '    return {"text": TEXT, "path": request.path, '
                '"query": request.args.to_dict(), "body": request.get_json(silent=True)}\n'
                '@app.get("/redirect")\n'
                'def go():\n'
                '    return redirect(url_for("echo"))\n'
                '@app.get("/page")\n'
                'def page():\n'
                '    return render_template("page.html", text=TEXT)\n'
            ),
            "templates/page.html": "<p>{{ text }}</p>",
            "static/style.css": "body { color: green; }",
        },
    }


def test_domains_keep_paths_body_and_redirect(project):
    host = Host(project([
        simple_plugin("one", "one.test", "one"),
        simple_plugin("two", "two.test", "two"),
    ]))
    original_path = list(sys.path)
    try:
        host.start()
        client = Client(host.app, Response)
        result = client.post("/api/echo?a=b", base_url="http://ONE.test:8000", json={"x": 1})
        assert result.json == {
            "text": "one", "path": "/api/echo", "query": {"a": "b"}, "body": {"x": 1}
        }
        assert client.get("/api/echo", base_url="http://two.test").json["text"] == "two"
        redirect = client.get("/redirect", base_url="http://one.test")
        assert redirect.headers["Location"] == "/api/echo"
        assert client.get("/page", base_url="http://one.test").text == "<p>one</p>"
        assert client.get("/page", base_url="http://two.test").text == "<p>two</p>"
        assert client.get("/static/style.css", base_url="http://one.test").status_code == 200
        assert sys.path == original_path
    finally:
        host.close()
    assert not any(name.startswith(host._namespace) for name in sys.modules)


@pytest.mark.parametrize("host_header", [
    "unknown.test", "", "a.test:99999", "a.test:bad", "a.test/evil", "a.test evil",
])
def test_unknown_or_malformed_host(project, host_header):
    host = Host(project([simple_plugin("one", "a.test", "one")]))
    try:
        host.start()
        result = Client(host.app, Response).get("/api/echo", headers={"Host": host_header})
        assert result.status_code == 404
    finally:
        host.close()


TASK_PLUGIN = '''
class Plugin:
    def __init__(self, context):
        self.context = context
        self.stopped = False
    def start(self):
        self.context.add_job("tick", lambda: None, seconds=60)
    def stop(self):
        assert self.context.stop_event.is_set()
        self.stopped = True
def create(context):
    return Plugin(context)
'''


def test_task_ids_defaults_and_stop(project):
    host = Host(project([
        {"manifest": f'id="{name}"\nfactory="plugin:create"',
         "files": {"plugin.py": TASK_PLUGIN}}
        for name in ("one", "two")
    ]))
    host.start()
    jobs = host.scheduler.get_jobs()
    assert {job.id for job in jobs} == {"one:tick", "two:tick"}
    assert all(job.max_instances == 1 and job.coalesce for job in jobs)
    instances = [loaded.instance for loaded in host.plugins]
    host.close()
    host.close()
    assert all(instance.stopped for instance in instances)
    with pytest.raises(RuntimeError):
        host.start()


def test_startup_failure_cleans_up(project):
    host = Host(project([
        {"manifest": 'id="one"\nfactory="plugin:create"',
         "files": {"plugin.py": TASK_PLUGIN}},
        {"manifest": 'id="broken"\napp="missing:app"'},
    ]))
    with pytest.raises(ModuleNotFoundError):
        host.start()
    assert host.plugins[0].instance.stopped
    assert not host.scheduler.running
    assert not any(name.startswith(host._namespace) for name in sys.modules)


def test_immediate_job_runs(project):
    host = Host(project([]))
    done = Event()
    try:
        host.start()
        from minihost.api import PluginContext
        context = PluginContext("test", host.config.data_dir, {}, host.scheduler)
        context.add_job("once", done.set, seconds=60, immediate=True)
        assert done.wait(3)
    finally:
        host.close()


def test_flask_exception_does_not_break_other_plugin(project):
    broken = simple_plugin("one", "one.test", "one")
    broken["files"]["app.py"] += '\n@app.get("/fail")\ndef fail():\n    raise ValueError("test")\n'
    host = Host(project([broken, simple_plugin("two", "two.test", "two")]))
    try:
        host.start()
        client = Client(host.app, Response)
        assert client.get("/fail", base_url="http://one.test").status_code == 500
        assert client.get("/api/echo", base_url="http://two.test").status_code == 200
    finally:
        host.close()
