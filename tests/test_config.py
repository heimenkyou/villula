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
