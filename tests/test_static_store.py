import io
import json
import stat
import time
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

import pytest

from minihost.builtins.files import FileStore, safe_relative


@pytest.mark.parametrize("path", [
    "../secret", "/etc/passwd", "a/../secret", "a\\secret", "a:stream", ".env", "a/.git/config",
    "CON.txt", "dir/NUL", "a//b", "a/./b", "name.", "name ",
])
def test_unsafe_paths(path):
    with pytest.raises(ValueError):
        safe_relative(path)


def zip_data(items):
    """构造独立 ZIP 测试数据。"""
    buffer = io.BytesIO()
    with ZipFile(buffer, "w", compression=ZIP_DEFLATED) as archive:
        for path, content in items:
            archive.writestr(path, content)
    buffer.seek(0)
    return buffer


def test_zip_traversal_and_symlink_rejected(tmp_path):
    store = FileStore(tmp_path, {})
    with pytest.raises(ValueError):
        store.publish(zip_data([("../secret", "value")]), "docs.zip", "bad")
    link = ZipInfo("index.html")
    link.create_system = 3
    link.external_attr = (stat.S_IFLNK | 0o777) << 16
    with pytest.raises(ValueError, match="链接"):
        store.publish(zip_data([(link, "/etc/passwd")]), "docs.zip", "bad")
    assert store.list() == []
    assert list(tmp_path.iterdir()) == []


def test_limits_and_atomic_publication(tmp_path):
    store = FileStore(tmp_path, {"max_expanded_mb": 1, "max_files": 2})
    with pytest.raises(ValueError, match="解压"):
        store.publish(zip_data([("index.html", "x" * (2 * 1024 * 1024))]), "docs.zip", "large")
    with pytest.raises(ValueError, match="数量"):
        store.publish(zip_data([(str(index), "") for index in range(3)]), "docs.zip", "many")
    assert store.list() == []
    assert list(tmp_path.iterdir()) == []


def test_duplicate_and_expiry(tmp_path):
    store = FileStore(tmp_path, {})
    store.publish(io.BytesIO(b"hello"), "notes.txt", "notes")
    with pytest.raises(FileExistsError):
        store.publish(io.BytesIO(b"new"), "notes.txt", "notes")
    path = tmp_path / "notes/meta.json"
    meta = json.loads(path.read_text())
    meta["expires_at"] = time.time() - 1
    path.write_text(json.dumps(meta))
    with pytest.raises(FileNotFoundError):
        store.get("notes")
    store.purge_expired()
    assert store.list() == []


def test_publication_quota(tmp_path):
    store = FileStore(tmp_path, {"max_shares": 1})
    store.publish(io.BytesIO(b"hello"), "notes.txt", "one")
    with pytest.raises(ValueError, match="数量"):
        store.publish(io.BytesIO(b"hello"), "notes.txt", "two")


def test_missing_index_rejected(tmp_path):
    store = FileStore(tmp_path, {})
    with pytest.raises(ValueError, match="index.html"):
        store.publish(zip_data([("notes.txt", "text")]), "docs.zip", "docs")
    assert store.list() == []
