"""Windows project boundaries, filesystem manifests and ten-snapshot retention."""
import os
from pathlib import Path
import re
import subprocess
import threading
from types import SimpleNamespace

import pytest

from diff.fs_diff import MAX_DIFF, MAX_TEXT, capture, changes, safe_path, tree_summary, unified, validate_root
from snapshots.manager import SnapshotManager, clean_title


def write(path: Path, text):
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(text, encoding='utf-8', errors='replace')


@pytest.fixture
def project(tmp_path):
    path = tmp_path / '项目'
    path.mkdir()
    return path


@pytest.mark.parametrize('outside', [
    '../other', r'foo\..\..\sibling', 'C:relative', r'c:\outside', '//server/share/file',
    r'\\?\C:\host', 'host:stream', 'CON.txt', 'Nul', 'AUX ', 'x/.GiT/config', 'name.', '',
])
def test_escape(project, outside):
    with pytest.raises(ValueError):
        safe_path(project, outside)


def test_boundaries(project, tmp_path, monkeypatch):
    assert safe_path(project, 'dir/汉字.txt') == project / 'dir/汉字.txt'
    with pytest.raises(ValueError):
        validate_root(Path(project.anchor))
    with pytest.raises(ValueError):
        validate_root(project, tmp_path)
    with pytest.raises(ValueError):
        validate_root(tmp_path, project)
    assert validate_root(project, tmp_path / '项目_2') == project
    if os.name == 'nt':
        alternate_case = str(project.drive.swapcase()) + str(project)[2:]
        assert safe_path(alternate_case, 'a') == project / 'a'
    outside = tmp_path / 'secret'
    write(outside, 'do not touch')
    alias = project / 'alias'
    try:
        os.link(outside, alias)
    except PermissionError:
        # Restricted Windows sandboxes may not permit creating hard links.
        write(alias, 'simulated link')
        original_lstat = Path.lstat

        def linked(path):
            info = original_lstat(path)
            if path == alias:
                return SimpleNamespace(st_mode=info.st_mode, st_nlink=2)
            return info

        monkeypatch.setattr(Path, 'lstat', linked)
    with pytest.raises(ValueError):
        safe_path(project, 'alias')
    with pytest.raises(ValueError):
        capture(project, tmp_path / 'manifest', [])
    assert outside.read_bytes() == b'do not touch'


def test_no_process_diff_with_same_size_mtime(project, tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail('纯文件系统操作不应调用外部命令')

    monkeypatch.setattr(subprocess, 'Popen', forbidden)
    monkeypatch.setattr(os, 'system', forbidden)
    before, after = tmp_path / 'before', tmp_path / 'after'
    text = project / '子目录' / 'notes.md'
    write(text, '保留\n旧值\n')
    info = text.stat()
    write(project / 'removed', 'del')
    write(project / 'same', '1')
    capture(project, before, [])
    write(text, '保留\n新值\n')
    os.utime(text, ns=(info.st_atime_ns, info.st_mtime_ns))
    (project / 'removed').unlink()
    write(project / 'NODE_MODULES' / 'ignored', 'ignored')
    write(project / 'added', 'add')
    capture(project, after, ['node_modules'])
    assert {row['path']: row['status'] for row in changes(before, after)} == {
        'removed': 'deleted', '子目录/notes.md': 'modified', 'added': 'added'}
    assert '-旧值' in unified(before, after, '子目录/notes.md')
    assert '+新值' in unified(before, after, r'子目录\notes.md')
    assert '+add' in unified(before, after, 'added')
    assert '-del' in unified(before, after, 'removed')
    assert unified(before, after, 'same') == ''
    assert 'ignored' not in tree_summary(project, ['node_modules'])
    with pytest.raises(ValueError):
        unified(before, after, '../notes.md')


def test_bounded_diff(project, tmp_path):
    before, after = tmp_path / 'before', tmp_path / 'after'
    capture(project, before, [])
    write(project / 'long', 'a' * MAX_TEXT)
    write(project / 'too_big', 'b' * (MAX_TEXT + 1))
    (project / 'binary').write_bytes(b'raw\x00\x88')
    capture(project, after, [])
    assert len(changes(before, after)) == 3
    assert '二进制' in unified(before, after, 'binary')
    assert '大文件' in unified(before, after, 'too_big')
    diff = unified(before, after, 'long')
    assert '截断' in diff and len(diff) < MAX_DIFF + 100


def test_snapshot_naming_history_and_metadata(project, tmp_path):
    assert clean_title('CON') == '_CON'
    assert clean_title('PrN.txt. ') == '_PrN.txt'
    assert clean_title('NUL... ') == '_NUL'
    assert not re.search(r'[<>:"/\\|?*]', clean_title('修复<>:"/\\|?*超时. '))
    history = tmp_path / 'history'
    manager = SnapshotManager(history)
    write(history / '20260101_私人文件' / 'keep', 'personal')
    write(project / 'notes', 'abc')
    write(project / 'snapshot_meta.json', '{}')
    write(project / 'dist' / 'skip', 'ignore')
    meta = dict(prompt='修复登录超时', task_id='task', rounds=2, reviews=[{'verdict': 'APPROVED'}])
    names = [manager.save(project, dict(meta, task_id=i), ['dist']) for i in range(13)]
    assert re.fullmatch(r'\d{8}_修复登录超时', names[0])
    assert names[1] == names[0] + '_02'
    assert names[-1] == names[0] + '_13'
    assert [row['task_id'] for row in manager.list()] == list(range(12, 2, -1))
    assert not (history / names[0]).exists()
    assert (history / '20260101_私人文件' / 'keep').is_file()
    assert manager.metadata(names[-1])['reviews'] == meta['reviews']
    assert (history / names[-1] / 'project' / 'snapshot_meta.json').read_bytes() == b'{}'
    assert not (history / names[-1] / 'project' / 'dist').exists()
    with pytest.raises(ValueError):
        manager.metadata('../other')


def test_checked_mirror(project, tmp_path):
    manager = SnapshotManager(tmp_path / 'history')
    write(project / 'file', 'original')
    write(project / 'folder' / 'code', 'v1')
    write(project / 'kept', 'v1')
    (project / 'empty').mkdir()
    name = manager.save(project, {'prompt': '初版'}, ['ignored'])
    (project / 'folder' / 'code').unlink()
    (project / 'folder').rmdir()
    (project / 'empty').rmdir()
    (project / 'file').unlink()
    write(project / 'folder', 'v2')
    write(project / 'file' / 'removed', 'extra')
    write(project / 'kept', 'v2')
    write(project / 'temp' / 'ignored' / 'skip', 'v2')
    with pytest.raises(ValueError):
        manager.restore(name, tmp_path, [])
    other = tmp_path / 'other'
    other.mkdir()
    with pytest.raises(ValueError):
        manager.restore(name, other, [])
    manager.restore(name, project, ['kept'])
    assert (project / 'file').read_bytes() == b'original'
    assert (project / 'folder' / 'code').read_bytes() == b'v1'
    assert (project / 'empty').is_dir()
    assert (project / 'kept').read_bytes() == b'v2'
    assert (project / 'temp' / 'ignored' / 'skip').read_bytes() == b'v2'
    write(project / 'file', 'current')
    write(manager.history / name / 'project' / 'file', 'tampered')
    with pytest.raises(ValueError):
        manager.restore(name, project, [])
    assert (project / 'file').read_bytes() == b'current'
    assert not list(project.glob('.ca-restore-*'))


def test_restore_rollback(project, tmp_path, monkeypatch):
    manager = SnapshotManager(tmp_path / 'history')
    write(project / 'a', 'old')
    write(project / 'z', 'old')
    name = manager.save(project, {}, [])
    write(project / 'a', 'current')
    write(project / 'z', 'current')
    replace = os.replace

    def interrupted(source, target):
        if Path(source).parent.name == 'new' and Path(target).name == 'z':
            raise OSError('simulated sharing violation')
        return replace(source, target)

    monkeypatch.setattr(os, 'replace', interrupted)
    with pytest.raises(OSError):
        manager.restore(name, project, [])
    assert (project / 'a').read_bytes() == b'current'
    assert (project / 'z').read_bytes() == b'current'
    assert not list(project.glob('.ca-restore-*'))


def test_cancellation(project, tmp_path):
    stop = threading.Event()
    stop.set()
    manager = SnapshotManager(tmp_path / 'history')
    with pytest.raises(InterruptedError):
        manager.save(project, {}, [], stop)
    assert not manager.list()
    with pytest.raises(InterruptedError):
        capture(project, tmp_path / 'cancelled', [], stop)
    assert not (tmp_path / 'cancelled' / 'manifest.sqlite').exists()
