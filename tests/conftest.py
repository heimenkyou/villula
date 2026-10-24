from pathlib import Path

import pytest

from minihost.config import load_config


@pytest.fixture
def project(tmp_path):
    """创建独立部署目录，避免测试写入实际插件和数据目录。"""
    def create(plugins, *, extra=""):
        config = ['root = "."', '[server]', 'port = 8000', extra]
        for index, plugin in enumerate(plugins):
            root = tmp_path / f"plugin{index}"
            root.mkdir(exist_ok=True)
            (root / "plugin.toml").write_text(plugin["manifest"], encoding="utf-8")
            for name, content in plugin.get("files", {}).items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf-8")
            config += [
                '[[plugins]]', f'path = "plugin{index}"',
                'domains = [' + ','.join(f'"{x}"' for x in plugin.get("domains", [])) + ']',
            ]
        config_path = tmp_path / "host.toml"
        config_path.write_text("\n".join(config), encoding="utf-8")
        return load_config(config_path)
    return create


@pytest.fixture
def repository():
    """定位被测试的示例项目。"""
    return Path(__file__).resolve().parents[1]
