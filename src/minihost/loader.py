"""以独立命名空间导入本地插件，或引用已安装项目的公开入口。"""

import importlib
import re
import sys
from importlib.machinery import ModuleSpec
from types import ModuleType


def create_namespace(name: str, root=None) -> None:
    """创建包命名空间，使插件能够使用相对导入而无需修改 sys.path。"""
    module = ModuleType(name)
    module.__path__ = [] if root is None else [str(root)]
    module.__package__ = name
    module.__spec__ = ModuleSpec(name, loader=None, is_package=True)
    module.__spec__.submodule_search_locations = module.__path__
    sys.modules[name] = module


def load_entry(namespace: str, entry: str):
    """解析 module:attribute；installed: 前缀用于已经安装的独立项目。"""
    installed = entry.startswith("installed:")
    if installed:
        entry = entry.removeprefix("installed:")
    module_name, separator, attribute = entry.partition(":")
    identifier = r"[A-Za-z_]\w*"
    if not separator or not re.fullmatch(f"{identifier}(?:\\.{identifier})*", module_name):
        raise ValueError(f"入口格式无效：{entry}")
    if not re.fullmatch(identifier, attribute):
        raise ValueError(f"入口属性无效：{entry}")
    module = importlib.import_module(module_name if installed else f"{namespace}.{module_name}")
    return getattr(module, attribute)


def unload_namespace(namespace: str) -> None:
    """宿主退出后移除其拥有的模块缓存，不触碰共享依赖。"""
    for name in list(sys.modules):
        if name == namespace or name.startswith(namespace + "."):
            del sys.modules[name]
