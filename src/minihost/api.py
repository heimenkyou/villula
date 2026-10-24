"""插件可以使用的宿主能力。"""

import logging
from datetime import UTC, datetime
from pathlib import Path
from threading import Event


class PluginContext:
    """向插件提供独立数据目录、日志、停止信号与共享调度能力。"""

    def __init__(self, plugin_id: str, data_dir: Path, settings: dict, scheduler, host=None):
        self.id = plugin_id
        self.data_dir = data_dir
        self.settings = settings
        self.logger = logging.getLogger(f"minihost.plugins.{plugin_id}")
        self.stop_event = Event()
        self._scheduler = scheduler
        self.host = host

    def add_job(self, job_id: str, function, trigger="interval", *, immediate=False, **options):
        """注册命名空间内的任务，默认合并延迟执行并禁止同任务重叠。"""
        if not job_id or ":" in job_id:
            raise ValueError("任务标识不能为空或包含冒号")
        options.setdefault("max_instances", 1)
        options.setdefault("coalesce", True)
        options.setdefault("misfire_grace_time", 30)
        if immediate:
            options["next_run_time"] = datetime.now(UTC)
        return self._scheduler.add_job(
            function, trigger, id=f"{self.id}:{job_id}", **options
        )
