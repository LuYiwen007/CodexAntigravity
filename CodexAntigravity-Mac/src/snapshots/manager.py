"""Ten global save points, with a verified pre-restore copy and bounded directory index."""

import errno
import json
import os
import re
import shutil
import tempfile
import threading
import uuid
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path

from diff.fs_diff import (
    MANIFEST,
    NO_LINKS,
    capture,
    checkpoint,
    exclusions,
    manifest,
    manifest_uri,
    read_file,
    safe,
    skipped,
    validate_root,
)

LIMIT = 10


def _title(title):
    clean = re.sub(r'[\x00-\x1f\x7f/\\:*?"<>|]', "", title or "")
    return re.sub(r"\s+", " ", clean).strip(" ._")[:36].rstrip(" .") or "手动快照"


def _write_json(path, value):
    with path.open("x", encoding="utf-8") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2)


@contextmanager
def _parent(root, rel):
    path = safe(root, rel)
    if path != root / rel:
        raise ValueError("恢复前项目路径已被替换")
    fd = os.open(path.parent, os.O_DIRECTORY | os.O_RDONLY | NO_LINKS)
    try:
        yield path, fd
        if path != safe(root, rel) or not os.path.samestat(os.fstat(fd), path.parent.stat()):
            raise ValueError("恢复时路径发生变化")
    finally:
        os.close(fd)


def _put(root, row, source, existed):
    """Publish each verified file with a same-directory atomic rename."""
    rel = row["path"]
    with _parent(root, rel) as (path, fd):
        nonce = ".restore-" + uuid.uuid4().hex
        out = os.open(nonce, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=fd)
        try:
            with os.fdopen(out, "wb") as stream:
                digest, _ = read_file(safe(source, rel), output=stream)
                if digest != row["sha256"]:
                    raise ValueError(f"快照校验失败：{rel}")
                stream.flush()
                os.fchmod(stream.fileno(), row["mode"] & 0o777)
            os.utime(nonce, ns=(row["mtime_ns"], row["mtime_ns"]), dir_fd=fd)
            if existed:
                if read_file(path)[0] != existed:
                    raise ValueError(f"恢复前文件已变更：{rel}")
                os.replace(nonce, path.name, src_dir_fd=fd, dst_dir_fd=fd)
            else:
                # link() fails if another process created this file during recovery.
                os.link(nonce, path.name, src_dir_fd=fd, dst_dir_fd=fd)
        finally:
            try:
                os.unlink(nonce, dir_fd=fd)
            except FileNotFoundError:
                pass


def _apply(root, current, desired, ignored):
    """Reconcile only managed paths. Never recursively delete anything from the project."""
    source = safe(desired, "project")
    with closing(manifest(current)) as db:
        db.execute("ATTACH DATABASE ? AS wanted", (manifest_uri(desired),))
        # Remove obsolete files and handle file ↔ directory transitions, deepest first.
        rows = db.execute("""
            SELECT a.path, a.sha256, b.path AS replacement
            FROM main.files a LEFT JOIN wanted.files b USING(path)
            WHERE b.path IS NULL OR (a.sha256 IS NULL) != (b.sha256 IS NULL)
            ORDER BY a.path DESC""")
        for row in rows:
            rel = row["path"]
            if skipped(rel, ignored):
                continue
            with _parent(root, rel) as (path, fd):
                if row["sha256"] is None:
                    try:
                        os.rmdir(path.name, dir_fd=fd)
                    except OSError as exc:
                        # A protected child keeps its parent alive.
                        if exc.errno != errno.ENOTEMPTY or row["replacement"]:
                            raise
                else:
                    if read_file(path)[0] != row["sha256"]:
                        raise ValueError(f"恢复前文件已变更：{rel}")
                    os.unlink(path.name, dir_fd=fd)

        rows = db.execute("""
            SELECT b.*, a.sha256 AS old_hash
            FROM wanted.files b LEFT JOIN main.files a USING(path)
            WHERE a.path IS NULL OR a.sha256 IS NOT b.sha256
               OR (b.sha256 IS NOT NULL AND a.mode != b.mode)
            ORDER BY b.path""")
        for row in rows:
            rel = row["path"]
            if skipped(rel, ignored):
                continue
            if row["sha256"] is None:
                with _parent(root, rel) as (path, fd):
                    os.mkdir(path.name, dir_fd=fd)
            else:
                _put(root, row, source, row["old_hash"])


class Manager:
    def __init__(self, data: Path, history=None):
        self.data = Path(data).resolve()
        self.data.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.history = history or safe(self.data, "history")
        self.history.mkdir(mode=0o700, exist_ok=True)
        self.lock = threading.RLock()

    def _folder(self, name):
        if not isinstance(name, str) or not re.fullmatch(r"\d{8}_[^/]+", name):
            raise ValueError("快照名无效")
        return safe(self.history, name)

    def _index(self):
        records = []
        for path in self.history.iterdir():
            if (
                not re.fullmatch(r"\d{8}_[^/]+", path.name)
                or path.is_symlink()
                or not path.is_dir()
            ):
                continue
            try:
                record = json.loads(safe(path, "snapshot_info.json").read_text("utf-8"))
                if record.get("name") == path.name and record.get("format") == 1:
                    records.append(record)
            except (FileNotFoundError, ValueError, AttributeError):
                continue
        return sorted(records, key=lambda r: r["sequence"], reverse=True)

    def list(self, root: Path | None = None):
        with self.lock:
            target = str(validate_root(root, self.data)) if root is not None else None
            return [
                {k: row[k] for k in ("name", "prompt", "time", "task_id", "root")}
                for row in self._index()
                if target is None or target == row["root"]
            ]

    def meta(self, name):
        with self.lock:
            path = safe(self._folder(name), "snapshot_meta.json")
            return json.loads(path.read_text("utf-8"))

    def save(
        self, root: Path, title: str, meta: dict, excludes, on_delete=None, cancel=None, verify=None
    ):
        root = validate_root(root, self.data)
        # Do the costly I/O without blocking the window's history list.
        temp = Path(tempfile.mkdtemp(prefix=".saving-", dir=self.history))
        try:
            capture(root, temp, excludes, cancel=cancel, full=True)
            if verify:
                verify(temp)
            with self.lock:
                now = datetime.now().astimezone()
                prefix = f"{now:%Y%m%d}_{_title(title)}"
                records = self._index()
                # Keep advancing the counter even after the unsuffixed name was pruned.
                pattern = re.compile(re.escape(prefix) + r"(?:_(\d+))?")
                number = 1 + max(
                    (
                        int(match[1] or 1)
                        for row in records
                        if (match := pattern.fullmatch(row["name"]))
                    ),
                    default=0,
                )
                name = prefix if number == 1 else f"{prefix}_{number:02d}"
                while os.path.lexists(self._folder(name)):
                    number += 1
                    name = f"{prefix}_{number:02d}"
                payload = {
                    "prompt": "",
                    "task_id": None,
                    **meta,
                    "root": str(root),
                    "name": name,
                    "time": now.isoformat(),
                    "excludes": list(excludes),
                    "manifest_sha256": read_file(safe(temp, MANIFEST), cancel=cancel)[0],
                }
                _write_json(temp / "snapshot_meta.json", payload)
                brief = {k: payload[k] for k in ("name", "time", "task_id", "root")}
                brief.update(
                    prompt=str(payload["prompt"])[:140],
                    format=1,
                    sequence=1 + max((r["sequence"] for r in records), default=0),
                )
                _write_json(temp / "snapshot_info.json", brief)
                checkpoint(cancel)
                temp.rename(self._folder(name))
                retired = []
                for old in records[LIMIT - 1 :]:
                    if on_delete:
                        retired.append(self.meta(old["name"]))
                    shutil.rmtree(self._folder(old["name"]))
            for info in retired:
                on_delete(info)
            return name
        finally:
            if temp.exists():
                shutil.rmtree(temp)

    def restore(self, root: Path, name: str, excludes, cancel=None):
        root = validate_root(root, self.data)
        with self.lock:
            folder = self._folder(name)
            payload = self.meta(name)
            if payload.get("root") != str(root) or payload.get("name") != name:
                raise ValueError("只能恢复当前项目自己的快照")
            combined = list(excludes) + payload["excludes"]
            ignored = exclusions(combined)
            # Validate every source *before* the first destructive operation.
            if read_file(safe(folder, MANIFEST), cancel=cancel)[0] != payload["manifest_sha256"]:
                raise ValueError("快照清单损坏，无法恢复")
            with closing(manifest(folder)) as db:
                for row in db.execute("SELECT path, sha256 FROM files"):
                    checkpoint(cancel)
                    rel = row["path"]
                    if skipped(rel, ignored):
                        continue
                    source = safe(safe(folder, "project"), rel)
                    if row["sha256"] is None:
                        if not source.is_dir():
                            raise ValueError(f"快照目录缺失：{rel}")
                    elif read_file(source, cancel=cancel)[0] != row["sha256"]:
                        raise ValueError(f"快照校验失败：{rel}")
            recovery = Path(tempfile.mkdtemp(prefix="recovery-", dir=self.data))
            cleanup = True
            try:
                capture(root, recovery, combined, cancel=cancel, full=True)
                try:
                    _apply(root, recovery, folder, ignored)
                except Exception:
                    try:
                        partial = recovery / "partial"
                        capture(root, partial, combined, full=True)
                        _apply(root, partial, recovery, ignored)
                    except Exception as exc:
                        cleanup = False
                        raise RuntimeError(
                            f"恢复失败，回滚副本保留在 {recovery / 'project'}"
                        ) from exc
                    raise
            finally:
                if cleanup:
                    shutil.rmtree(recovery)
