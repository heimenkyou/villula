import pytest

from minihost.config import load_config, normalize_domain


@pytest.mark.parametrize("value", ["https://a.test", "a.test:80", "-a.test", "a..test", "*"])
def test_invalid_domains(value):
    with pytest.raises(ValueError):
        normalize_domain(value)


def test_normalize_domain():
    assert normalize_domain("HELLO.Localhost.") == "hello.localhost"


def test_duplicate_domains(project):
    with pytest.raises(ValueError, match="域名重复"):
        project([
            {"manifest": 'id="one"\napp="app:app"', "domains": ["A.test"]},
            {"manifest": 'id="two"\napp="app:app"', "domains": ["a.test"]},
        ])


def test_duplicate_id(project):
    with pytest.raises(ValueError, match="标识"):
        project([{"manifest": 'id="one"\napp="app:app"'}] * 2)


def test_disabled_plugin_does_not_need_directory(tmp_path):
    path = tmp_path / "host.toml"
    path.write_text('[[plugins]]\npath="missing"\nenabled=false', encoding="utf-8")
    assert load_config(path).plugins == ()


def test_missing_requirements(project):
    with pytest.raises(ValueError, match="依赖文件"):
        project([{"manifest": 'id="one"\napp="app:app"\nrequirements="missing.txt"'}])


def test_invalid_thread_count(project):
    with pytest.raises(ValueError, match="线程"):
        project([], extra="job_threads = 0")


def write_config(tmp_path, plugins):
    """构造带 prefix 的配置，project fixture 暂不支持该字段。"""
    lines = ['root = "."', "[server]", "port = 8000"]
    for index, plugin in enumerate(plugins):
        root = tmp_path / f"plugin{index}"
        root.mkdir()
        (root / "plugin.toml").write_text(plugin["manifest"], encoding="utf-8")
        lines += ["[[plugins]]", f'path = "plugin{index}"']
        if plugin.get("domains"):
            lines.append('domains = [' + ",".join(f'"{d}"' for d in plugin["domains"]) + "]")
        if plugin.get("prefix"):
            lines.append(f'prefix = "{plugin["prefix"]}"')
    path = tmp_path / "host.toml"
    path.write_text("\n".join(lines), encoding="utf-8")
    return load_config(path)


CONTROL = (
    'id="control"\napp="app:app"\n'
    "exclusive_domain=true\ncritical=true"
)
APP = 'id="gym"\napp="app:app"'


def test_plugin_can_share_control_domain_with_prefix(tmp_path):
    config = write_config(
        tmp_path,
        [
            {"manifest": CONTROL, "domains": ["admin.test"]},
            {"manifest": APP, "domains": ["admin.test"], "prefix": "/gym"},
        ],
    )
    assert [(spec.id, spec.prefix) for spec in config.plugins] == [
        ("control", ""),
        ("gym", "/gym"),
    ]


def test_plugin_sharing_control_domain_needs_prefix(tmp_path):
    with pytest.raises(ValueError, match="必须设置 prefix"):
        write_config(
            tmp_path,
            [
                {"manifest": CONTROL, "domains": ["admin.test"]},
                {"manifest": APP, "domains": ["admin.test"]},
            ],
        )


def test_exclusive_plugin_must_use_root_path(tmp_path):
    with pytest.raises(ValueError, match="声明独占域名时必须使用根路径"):
        write_config(
            tmp_path,
            [{"manifest": CONTROL, "domains": ["admin.test"], "prefix": "/admin"}],
        )
