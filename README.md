# MiniHost

![访问量](https://count.getloli.com/get/@heimenkyou-minihost?theme=moebooru)

**把多个 Python 小服务塞进同一个进程里跑，省内存、好管理。**

低配服务器（比如 1C1G）上常跑着好几个小项目——状态页、Webhook、定时脚本、临时文件分享。如果每个服务单开一个 Python 进程和端口，光是空载内存就吃不消；全写进同一个大项目里，代码、依赖和 Git 记录又会混成一团。

MiniHost 做的事情很简单：

- **共用进程，省内存**：所有服务共享 1 个 Web 服务器（Waitress）和 1 个定时调度器（APScheduler）。0.1.0 原型本地实测：3 个轻量 Flask 服务合并后，私有提交内存从约 79.80 MiB 降至约 30.46 MiB（不含数据库驱动与业务数据）。
- **已有后端零改动迁入**：现有的 Flask / WSGI 后端（只要启动入口放在 `if __name__ == "__main__":` 下）不用改业务代码，补一个 3 行的 `plugin.toml` 就能装进来共享内存，同时保留各自目录、配置和 Git 仓库。
- **单端口分流，内网免公网域名**：所有服务共用 1 个端口，不抢端口。配置里的 `domains` 只是分流用的标识（比如 `api.local`），不需要公网域名；纯内网甚至可以直接全挂在 `127.0.0.1` 或 `localhost` 下，用 `prefix`（如 `/app1`、`/app2`）按路径区分。
- **统一锁依赖**：部署前执行 `minihost lock`，把宿主与所有启用服务的依赖合并成一份带哈希的锁文件。

```text
                    ┌─────────────────────────┐
                    │  HTTPS:443 (OpenResty)  │
                    └────────────┬────────────┘
                                 │ proxy_pass (Host: *.example.com)
                                 ▼
┌─────────────────────────────────────────────────────────────────┐
│                      MiniHost (:8000)                           │
│  ┌───────────────────────────────────────────────────────────┐  │
│  │                Waitress WSGI Server (多线程)               │  │
│  └─────────────────────────────┬─────────────────────────────┘  │
│                                │                                │
│                     ┌──────────┴──────────┐                     │
│                     ▼                     ▼                     │
│           DomainRouter (Host)    PathRouter (/prefix)           │
│                     │                     │                     │
│         ┌───────────┼───────────┬─────────┴─────────┐           │
│         ▼           ▼           ▼                   ▼           │
│    hello.local  watch.local  api.local         admin.local      │
│     (示例服务)  (监控插件)  (业务应用)       (内置控制台)       │
│                                                                 │
│  ┌───────────────────────────────────────────────────────────┐  │
│  │              APScheduler 统一任务线程池 (UTC)             │  │
│  └───────────────────────────────────────────────────────────┘  │
└─────────────────────────────────────────────────────────────────┘
```

## 适用边界

- **仅支持 WSGI**：不支持 ASGI 与 WebSocket。
- **共享解释器**：所有插件共用同一套第三方库版本与进程权限，不提供进程级安全隔离，不要加载不可信代码。
- **无单插件热重载**：更新代码或配置后需重启宿主进程（配合 systemd 退出码 `75` 可由管理页触发整体重启）。

---

## 快速上手

环境要求：Python 3.11+、[uv](https://docs.astral.sh/uv/)。

1. 同步依赖并运行测试：

```powershell
uv sync --locked
uv run pytest -q
```

2. 检查配置并启动默认宿主（默认启用 `examples/hello` 与 `plugins/` 下配置的启用项）：

```powershell
uv run minihost check
uv run minihost run
```

3. 发送带 `Host` 请求头的验证请求（未登记域名或裸 IP 访问返回 `404`）：

```powershell
curl.exe -H "Host: hello.localhost" "http://127.0.0.1:8000/api/echo?message=hello"
```

预期返回：

```json
{"body":null,"path":"/api/echo","query":{"message":"hello"},"scheme":"http","service":"hello"}
```

示例应用也可脱离宿主独立运行：

```powershell
uv run flask --app examples/hello/app.py run
```

---

## 编写一个最小插件

在 `plugins/sample_service/` 下创建插件目录（`plugins/*` 已被宿主 `.gitignore` 忽略，可独立维护 Git 仓库）：

`plugins/sample_service/plugin.toml`：

```toml
id = "sample_service"
app = "app:app"
requirements = "pyproject.toml"
```

`plugins/sample_service/app.py`：

```python
from flask import Flask, jsonify

app = Flask(__name__)

@app.get("/")
def index():
    return jsonify({"status": "ok"})

if __name__ == "__main__":
    app.run(port=5000)
```

在宿主配置文件（如 `config/local.toml`）中注册：

```toml
root = ".."
data_dir = "data"

[server]
listen = "127.0.0.1"
port = 8000

[[plugins]]
path = "plugins/sample_service"
domains = ["api.example.com"]
```

如果插件需要后台定时任务、常驻线程或读取私有配置，可在 `plugin.toml` 中声明 `factory = "plugin:create_plugin"`，通过宿主注入的 `PluginContext` 使用 `data_dir`、`settings`、`logger`、`stop_event` 和 `add_job()`。完整字段与生命周期说明见 [插件开发指南](docs/插件开发指南.md)。

---

## 内置插件与生产部署

MiniHost 自带两个内置插件（默认关闭，按需在配置中启用）：

- **`control`（管理控制台）**：查看插件与任务状态、读取日志尾部、在线编辑已登记的 TOML 配置，并在 systemd 托管下触发整体重启。详情见 [管理控制台](docs/管理控制台.md)。
- **`static_files`（静态文件分发）**：在已有域名的路径前缀下托管单文件或 ZIP 静态站点，支持访问限额与自动过期清理。详情见 [静态文件分发](docs/静态文件分发.md)。

生产环境通常由 OpenResty/Nginx 终止 HTTPS 并转发请求至 `127.0.0.1:8000`，由 systemd 托管进程（配置模板见 [`deploy/openresty.conf`](deploy/openresty.conf) 与 [`deploy/minihost.service`](deploy/minihost.service)）。完整步骤见 [生产部署指南](docs/生产部署指南.md)。

---

## 常用命令

```powershell
minihost [--config PATH] run                  # 启动宿主（默认读取 config/host.toml）
minihost [--config PATH] check                # 校验配置与插件清单（不导入业务代码）
minihost [--config PATH] lock [--output PATH] # 合并依赖并生成带哈希锁文件
minihost admin-init [--output PATH]           # 生成管理控制台凭据文件
```

---

## 文档索引

| 主题 | 文档 | 说明 |
| :--- | :--- | :--- |
| **插件开发** | [插件开发指南](docs/插件开发指南.md) | 清单格式、导入隔离、生命周期回调、定时任务与常驻线程 |
| **配置与命令** | [配置与参数参考](docs/配置与参数参考.md) | CLI 参数、宿主与插件配置项、路由规则与系统限制 |
| **生产部署** | [生产部署指南](docs/生产部署指南.md) | 依赖锁定、虚拟环境构建、systemd 与 OpenResty 配置 |
| **管理控制台** | [管理控制台](docs/管理控制台.md) | 凭据初始化、登录安全策略、在线配置编辑与重启机制 |
| **静态文件分发** | [静态文件分发](docs/静态文件分发.md) | 静态发布配置、ZIP 上传校验与自动过期清理 |
| **监控插件样例** | [监控插件示例](docs/监控插件示例.md) | `examples/intranet_watch`：HTTP/TCP 探测、状态机与邮件通知 |
| **故障排查** | [故障排查](docs/故障排查.md) | 404 诊断、启动失败、管理页报错与依赖冲突处理 |

---

## 开源协议

本项目基于 [AGPL-3.0](LICENSE) 协议开源。通过 `plugin.toml` 挂载的独立业务插件可自行选择协议。
