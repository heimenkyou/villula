"""管理插件的初始化、任务调度和资源释放。"""

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from threading import Lock
from uuid import uuid4

from apscheduler.events import EVENT_JOB_ERROR, EVENT_JOB_EXECUTED, EVENT_JOB_MISSED
from apscheduler.executors.pool import ThreadPoolExecutor
from apscheduler.schedulers.background import BackgroundScheduler

from .api import PluginContext
from .config import Config, PluginSpec
from .loader import create_namespace, load_entry, unload_namespace
from .logs import AccessLog
from .routing import DomainRouter, PathRouter

logger = logging.getLogger(__name__)


@dataclass
class LoadedPlugin:
    """保存需要统一关闭的插件实例和上下文。"""

    context: PluginContext
    instance: object | None = None
    spec: PluginSpec | None = None
    app: object | None = None
    state: str = "starting"
    error: str | None = None
    stopped: bool = False


class Host:
    """一个实例只启动一次，失败时停止全部已初始化插件。"""

    def __init__(self, config: Config, restart_callback=None):
        self.config = config
        self.scheduler = BackgroundScheduler(
            executors={"default": ThreadPoolExecutor(config.job_threads)}, timezone="UTC"
        )
        self.plugins: list[LoadedPlugin] = []
        self.app = DomainRouter({})
        self._namespace = f"_minihost_{uuid4().hex}"
        self._used = False
        self._closed = False
        self._restart_callback = restart_callback
        self.restart_requested = False
        self.started_at = datetime.now(UTC).isoformat()
        self._job_lock = Lock()
        self._job_results: dict[str, dict] = {}
        self.scheduler.add_listener(
            self._job_event, EVENT_JOB_EXECUTED | EVENT_JOB_ERROR | EVENT_JOB_MISSED
        )

    def _job_event(self, event):
        if event.code == EVENT_JOB_ERROR:
            plugin_id = event.job_id.split(":", 1)[0]
            logging.getLogger(f"minihost.plugins.{plugin_id}.jobs").error(
                "任务失败 job=%s exception=%s", event.job_id, type(event.exception).__name__
            )
        with self._job_lock:
            self._job_results[event.job_id] = {
                "id": event.job_id,
                "state": "error" if event.code == EVENT_JOB_ERROR else (
                    "missed" if event.code == EVENT_JOB_MISSED else "ok"
                ),
                "updated_at": datetime.now(UTC).isoformat(),
                "error": type(event.exception).__name__ if event.code == EVENT_JOB_ERROR else None,
            }
            if len(self._job_results) > 1000:
                del self._job_results[next(iter(self._job_results))]

    def get_plugin(self, plugin_id: str):
        """返回已加载的插件记录，供可信内置插件协作。"""
        return next((plugin for plugin in self.plugins if plugin.context.id == plugin_id), None)

    def status(self) -> dict:
        """返回生命周期和最近任务结果，不调用可能阻塞的业务健康函数。"""
        plugins = [{
            "id": item.context.id, "state": item.state, "error": item.error,
            "domains": item.spec.domains, "prefix": item.spec.prefix,
        } for item in self.plugins]
        for declaration in self.config.declarations:
            if not declaration.get("enabled", True):
                plugins.append({
                    "id": str(declaration["path"]).replace("\\", "/").rstrip("/").split("/")[-1],
                    "state": "disabled", "error": None,
                    "domains": declaration.get("domains", []), "prefix": declaration.get("prefix", ""),
                })
        with self._job_lock:
            jobs = {name: dict(value) for name, value in self._job_results.items()}
        for job in self.scheduler.get_jobs():
            item = jobs.setdefault(job.id, {"id": job.id, "state": "waiting"})
            next_run = getattr(job, "next_run_time", None)
            item["next_run"] = next_run.isoformat() if next_run else None
        return {
            "started_at": self.started_at, "plugins": plugins, "jobs": list(jobs.values()),
            "can_restart": self._restart_callback is not None,
        }

    def request_restart(self) -> None:
        """请求有外部进程监督的宿主正常退出，由服务管理器重新启动。"""
        if self._restart_callback is None:
            raise RuntimeError("当前启动方式未启用服务管理器重启")
        logger.info("管理员请求重启宿主")
        self.restart_requested = True
        self._restart_callback()

    def _stop_plugin(self, loaded):
        if loaded.stopped:
            return
        loaded.context.stop_event.set()
        stop = getattr(loaded.instance, "stop", None)
        if stop:
            stop()
        loaded.stopped = True

    def _plugin_failed(self, loaded, exc):
        loaded.state = "failed"
        loaded.error = f"{type(exc).__name__}: {exc}"[:500]
        logger.exception("插件 %s 启动失败", loaded.context.id)
        for job in self.scheduler.get_jobs():
            if job.id.startswith(loaded.context.id + ":"):
                self.scheduler.remove_job(job.id)
        try:
            self._stop_plugin(loaded)
        except Exception:
            logger.exception("插件 %s 失败后的资源释放异常", loaded.context.id)

    def start(self) -> None:
        """先完成全部插件初始化，再允许定时任务运行。"""
        if self._used or self._closed:
            raise RuntimeError("宿主实例不能重复启动")
        self._used = True
        create_namespace(self._namespace, self.config.root)
        applications = {}
        managed = any(spec.id == "control" for spec in self.config.plugins)
        try:
            self.scheduler.start(paused=True)
            for spec in self.config.plugins:
                data_dir = self.config.data_dir / spec.id
                data_dir.mkdir(parents=True, exist_ok=True)
                context = PluginContext(spec.id, data_dir, spec.settings, self.scheduler, self)
                loaded = LoadedPlugin(context, spec=spec)
                self.plugins.append(loaded)
                namespace = f"{self._namespace}.{spec.id}"
                create_namespace(namespace, spec.root)
                try:
                    if spec.factory:
                        loaded.instance = load_entry(namespace, spec.factory)(context)
                    loaded.app = load_entry(namespace, spec.app) if spec.app else getattr(
                        loaded.instance, "app", None
                    )
                    if spec.domains and not callable(loaded.app):
                        raise ValueError(f"插件 {spec.id} 绑定了域名但未提供 WSGI 应用")
                except Exception as exc:
                    if not managed or spec.id == "control":
                        raise
                    self._plugin_failed(loaded, exc)
            for loaded in self.plugins:
                if loaded.state == "failed":
                    continue
                try:
                    start = getattr(loaded.instance, "start", None)
                    if start:
                        start()
                    loaded.state = "running"
                    for domain in loaded.spec.domains:
                        applications.setdefault(domain, []).append((
                            loaded.spec.prefix, AccessLog(loaded.app, loaded.context.id)
                        ))
                except Exception as exc:
                    if not managed or loaded.context.id == "control":
                        raise
                    self._plugin_failed(loaded, exc)
            applications = {domain: PathRouter(mounts) for domain, mounts in applications.items()}
            self.app = DomainRouter(applications)
            self.scheduler.resume()
            logger.info("宿主已启动，插件数量：%d", len(self.plugins))
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        """先发出停止信号，等待调度任务结束，再释放插件资源。"""
        if self._closed:
            return
        self._closed = True
        for loaded in self.plugins:
            loaded.context.stop_event.set()
        if self.scheduler.running:
            self.scheduler.pause()
            self.scheduler.shutdown(wait=True)
        for loaded in reversed(self.plugins):
            try:
                self._stop_plugin(loaded)
                if loaded.state != "failed":
                    loaded.state = "stopped"
            except Exception:
                logger.exception("插件 %s 关闭失败", loaded.context.id)
        self.app = DomainRouter({})
        unload_namespace(self._namespace)
