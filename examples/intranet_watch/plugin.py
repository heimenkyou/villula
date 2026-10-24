"""复用宿主 HTTP 服务和调度器的连接监控插件。"""

from flask import Flask, jsonify, render_template_string

from .monitor import Monitor

PAGE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta http-equiv="refresh" content="30"><title>内网连接状态</title></head>
<body><h1>内网连接状态：{{ result.status }}</h1>
<table><thead><tr><th>线路</th><th>状态</th><th>最近检测</th><th>连续失败</th></tr></thead>
<tbody>{% for target in result.targets %}<tr>
<td>{{ target.name }}</td><td>{{ target.status }}</td>
<td>{{ target.checked_at or '尚未检测' }}</td><td>{{ target.consecutive_failures }}</td>
</tr>{% endfor %}</tbody></table>
{% if result.mail_error %}<p>邮件发送异常：{{ result.mail_error }}</p>{% endif %}
</body></html>"""


class Plugin:
    """只注册检测任务，实际执行由宿主共享线程池负责。"""

    def __init__(self, context):
        self.context = context
        self.monitor = Monitor(context.settings, context.logger, context.stop_event)
        self.app = Flask(__name__)
        self.app.add_url_rule("/api/status", view_func=self.status)
        self.app.add_url_rule("/", view_func=self.index)

    def start(self):
        """启动时立即检测，后续按配置间隔执行。"""
        self.context.add_job(
            "check", self.monitor.check, seconds=self.monitor.interval, immediate=True
        )

    def status(self):
        """提供不触发额外网络请求的状态快照。"""
        response = jsonify(self.monitor.snapshot())
        response.headers["Cache-Control"] = "no-store"
        return response

    def index(self):
        """通过自动转义模板展示状态，避免配置名称插入 HTML。"""
        return render_template_string(PAGE, result=self.monitor.snapshot()), {
            "Cache-Control": "no-store"
        }


def create_plugin(context):
    """构造插件，不在模块导入时启动检测。"""
    return Plugin(context)
