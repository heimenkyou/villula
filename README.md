# MiniHost

面向自用轻量服务的 Python 单进程插件宿主。每个服务保留独立目录、业务代码和子域名，共享 HTTP 服务器与任务调度器。

Python 3.11+；项目默认使用 Python 3.12，通过 **uv** 管理依赖、虚拟环境和锁文件。

## 本地运行

在项目根目录执行：

```powershell
uv sync --locked
uv run minihost check
uv run minihost run
```

默认只启用 `examples/hello`，监听 `127.0.0.1:8000`。请求必须携带配置中的域名，直接访问 IP 会返回 404：

```powershell
curl.exe -H "Host: hello.localhost" "http://127.0.0.1:8000/api/echo?message=hello"
```

按 Ctrl+C 退出。示例应用也可以独立开发：

```powershell
uv run --project examples/hello flask --app examples/hello/app.py run
```

自定义配置保存到 `config/local.toml`，使用 `uv run minihost --config config/local.toml run`。`check` 只检查配置及清单，不导入插件、不访问数据库、不运行任务，也不检查已安装依赖是否满足业务需求。

## 接入已有 Flask 服务

例如将业务后端作为独立 Git 仓库放在 `plugins/sample_service/`。宿主 Git 忽略 `plugins/` 下的业务项目。添加 `plugin.toml`：

```toml
id = "sample_service"
app = "app:app"
requirements = "pyproject.toml"
```

`app:app` 表示插件目录中的 `app.py` 暴露 WSGI 应用 `app`。也支持 `backend.app:app`。依赖文件可使用 `pyproject.toml` 或已有的 `requirements.txt`。

宿主配置：

```toml
root = ".."
data_dir = "data"

[server]
listen = "127.0.0.1"
port = 8000
http_threads = 4
job_threads = 2
trusted_proxy = "127.0.0.1"

[[plugins]]
path = "plugins/sample_service"
domains = ["api.example.com"]
```

`root` 相对于宿主配置文件；插件路径、插件设置文件和数据目录相对于 `root`；清单里的依赖文件相对于插件目录。也支持绝对路径。插件由配置明确启用，上传目录本身不会自动执行代码。`id` 使用小写字母开头的小写字母、数字和下划线。

在现有 OpenResty 站点配置中参考 [`deploy/openresty.conf`](deploy/openresty.conf)，保留 Host、请求路径和 HTTPS 协议信息。所有服务可反代到同一个端口；宿主按域名选择应用。业务客户端继续访问原域名和原接口路径。

### 导入与路径约定

- `app.run()` 必须放在 `if __name__ == "__main__":` 下；模块导入时不启动服务器、线程或无限循环。
- 本地入口以独立包命名空间加载，不修改全局 `sys.path`。同目录模块使用 `from .helpers import ...`，模板和静态资源按模块真实路径解析。
- 已有项目若使用绝对内部导入，推荐把业务包安装到共享环境，在清单中使用 `app = "installed:sample_backend.app:app"`。依赖文件同时声明该业务包，例如使用项目的 wheel 或完整的本地项目路径。此模式保留原包名，也要求包名不与其他插件冲突。
- 工厂入口使用 `factory = "plugin:create_plugin"`。工厂接收 `PluginContext`，返回带可选 `app`、`start()`、`stop()` 的对象；显式 `app` 入口优先。可以只配置工厂，不提供 HTTP 接口。
- 业务路径使用 `Path(__file__)` 或工厂收到的 `context.data_dir`，不要调用 `os.chdir()`。
- Flask 的默认 instance 目录受包命名空间影响；使用 instance 配置或文件的项目应显式指定独立 `instance_path`。插件持久化数据建议统一放入 `context.data_dir`。

接入时可能需要调整入口保护或内部导入；业务接口和数据库逻辑可继续保留。异步 ASGI 应用、WebSocket 不属于当前 WSGI 宿主范围。

## 插件依赖：uv 统一解析

宿主开发环境使用根目录 `pyproject.toml` 和 `uv.lock`。每个插件可独立使用自己的 `pyproject.toml`、`uv.lock` 和本地环境。

部署时，`minihost lock` 将宿主运行依赖和**启用插件**的依赖文件一起交给 `uv pip compile`，输出带哈希的部署锁文件。`uv pip` 是 uv 提供的命令接口，运行过程不调用 pip。各插件自己的锁文件用于独立开发；共享部署采用统一解析结果。

```powershell
uv run minihost --config config/local.toml lock
```

默认输出 `.runtime/requirements.lock`，根据执行机器的平台和当前 Python 版本解析，应在目标部署环境生成并保管。重新生成时保留 uv 能继续满足约束的已有锁定版本。禁用插件的依赖不参与解析。

在停止服务后同步到独立运行环境：

```powershell
uv venv .runtime/venv --python 3.12
uv pip sync --python .runtime/venv/Scripts/python.exe --require-hashes .runtime/requirements.lock
uv pip install --python .runtime/venv/Scripts/python.exe --no-deps --editable .
.runtime/venv/Scripts/python.exe -m minihost --config config/local.toml run
```

Linux 将上述 Python 路径换为 `.runtime/venv/bin/python`。宿主本地源码单独以 editable 方式安装，第三方运行依赖由部署锁文件管理。私有索引、Git 和本地路径依赖遵循 uv 自身的来源与哈希限制；使用本地路径时建议绝对路径，避免工作目录歧义。

运行环境与开发环境分开，避免开发时 `uv sync` 改变业务插件使用的依赖。宿主运行时不会自动安装任何包。更新业务代码后重启宿主；更新依赖或启用插件时先重新解析锁文件，再同步运行环境。

同进程中，每个第三方模块共享一套版本。兼容依赖可以复用；互相冲突的版本会使解析失败，需要调整约束或将该插件单独部署。不要使用强制覆盖绕过冲突。

## 定时任务与常驻脚本

工厂中的 `context` 提供：

| 属性或方法 | 用途 |
| --- | --- |
| `id` | 插件标识 |
| `settings` | 宿主配置中 `settings` 指向的 TOML 内容 |
| `data_dir` | `data/<插件标识>/`，已自动创建 |
| `logger` | 按插件命名的日志对象 |
| `stop_event` | 宿主关闭时设置的协作停止信号 |
| `add_job(id, function, trigger, **options)` | 使用共享 APScheduler 3.x 调度器 |

```python
def start(self):
    """将周期性工作交给共享调度器。"""
    self.context.add_job("check", self.check, seconds=30, immediate=True)
```

默认使用 `interval`，也支持 APScheduler 的 `cron`、`date`。任务 ID 自动增加插件前缀；默认禁止同任务重叠执行，并合并延迟执行。任务失败由调度器记录，不会停止其他任务。任务存储使用内存，启动时重新注册，不补跑宿主关闭期间的工作。

真正需要连续运行的线程参考 [`examples/worker/plugin.py`](examples/worker/plugin.py)：循环检查停止信号，`stop()` 等待线程结束。插件自行创建的线程需要自行记录异常和管理资源。

MySQL、SQLite 及事务由业务项目管理。请求线程和任务线程不要共用同一个数据库连接；后台使用 Flask 扩展时显式进入应用上下文。宿主不引入统一 ORM 或数据库连接池。

## 内网监控示例

[`examples/intranet_watch`](examples/intranet_watch) 支持 TCP、HTTP 状态及响应内容检查、连续失败阈值、断连和恢复邮件、JSON 接口及 HTML 页面。

1. 将 `config/watch.example.toml` 复制为 `config/local-watch.toml`，填写真实目标。
2. 在自己的宿主配置中启用该插件，设置域名与 `settings = "config/local-watch.toml"`。
3. 邮件使用 SSL 或 STARTTLS，密码放入 `password_env` 指定的环境变量。
4. 为监控域名配置 OpenResty 访问限制或认证，再对外开放。

接口为 `/api/status`，页面为 `/`。首次结果及过期结果显示 `unknown`；单条线路正常、另一条故障时整体为 `degraded`。邮件失败不会覆盖检测结果，后续检测会重试；同一次持续故障在发信成功后不重复通知。

当前状态及告警去重信息保存在内存，宿主重启后重新检测，持续故障可能重新通知。没有历史事件存储。网络调用配置 socket 超时，不提供强制终止 Python 函数的总时限；目标数量、响应耗时及 DNS 解析会影响整轮检测时间。应让检测周期和过期阈值匹配实际耗时。

监控所在机器断网、宿主停止或邮件服务不可用时，自身无法保证通知送达。

## 内置管理插件

`builtin_plugins/control` 提供密码登录、插件及任务状态、配置编辑、日志查看、静态文档上传和整体重启。插件代码随宿主安装，清单与其他插件使用同一套加载机制。

初始化私有凭据：

```powershell
uv run minihost admin-init --output .runtime/admin-credentials.json
```

命令只显示文件位置。文件包含固定账号 `admin`、随机初始密码、密码摘要和会话密钥，必须保持私有，不能提交 Git。Linux 部署时归运行用户所有、权限为 `600`。管理员自行在服务器读取其中的 `password` 字段；如需轮换凭据，停服后移走原文件，重新初始化并重启。已有会话随密钥轮换失效。

管理域名必须独占一个来源，且通过 HTTPS 访问。例如在自己的宿主配置中启用：

```toml
[[plugins]]
path = "builtin_plugins/control"
domains = ["admin.example.com"]
settings = "config/local-control.toml"
```

`config/local-control.toml` 内容：

```toml
credentials_file = ".runtime/admin-credentials.json"
```

反代必须保留 Host 并正确设置 `X-Forwarded-Proto`。管理页使用独立、仅 HTTPS、HttpOnly 的 `__Host-` 会话 Cookie，修改操作检查 CSRF 和来源；认证尝试限速。所有管理接口都需要登录。只允许编辑启动时登记的宿主及插件设置文件，不能指定任意文件路径；管理凭据不属于配置编辑列表。

管理页面采用 `Referrer-Policy: same-origin`，同源表单保留来源信息，跨来源请求隐藏页面地址。安全校验拒绝时提供中文提示，并在日志中记录原因类型。页面资源由宿主本地提供，支持桌面侧栏、移动布局、密码显隐和提交反馈。

编辑宿主配置时检查 TOML、域名绑定和插件清单，插件设置文件检查 TOML 语法。文件保存使用原子替换，保留上一版 `.bak`，并检查版本摘要以避免覆盖其他编辑。业务参数错误可能在重启时才被发现；保存后需要整体重启。

systemd 模板设置 `MINIHOST_MANAGED=1`，管理页重启请求会让宿主完成关闭并以状态码 `75` 退出，由 systemd 重新启动。普通本地启动不开放这个操作。单插件代码重载暂未实现。

启用管理插件时，普通业务插件启动失败会显示为 `failed`，管理页仍可访问；管理插件本身认证配置错误则拒绝启动。`running` 表示生命周期启动完成，独立业务线程的健康检查仍由插件负责。任务展示调度计划和最近结果。

## 静态文档发布

`builtin_plugins/static_files` 将文档发布到现有公开域名的 `/s/<名称>/` 路径。每次上传都无需新建站点或反代规则。管理域名与公开文件域名必须分开；不要将公共 HTML 发布到承载敏感认证接口的来源。

宿主配置片段：

```toml
[[plugins]]
path = "builtin_plugins/static_files"
domains = ["files.example.com"]
prefix = "/s"
settings = "config/local-files.toml"
```

`config/local-files.toml` 示例：

```toml
base_url = "https://files.example.com/s"
max_upload_mb = 20
max_expanded_mb = 50
max_total_mb = 256
max_files = 1000
max_shares = 200
```

同一域名可以同时绑定根路径应用和 `/s` 静态插件，域名加前缀的组合必须唯一。路径分发按最长前缀、完整路径段匹配，原有应用无需修改路由。`base_url` 必须与公开插件的域名和前缀匹配。

在管理页“静态发布”中上传单文件或 ZIP。支持 HTML、PDF、图片、文本等直接查看；其他类型作为附件下载。ZIP 需在根目录或单个顶层目录中包含 `index.html`，相对 CSS、图片和脚本路径可继续使用；写死 `/assets` 等根路径的站点需要自行设置资源前缀。ZIP 会限制文件数和解压大小，拒绝跨目录路径、隐藏文件、链接和特殊文件。

链接名称可自行填写或随机生成，默认有效期 7 天，可设为 1 至 365 天。阅读公开、上传及删除需要管理登录，不提供公开目录列表。到期时链接立即返回 404，后台每小时清理文件；上传前也会回收过期额度。删除后链接失效，但无法撤回访客已经下载或另存的副本。请仅上传可公开、有权分享的内容。

上传内容保存在 `data/static_files`，与代码、配置和凭据分开。一次上传完整校验通过后才公开目录，失败的上传不会占用正式名称。反代请求体上限应至少为 32 MiB，以容纳默认 20 MiB 上传及表单开销。

## 部署与退出

[`deploy/minihost.service`](deploy/minihost.service) 提供 Linux systemd 模板，默认目录为 `/opt/services/minihost`。需要先创建低权限运行用户、安装运行环境，并调整路径和环境变量。运行用户需要写入 `config/`、`data/`、`logs/`，代码与 Python 环境由部署用户维护。

运行日志同时写入标准输出和 `logs/host.log`。文件达到 5 MiB 后轮转，保留 3 个历史文件。日志包括加载、关闭、调度、管理操作与 HTTP 状态；HTTP 日志不记录查询串、请求体或认证字段。业务插件自行输出的日志仍应注意保护凭据。管理页最多读取当前文件尾部 256 KiB，也可按插件筛选。

只启动一个宿主实例，不使用多 worker 启动器或 Flask 调试重载承载后台任务。不要同时运行多个配置指向同一组业务任务的宿主。

未启用管理插件时，插件初始化失败会终止启动并清理已初始化插件。关闭时停止接收 HTTP 请求、等待正在处理的请求及响应写入，再设置插件停止信号、等待调度任务结束，最后逆序调用插件 `stop()`。插件必须给外部 I/O 设置超时并配合停止信号；同进程无法强制终止卡死线程。systemd 模板在退出超过 60 秒后终止进程。

`server.listen` 和 `trusted_proxy` 使用明确的 IP 地址。默认只监听本机，未知域名返回 404。公网接口沿用各业务应用自己的认证；监控页面需要在 OpenResty 额外限制访问。

各插件共享进程、权限、依赖、HTTP 线程池和任务线程池，仅加载可信代码。目录和模块命名空间独立不构成安全隔离；内存耗尽、CPU 密集任务、底层库崩溃仍可能影响全部服务。HTTP 请求体默认限制为 32 MiB，可通过 `server.max_request_body_mb` 设置。采用整体重启更新代码。

遇到宿主返回 `Not Found` 时，核对请求 Host 是否登记在服务器私有配置中；只配置反向代理站点不会自动登记域名。宿主的未匹配域名日志可用于区分路由错误与业务应用 404。

## 验证

```powershell
uv run pytest -q
uv run ruff check .
uv pip check
```

测试覆盖域名路由、请求参数及请求体、重定向、同名模块隔离、生命周期、调度默认值、监控状态转换、邮件重试，以及真实本机 HTTP 服务的启动和退出。测试不向外部服务器发起探测或邮件。

### 本地内存抽样

在 Windows、CPython 3.12.10 下，使用 0.1.0 原型的独立运行环境加载三个相同的轻量 Flask 应用，各完成一次真实 HTTP 请求后，通过 `GetProcessMemoryInfo` 的 `PrivateUsage` 读取进程私有提交内存：

| 运行方式 | 私有提交内存 |
| --- | ---: |
| 三个独立 Flask + Waitress 进程，每进程 4 个 HTTP 线程 | 合计 79.80 MiB |
| 一个宿主加载三个应用，共享 4 个 HTTP 线程和调度器 | 30.46 MiB |

这是简单示例的单次本地抽样，未包含 MySQL 驱动、连接池或实际业务数据。它展示共享进程的基础开销差异；Linux 服务器上的常驻内存与实际业务项目仍需另外测量。
