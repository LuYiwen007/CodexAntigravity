"""Atomic snapshot publication, bounded local history and checked restoration."""
from __future__ import annotations

from datetime import datetime
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import threading
import time

from diff.fs_diff import (check_cancel, entries, exclusions, ignored, reserved, matches_manifest,
                          safe_path, stream_file, validate_root)

LIMIT = 10
_BAD = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_FOLDER = re.compile(r'^\d{8}_.+$')
_FORMAT = 'codex-antigravity/1'


def clean_title(text):
    text = _BAD.sub('_', str(text)).strip(' ._')
    text = ' '.join(text.split())[:32].rstrip(' .') or '手动快照'
    return '_' + text if reserved(text) else text


def _write(path, obj):
    data = json.dumps(obj, ensure_ascii=False, indent=2).encode('utf-8', errors='replace')
    with path.open('xb') as out:
        out.write(data)
    return hashlib.sha256(data).hexdigest()


def _copy(source, path, dest, cancel=None):
    dest.parent.mkdir(parents=True, exist_ok=True)
    with dest.open('xb') as stream:
        info, digest, _ = stream_file(source, path, cancel, sink=stream)
    os.utime(dest, ns=(info.st_atime_ns, info.st_mtime_ns))
    return digest


def _retire(history, name):
    # Only recognized, managed snapshot directories are eligible for pruning.
    victim = safe_path(history, name)
    if set(os.listdir(victim)) != {'project', 'snapshot_meta.json', 'files.jsonl', 'index.json'}:
        raise ValueError(f'快照目录有额外内容或不完整，已停止清理：{name}')
    for _, path, directory in entries(victim, []):
        if directory and any(item.casefold() == '.git' for item in os.listdir(path)):
            raise ValueError(f'历史目录被外部程序修改，无法安全清理：{name}')
    shutil.rmtree(victim)


class StaleReview(RuntimeError):
    pass


class SnapshotManager:
    def __init__(self, history):
        history = Path(history)
        history.mkdir(parents=True, exist_ok=True)
        self.history = validate_root(history)
        self.lock = threading.RLock()

    def _index(self, name):
        if not isinstance(name, str) or not _FOLDER.fullmatch(name) or '/' in name or '\\' in name:
            raise ValueError('快照名称无效')
        folder = safe_path(self.history, name)
        with safe_path(folder, 'index.json').open('r', encoding='utf-8', errors='replace') as f:
            index = json.loads(f.read(8192))
        if (index.get('format') != _FORMAT or index.get('name') != name
                or type(index.get('order')) is not int):
            raise ValueError('快照索引无效')
        return index

    def list(self):
        with self.lock:
            result = []
            for name in os.listdir(validate_root(self.history)):
                if _FOLDER.fullmatch(name):
                    try:
                        result.append(self._index(name))
                    except (OSError, ValueError, AttributeError):
                        continue
            return sorted(result, key=lambda row: row['order'], reverse=True)

    def metadata(self, name):
        with self.lock:
            index = self._index(name)
            data = safe_path(self.history, name + '/snapshot_meta.json').read_bytes()
            if hashlib.sha256(data).hexdigest() != index.get('metadata_sha256'):
                raise ValueError('快照信息已损坏')
            return json.loads(data.decode('utf-8', errors='replace'))

    def _unique(self, base):
        taken = {name.casefold() for name in os.listdir(self.history)}
        pattern = re.compile(re.escape(base.casefold()) + r'_(\d{2,6})$')
        highest = max([1 if base.casefold() in taken else 0]
                      + [int(m[1]) for n in taken if (m := pattern.fullmatch(n))])
        return f'{base}_{highest+1:02d}' if highest else base

    def save(self, root, meta, excludes, cancel=None, reviewed=None):
        with self.lock:
            check_cancel(cancel)
            root = validate_root(root, self.history)
            previous = self.list()
            now = datetime.now().astimezone()
            prompt = str(meta.get('prompt') or '')
            title = clean_title(meta.get('title') or prompt.partition('\n')[0])
            name = self._unique(now.strftime('%Y%m%d_') + title)
            order = max(time.time_ns(), previous[0]['order'] + 1 if previous else 0)
            temp = Path(tempfile.mkdtemp(prefix='.saving-', dir=self.history))
            try:
                backup = temp / 'project'
                backup.mkdir()
                digest = hashlib.sha256()
                with (temp / 'files.jsonl').open('xb') as manifest:
                    for rel, path, directory in entries(root, excludes, cancel):
                        dest = backup / rel
                        if directory:
                            dest.mkdir()
                            sha = None
                        else:
                            sha = _copy(root, path, dest, cancel)
                        line = (json.dumps([rel, sha], ensure_ascii=False) + '\n').encode(
                            'utf-8', errors='replace')
                        digest.update(line)
                        manifest.write(line)
                if reviewed:
                    with (temp / 'files.jsonl').open('r', encoding='utf-8', errors='replace') as stream:
                        if not matches_manifest(reviewed, map(json.loads, stream)):
                            raise StaleReview('审查后检测到其他文件变动，已取消自动保存。请继续以重新审查。')
                summary = dict(name=name, time=now.isoformat(timespec='seconds'), root=str(root),
                               task_id=meta.get('task_id'), title=title)
                details = dict(meta, **summary, prompt=prompt,
                               excludes=sorted(exclusions(excludes)), files_sha256=digest.hexdigest())
                sha = _write(temp / 'snapshot_meta.json', details)
                _write(temp / 'index.json', dict(summary, order=order, format=_FORMAT,
                                                 metadata_sha256=sha, prompt=prompt[:240]))
                check_cancel(cancel)
                temp.rename(safe_path(self.history, name))
            finally:
                if temp.exists():
                    shutil.rmtree(temp)
            for old in reversed(previous[LIMIT-1:]):
                _retire(self.history, old['name'])
            return name

    def _manifest(self, name, meta):
        digest = hashlib.sha256()
        result = {}
        with safe_path(self.history, name + '/files.jsonl').open('rb') as stream:
            for line in stream:
                digest.update(line)
                rel, sha = json.loads(line.decode('utf-8', errors='replace'))
                result[rel] = sha
        if digest.hexdigest() != meta['files_sha256']:
            raise ValueError('快照清单已损坏')
        return result

    def restore(self, name, root, excludes):
        """Mirror the managed subset. Keep newly and historically excluded paths."""
        with self.lock:
            root = validate_root(root, self.history)
            meta = self.metadata(name)
            if root != Path(meta['root']):
                raise ValueError('该快照属于其他项目，请先选择原项目目录')
            expected = self._manifest(name, meta)
            source = safe_path(self.history, name + '/project')
            omitted = exclusions(excludes) | exclusions(meta['excludes'])
            target_dirs, target_files = set(), set()
            for rel, _, directory in entries(root, omitted):
                (target_dirs if directory else target_files).add(rel)

            # Staging and rollback live on the target volume for atomic file renames.
            stage = Path(tempfile.mkdtemp(prefix='.ca-restore-', dir=root))
            preserve = False
            try:
                staged, rollback = stage / 'new', stage / 'old'
                staged.mkdir()
                rollback.mkdir()
                new_dirs, new_files = set(), set()
                for rel, path, directory in entries(source, meta['excludes']):
                    if rel not in expected:
                        raise ValueError(f'快照含清单外文件：{rel}')
                    sha = expected.pop(rel)
                    if ignored(rel, omitted):
                        continue
                    if directory:
                        if sha is not None:
                            raise ValueError(f'快照目录类型不匹配：{rel}')
                        new_dirs.add(rel)
                    else:
                        if _copy(source, path, staged / rel) != sha:
                            raise ValueError(f'快照文件校验不通过：{rel}')
                        new_files.add(rel)
                if expected:
                    raise ValueError('快照含缺失文件，已取消恢复')
                moved, removed, created, installed = [], [], [], []
                try:
                    for rel in sorted(target_files):
                        old = rollback / rel
                        old.parent.mkdir(exist_ok=True, parents=True)
                        os.replace(safe_path(root, rel), old)
                        moved.append(rel)
                    for rel in sorted(target_dirs - new_dirs, key=len, reverse=True):
                        try:
                            safe_path(root, rel).rmdir()
                            removed.append(rel)
                        except OSError as exc:
                            # A protected, excluded descendant can keep the folder alive.
                            if exc.errno != errno.ENOTEMPTY or rel in new_files:
                                raise
                    for rel in sorted(new_dirs - target_dirs, key=len):
                        dest = safe_path(root, rel)
                        if not dest.exists():
                            dest.mkdir()
                            created.append(rel)
                    for rel in sorted(new_files):
                        dest = safe_path(root, rel)
                        if dest.exists():
                            raise FileExistsError(f'恢复期间出现新文件：{rel}')
                        os.replace(staged / rel, dest)
                        installed.append(rel)
                    validate_root(root, self.history)
                    for _ in entries(root, omitted | {stage.name.casefold()}):
                        pass
                except Exception:
                    try:
                        for rel in reversed(installed):
                            safe_path(root, rel).unlink()
                        for rel in reversed(created):
                            safe_path(root, rel).rmdir()
                        for rel in reversed(removed):
                            safe_path(root, rel).mkdir()
                        for rel in reversed(moved):
                            os.replace(rollback / rel, safe_path(root, rel))
                    except Exception as failure:
                        preserve = True
                        raise OSError(f'自动回滚未完成，原文件保留于 {rollback}') from failure
                    raise
            finally:
                if not preserve:
                    shutil.rmtree(stage)
