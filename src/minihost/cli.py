"""命令行启动和部署前依赖清单生成。"""

import argparse
import logging
import os
import shutil
import signal
import subprocess
import sys
from importlib.metadata import requires
from pathlib import Path
from threading import Event

from packaging.requirements import Requirement
from waitress import create_server, wasyncore

from .config import Config, load_config
from .host import Host
from .logs import attach_file_log


def lock_dependencies(config: Config, output: Path) -> None:
    """由 uv 统一解析宿主与启用插件依赖，输出带哈希的部署锁文件。"""
    uv = shutil.which("uv")
    if uv is None:
        raise RuntimeError("未找到 uv，请安装 uv 并加入 PATH")
    lines = ["# 宿主运行依赖，由 minihost lock 生成。"]
    for value in requires("minihost") or []:
        requirement = Requirement(value)
        if requirement.marker is None or requirement.marker.evaluate({"extra": ""}):
            lines.append(value)
    output = output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    host_requirements = output.parent / "host-requirements.in"
    host_requirements.write_text("\n".join(lines) + "\n", encoding="utf-8")
    inputs = [str(host_requirements)] + [
        str(spec.requirements) for spec in config.plugins if spec.requirements
    ]
    subprocess.run([
        uv, "pip", "compile", *inputs, "--output-file", str(output), "--generate-hashes", "--quiet",
        "--python-version", f"{sys.version_info.major}.{sys.version_info.minor}",
    ], check=True, cwd=config.root)


def serve(config: Config, shutdown: Event) -> bool:
    """使用单个 HTTP 入口运行宿主，退出时先停止请求再释放插件。"""
    host = Host(config, restart_callback=shutdown.set if os.environ.get("MINIHOST_MANAGED") == "1" else None)
    file_handler = attach_file_log(config.log_dir or config.root / "logs")
    sockets = {}
    server = None
    try:
        options = {}
        if config.trusted_proxy:
            options.update(
                trusted_proxy=config.trusted_proxy,
                trusted_proxy_headers={"x-forwarded-proto", "x-forwarded-for"},
            )
        server = create_server(
            lambda environ, start_response: host.app(environ, start_response),
            host=config.listen,
            port=config.port,
            threads=config.http_threads,
            map=sockets,
            max_request_body_size=config.max_request_body_bytes,
            **options,
        )
        # 先成功占用监听端口，避免重复启动时短暂执行第二份后台任务。
        host.start()
        logging.getLogger(__name__).info("HTTP 监听 %s:%s", config.listen, config.port)
        while not shutdown.is_set():
            wasyncore.loop(timeout=0.5, count=1, map=sockets)
    finally:
        if server is not None:
            # 保持网络事件循环运行，让正在处理的请求完成响应写入。
            server.accepting = False
            server.task_dispatcher.set_thread_count(0)
            while server.task_dispatcher.threads or any(
                channel.total_outbufs_len for channel in list(server.active_channels.values())
            ):
                wasyncore.loop(timeout=0.1, count=1, map=sockets)
            server.close()
            server.task_dispatcher.shutdown(timeout=30)
        wasyncore.close_all(sockets)
        host.close()
        logging.getLogger().removeHandler(file_handler)
        file_handler.close()
    return host.restart_requested


def main(argv=None) -> int:
    """执行配置检查、依赖清单生成或常驻服务。"""
    parser = argparse.ArgumentParser(description="轻量 Python 插件宿主")
    parser.add_argument("--config", type=Path, default=Path("config/host.toml"))
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("run", help="启动全部启用的插件")
    commands.add_parser("check", help="验证配置及清单，不导入或执行插件")
    credentials = commands.add_parser("admin-init", help="创建私有管理员凭据文件")
    credentials.add_argument("--output", type=Path, default=Path(".runtime/admin-credentials.json"))
    dependencies = commands.add_parser("lock", help="使用 uv 解析全部启用插件的部署依赖")
    dependencies.add_argument("--output", type=Path, default=Path(".runtime/requirements.lock"))
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s"
    )
    try:
        config = load_config(args.config)
        if args.command == "check":
            print(f"配置检查通过，启用插件：{len(config.plugins)}")
        elif args.command == "admin-init":
            from .builtins.control import initialize_credentials
            initialize_credentials(args.output)
            print(f"管理员凭据文件已创建：{args.output.resolve()}")
        elif args.command == "lock":
            lock_dependencies(config, args.output)
            print(f"部署锁文件已生成：{args.output.resolve()}")
        else:
            shutdown = Event()
            previous = {}
            try:
                for signum in (signal.SIGINT, signal.SIGTERM):
                    previous[signum] = signal.signal(signum, lambda *_: shutdown.set())
                if serve(config, shutdown):
                    return 75
            finally:
                for signum, handler in previous.items():
                    signal.signal(signum, handler)
    except Exception:
        logging.getLogger(__name__).exception("操作失败")
        return 1
    return 0
