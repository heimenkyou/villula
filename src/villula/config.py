"""读取宿主配置及插件清单，不导入业务代码。"""

import re
import tomllib
from dataclasses import dataclass
from ipaddress import ip_address
from pathlib import Path


def read_toml(path: Path) -> dict:
    """读取 UTF-8 TOML 文件。"""
    with path.open("rb") as stream:
        return tomllib.load(stream)


def normalize_domain(value: str) -> str:
    """统一配置中的域名表示，仅接受不含端口的 DNS 名称。"""
    domain = value.rstrip(".").encode("idna").decode("ascii").lower()
    if len(domain) > 253 or not all(
        re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
        for label in domain.split(".")
    ):
        raise ValueError(f"无效域名：{value}")
    return domain


@dataclass(frozen=True)
class PluginSpec:
    """已验证的插件入口与部署配置。"""

    id: str
    root: Path
    domains: tuple[str, ...]
    app: str | None
    factory: str | None
    requirements: Path | None
    settings: dict
    prefix: str = ""
    exclusive_domain: bool = False
    critical: bool = False


@dataclass(frozen=True)
class Config:
    """单个宿主实例的运行配置。"""

    root: Path
    listen: str
    port: int
    http_threads: int
    job_threads: int
    trusted_proxy: str | None
    data_dir: Path
    plugins: tuple[PluginSpec, ...]
    source_path: Path | None = None
    log_dir: Path | None = None
    max_request_body_bytes: int = 32 * 1024 * 1024
    declarations: tuple[dict, ...] = ()


def load_config(path: Path, *, content: str | None = None) -> Config:
    """验证插件清单、域名唯一性和配置路径。"""
    path = path.resolve()
    raw = read_toml(path) if content is None else tomllib.loads(content)
    root = (path.parent / raw.get("root", ".")).resolve()
    server = raw.get("server", {})
    specs = []
    ids: set[str] = set()
    for item in raw.get("plugins", []):
        if not isinstance(item.get("path"), str) or not item["path"]:
            raise ValueError("插件路径必须为非空字符串")
        if type(item.get("enabled", True)) is not bool:
            raise ValueError("插件 enabled 必须为布尔值")
        if not isinstance(item.get("domains", []), list) or not all(
            isinstance(name, str) for name in item.get("domains", [])
        ):
            raise ValueError("插件 domains 必须为字符串数组")
        names = tuple(normalize_domain(name) for name in item.get("domains", []))
        prefix = item.get("prefix", "")
        if not isinstance(prefix, str) or prefix and not re.fullmatch(
            r"/[a-zA-Z0-9_-]+(?:/[a-zA-Z0-9_-]+)*", prefix
        ):
            raise ValueError("插件路径前缀无效")
        if not item.get("enabled", True):
            continue
        plugin_root = (root / item["path"]).resolve()
        manifest = read_toml(plugin_root / "plugin.toml")
        plugin_id = manifest["id"]
        if not re.fullmatch(r"[a-z][a-z0-9_]*", plugin_id) or plugin_id in ids:
            raise ValueError(f"插件标识无效或重复：{plugin_id}")
        ids.add(plugin_id)
        exclusive_domain = manifest.get("exclusive_domain", False)
        critical = manifest.get("critical", False)
        if type(exclusive_domain) is not bool or type(critical) is not bool:
            raise ValueError(
                f"插件 {plugin_id} 的 exclusive_domain 与 critical 必须为布尔值"
            )
        app = manifest.get("app")
        factory = manifest.get("factory")
        if not app and not factory:
            raise ValueError(f"插件 {plugin_id} 缺少 app 或 factory 入口")
        settings = read_toml((root / item["settings"]).resolve()) if "settings" in item else {}
        requirements = manifest.get("requirements")
        req_path = (plugin_root / requirements).resolve() if requirements else None
        if req_path is not None and not req_path.is_file():
            raise ValueError(f"依赖文件不存在：{req_path}")
        specs.append(
            PluginSpec(
                plugin_id, plugin_root, names, app, factory, req_path, settings,
                prefix, exclusive_domain, critical,
            )
        )

    # 声明独占域名的插件必须使用根路径，同域名的其他插件必须挂到非空前缀下
    for owner in (spec for spec in specs if spec.exclusive_domain):
        if owner.prefix:
            raise ValueError(f"插件 {owner.id} 声明独占域名时必须使用根路径")
        for other in specs:
            if other is owner or not (set(owner.domains) & set(other.domains)):
                continue
            if not other.prefix:
                raise ValueError(
                    f"插件 {other.id} 与插件 {owner.id} 共用域名时必须设置 prefix"
                )

    mounts: set[tuple[str, str]] = set()
    for spec in specs:
        for name in spec.domains:
            key = (name, spec.prefix)
            if key in mounts:
                raise ValueError(f"域名重复：{name}")
            mounts.add(key)

    port = server.get("port", 8000)
    http_threads = server.get("http_threads", 4)
    job_threads = server.get("job_threads", 2)
    if not all(type(value) is int for value in (port, http_threads, job_threads)) or (
        not 1 <= port <= 65535 or min(http_threads, job_threads) < 1
    ):
        raise ValueError("端口或线程数无效")
    listen = server.get("listen", "127.0.0.1")
    ip_address(listen)
    trusted_proxy = server.get("trusted_proxy")
    if trusted_proxy is not None:
        ip_address(trusted_proxy)
    body_mb = server.get("max_request_body_mb", 32)
    if type(body_mb) is not int or not 1 <= body_mb <= 256:
        raise ValueError("请求体限制必须在 1 至 256 MiB 之间")
    return Config(
        root=root,
        listen=listen,
        port=port,
        http_threads=http_threads,
        job_threads=job_threads,
        trusted_proxy=trusted_proxy,
        data_dir=(root / raw.get("data_dir", "data")).resolve(),
        plugins=tuple(specs),
        source_path=path,
        log_dir=(root / raw.get("log_dir", "logs")).resolve(),
        max_request_body_bytes=body_mb * 1024 * 1024,
        declarations=tuple(raw.get("plugins", [])),
    )
