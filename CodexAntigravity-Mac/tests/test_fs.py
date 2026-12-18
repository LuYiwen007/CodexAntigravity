import hashlib
import os
import subprocess
from contextlib import closing
from datetime import datetime
from pathlib import Path

import pytest

from diff import fs_diff as fs
from snapshots import manager as snapshots


@pytest.fixture
def folders(tmp_path):
    root, data = tmp_path / "project", tmp_path / "data"
    root.mkdir()
    data.mkdir()
    return root.resolve(), data.resolve()


def test_changes_without_processes(folders, monkeypatch):
    root, data = folders
    before, after = data / "prev", data / "curr"

    def forbidden(*args, **kwargs):
        pytest.fail("filesystem code must not start any external commands")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(os, "system", forbidden)
    (root / "项目").mkdir()
    source = root / "项目/a.txt"
    source.write_bytes(b"abc\n")
    st = source.stat()
    (root / "deleted.txt").write_text("x")
    (root / "empty.txt").touch()
    (root / "same.txt").write_text("same")
    fs.capture(root, before, [])
    source.write_bytes(b"xyz\n")
    os.utime(source, ns=(st.st_atime_ns, st.st_mtime_ns))
    (root / "deleted.txt").unlink()
    (root / "add.txt").write_text("hello")
    (root / "image.bin").write_bytes(b"x\x00y")
    (root / "large").write_bytes(b"x" * (fs.TEXT_LIMIT + 1))
    (root / "oversized-lines").write_text("x\n" * 10000)
    fs.capture(root, after, [])
    with closing(fs.manifest(before)) as db:
        row = db.execute("SELECT * FROM files WHERE path='项目/a.txt'").fetchone()
        assert row["sha256"] == hashlib.sha256(b"abc\n").hexdigest()
        assert row["size"] == 4 and row["mtime_ns"] == st.st_mtime_ns
    result = fs.changes(before, after)
    assert {r["path"]: r["status"] for r in result} == {
        "项目/a.txt": "M",
        "deleted.txt": "D",
        "add.txt": "A",
        "image.bin": "A",
        "large": "A",
        "oversized-lines": "A",
    }
    source.unlink()
    assert "-abc\n+xyz" in fs.unified(before, after, "项目/a.txt")
    assert "+hello" in fs.unified(before, after, "add.txt")
    assert "-x" in fs.unified(before, after, "deleted.txt")
    for skipped in ("image.bin", "large", "oversized-lines"):
        assert "跳过" in fs.unified(before, after, skipped)
    with pytest.raises(ValueError):
        fs.unified(before, after, "../escape")


def test_boundaries_and_ignores(folders):
    root, data = folders
    outside = data / "secret"
    outside.write_text("not a project file")
    (root / "link").symlink_to(outside)
    (root / "loop").symlink_to(root)
    (root / "out").symlink_to(data)
    for rel in ("", ".", "../sibling", str(outside), ".git/index", "link", "loop", "out/item"):
        with pytest.raises(ValueError):
            fs.safe(root, rel)
    assert fs.safe(root, "src/ok") == root / "src/ok"
    for bad in ("/", Path.home(), root.parent, data, data / "nested", root / "out"):
        with pytest.raises((ValueError, OSError)):
            fs.validate_root(bad, data)
    assert fs.validate_root(root, data) == root

    for d in ("build", "Dist", "node_modules", ".venv", "__pycache__", "ignored/scratch"):
        p = root / d
        p.mkdir(parents=True)
        (p / "secret").write_text("x")
    (root / "actual").write_text("a")
    args = [".git/", "ignored/scratch/"]
    outline = fs.summary(root, args)
    assert "actual" in outline
    assert all(name not in outline for name in ("secret", "out", "link", "loop"))
    fs.capture(root, data / "capture", args)
    with closing(fs.manifest(data / "capture")) as db:
        assert [row["path"] for row in db.execute("SELECT path FROM files")] == ["actual"]
    with pytest.raises(ValueError):
        fs.capture(root, root / "nested", [])


def test_snapshot_retention_global_and_metadata(folders):
    root, data = folders
    m = snapshots.Manager(data)
    other = root.parent / "other"
    other.mkdir()
    date = datetime.now().strftime("%Y%m%d")
    payload = {"task_id": "1", "prompt": "修复登录", "reviews": [{"summary": "ok"}]}
    retired = []
    names = []
    for i in range(12):
        names.append(
            m.save(
                root if i % 2 else other,
                "修复:/登录?*超时",
                {**payload, "task_id": str(i)},
                [".git"],
                on_delete=retired.append,
            )
        )
        assert len(m.list()) == min(i + 1, 10)
    assert names[:3] == [date + "_修复登录超时" + suffix for suffix in ("", "_02", "_03")]
    assert names[-1] == date + "_修复登录超时_12"
    assert len(m.list(root)) == 5 and len(m.list(other)) == 5
    assert [row["task_id"] for row in m.list()] == [str(i) for i in range(11, 1, -1)]
    assert [row["task_id"] for row in retired] == ["0", "1"]
    assert len(list(m.history.iterdir())) == 10
    assert m.meta(names[-1])["reviews"] == payload["reviews"]
    assert m.meta(names[-1])["prompt"] == payload["prompt"]
    with pytest.raises(ValueError):
        m.restore(other, names[-1], [])


def test_exact_restore_protected_content_and_mode(folders):
    root, data = folders
    m = snapshots.Manager(data)
    program = root / "code"
    program.write_bytes(b"\x00\xff")
    program.chmod(0o751)
    (root / "dir").mkdir()
    (root / "dir/file").write_text("saved")
    (root / "empty").mkdir()
    (root / "a").write_text("old")
    (root / "keep").write_text("before")
    (root / "build").mkdir()
    (root / "build/private").write_text("cached")
    name = m.save(root, "", {"task_id": "x"}, ["keep"])
    assert "手动快照" in name
    assert not (m.history / name / "project/build").exists()
    program.unlink()
    program.mkdir()
    (program / "subfile").touch()
    (root / "dir/file").unlink()
    (root / "dir").rmdir()
    (root / "dir").touch()
    (root / "empty").rmdir()
    (root / "a").write_text("different")
    (root / "keep").write_text("protected")
    (root / "new").touch()
    (root / "sub").mkdir()
    (root / "sub/out").symlink_to(data)
    (root / "sub/ignored").touch()
    m.restore(root, name, ["ignored"])
    assert program.read_bytes() == b"\x00\xff" and program.stat().st_mode & 0o777 == 0o751
    assert (root / "dir/file").read_text() == "saved"
    assert (root / "empty").is_dir()
    assert (root / "a").read_text() == "old"
    assert (root / "keep").read_text() == "protected"
    assert (root / "sub/out").is_symlink() and (root / "sub/ignored").is_file()
    assert not (root / "new").exists()
    assert (root / "build/private").read_text() == "cached"
    assert not list(data.glob("recovery-*"))


def test_tampered_snapshot_and_symlink_are_refused(folders):
    root, data = folders
    m = snapshots.Manager(data)
    (root / "code").write_text("trusted")
    name = m.save(root, "测试", {}, [])
    (root / "new").write_text("leave unchanged")
    (root / "code").unlink()
    (data / "outside").write_text("unchanged")
    (root / "code").symlink_to(data / "outside")
    with pytest.raises(ValueError):
        m.restore(root, name, [])
    assert (data / "outside").read_text() == "unchanged"
    assert (root / "new").read_text() == "leave unchanged"
    (root / "code").unlink()
    (m.history / name / "project/code").write_text("tampered")
    with pytest.raises(ValueError):
        m.restore(root, name, [])
    assert not (root / "code").exists()
    assert (root / "new").read_text() == "leave unchanged"
    with pytest.raises(ValueError):
        m.meta("../outside")


def test_cancel_does_not_publish(folders):
    root, data = folders
    m = snapshots.Manager(data)
    (root / "x").touch()
    with pytest.raises(InterruptedError):
        m.save(root, "测试", {}, [], cancel=lambda: True)
    assert not list(m.history.iterdir())
    with pytest.raises(InterruptedError):
        fs.capture(root, data / "capture", [], cancel=lambda: True)
    assert not list((data / "capture").iterdir())


def test_damaged_manifest_does_not_remove_project_files(folders):
    root, data = folders
    m = snapshots.Manager(data)
    name = m.save(root, "空项目", {}, [])
    (root / "work").write_bytes(b"important")
    (m.history / name / fs.MANIFEST).write_bytes(b"invalid database")
    with pytest.raises(ValueError, match="清单损坏"):
        m.restore(root, name, [])
    assert (root / "work").read_bytes() == b"important"
