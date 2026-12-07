"""管理页的配置编辑边界与原子保存。"""

import hashlib
import os
import tomllib
from pathlib import Path
from threading import Lock
from uuid import uuid4

from .config import load_config


class ConfigEditor:
    """仅编辑宿主及已声明的 TOML 设置文件，不提供任意文件操作。"""

    def __init__(self, config):
        self.config = config
        self.lock = Lock()
        self.paths = {}
        if config.source_path:
            self.paths["host"] = config.source_path
        for index, item in enumerate(config.declarations):
            if "settings" in item:
                path = (config.root / item["settings"]).resolve()
                if path.is_file():
                    self.paths[f"settings-{index}"] = path

    def read(self, key: str) -> tuple[str, str]:
        """返回文件内容和版本摘要，防止并发编辑相互覆盖。"""
        content = self.paths[key].read_text(encoding="utf-8")
        return content, hashlib.sha256(content.encode()).hexdigest()

    def save(self, key: str, content: str, revision: str) -> None:
        """先验证内容，再保留上一版并原子替换；新设置在重启后生效。"""
        if len(content.encode("utf-8")) > 64 * 1024:
            raise ValueError("配置文件不能超过 64 KiB")
        path = self.paths[key]
        with self.lock:
            old, current = self.read(key)
            if current != revision:
                raise FileExistsError("配置已被其他操作修改，请重新加载页面")
            if key == "host":
                load_config(path, content=content)
            else:
                tomllib.loads(content)
            self._write(path.with_name(path.name + ".bak"), old)
            self._write(path, content)

    def _write(self, path: Path, content: str):
        temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
        try:
            with temporary.open("x", encoding="utf-8", newline="\n") as stream:
                os.chmod(temporary, 0o600)
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
