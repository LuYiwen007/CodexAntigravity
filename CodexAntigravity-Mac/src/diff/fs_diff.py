"""Disk-backed project manifests. All relative paths are untrusted, even from history."""

import difflib
import hashlib
import os
import sqlite3
import stat
import tempfile
import unicodedata
import zlib
from contextlib import closing
from pathlib import Path

DEFAULT_EXCLUDES = (".git", "node_modules", ".venv", "__pycache__", "dist", "build")
TEXT_LIMIT = 128 * 1024
DIFF_LIMIT = 96 * 1024
NO_LINKS = getattr(os, "O_NOFOLLOW_ANY", os.O_NOFOLLOW)
MANIFEST = "manifest.sqlite"


def _key(value):
    # APFS commonly ignores casing and canonical Unicode composition.
    return unicodedata.normalize("NFD", str(value)).casefold()


def _overlap(a, b):
    a, b = Path(_key(a)), Path(_key(b))
    return a.is_relative_to(b) or b.is_relative_to(a)


def _check_parts(path):
    if any(_key(part) == ".git" for part in path.parts):
        raise ValueError("不能访问保留目录")


def _directory(root):
    path = Path(root).expanduser()
    _check_parts(path)
    if path.is_symlink():
        raise ValueError("目录不能是符号链接")
    path = path.resolve(strict=True)
    _check_parts(path)
    if not path.is_dir():
        raise ValueError("请选择有效文件夹")
    return path


def validate_root(root: Path, data: Path) -> Path:
    path = _directory(root)
    home = Path.home().resolve()
    if (
        not Path(root).expanduser().is_absolute()
        or Path(_key(home)).is_relative_to(Path(_key(path)))
        or path == Path(path.anchor)
        or _overlap(path, Path(data).resolve())
        or any(
            _overlap(path, home / directory) for directory in (".codex", ".gemini", ".antigravity")
        )
    ):
        raise ValueError("项目不能是系统根、用户主目录、全局配置或应用数据目录及其上级")
    return path


def relative(rel):
    path = Path(rel)
    _check_parts(path)
    if not path.parts or path.is_absolute() or ".." in path.parts or "\0" in str(rel):
        raise ValueError("路径越界")
    return path


def safe(root, rel) -> Path:
    root = _directory(root)
    path = root
    for part in relative(rel).parts:
        path /= part
        if path.is_symlink():
            raise ValueError("不允许经过符号链接")
    if not path.resolve().is_relative_to(root):
        raise ValueError("路径越界")
    return path


def exclusions(excludes):
    return set(DEFAULT_EXCLUDES) | {
        _key(relative(item))
        for item in excludes
        if str(item).strip() and _key(Path(item)) != ".git"
    }


def skipped(rel, ignored):
    path = Path(rel)
    return any(
        _key(p.name) in ignored or _key(p) in ignored for p in (path, *path.parents) if p.parts
    )


def checkpoint(cancel):
    if cancel and cancel():
        raise InterruptedError("操作已终止")


def entries(root, excludes, cancel=None):
    """Walk via real directory descriptors. Don't stat excluded entries or follow links."""
    ignored = exclusions(excludes)
    device = root.stat().st_dev

    def visit(folder):
        descriptor = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | NO_LINKS)
        try:
            with os.scandir(descriptor) as stream:
                for entry in stream:
                    checkpoint(cancel)
                    path = folder / entry.name
                    rel = str(path.relative_to(root))
                    if _key(entry.name) in ignored or _key(rel) in ignored:
                        continue
                    info = entry.stat(follow_symlinks=False)
                    if info.st_dev != device:
                        continue
                    if stat.S_ISREG(info.st_mode):
                        yield rel, info
                    elif stat.S_ISDIR(info.st_mode):
                        yield rel, info
                        yield from visit(path)
        finally:
            os.close(descriptor)

    yield from visit(root)


def summary(root, excludes):
    """Bound both traversal and what is sent to the planner."""
    lines = []
    budget = 12000
    with closing(entries(_directory(root), excludes)) as stream:
        for rel, info in stream:
            line = rel + ("/" if stat.S_ISDIR(info.st_mode) else f" ({info.st_size} B)")
            budget -= len(line) + 1
            if budget < 0 or len(lines) >= 250:
                lines.append("…（仅展示部分目录）")
                break
            lines.append(line)
    return "\n".join(lines) or "（空项目）"


def read_file(path, info=None, output=None, text=False, cancel=None):
    """Hash all bytes in chunks, optionally stream a full copy or keep bounded UTF-8."""
    digest = hashlib.sha256()
    content = None
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | NO_LINKS)
    with os.fdopen(fd, "rb") as stream:
        initial = os.fstat(fd)
        if not stat.S_ISREG(initial.st_mode) or (info and not os.path.samestat(info, initial)):
            raise ValueError(f"文件已被替换：{path.name}")
        if text and initial.st_size <= TEXT_LIMIT:
            content = bytearray()
        while chunk := stream.read(256 * 1024):
            checkpoint(cancel)
            digest.update(chunk)
            if output is not None:
                output.write(chunk)
            if content is not None:
                if b"\0" in chunk or len(content) + len(chunk) > TEXT_LIMIT:
                    content = None
                else:
                    content.extend(chunk)
        final = os.fstat(fd)
        expected = info or initial
        if (expected.st_size, expected.st_mtime_ns) != (final.st_size, final.st_mtime_ns):
            raise ValueError(f"读取时文件发生变化，请重试：{path.name}")
    if content is not None:
        try:
            content.decode("utf-8")
            content = zlib.compress(content, 1)
        except UnicodeDecodeError:
            content = None
    return digest.hexdigest(), content


def capture(root: Path, dest: Path, excludes, cancel=None, *, full=False):
    """Publish the manifest atomically. Full captures go into a new staging directory."""
    root = _directory(root)
    root_stat = root.stat()
    dest = Path(dest)
    if dest.is_symlink() or _overlap(root, dest.resolve()):
        raise ValueError("清单目录无效或与项目重叠")
    dest.mkdir(parents=True, exist_ok=True, mode=0o700)
    dest = _directory(dest)
    if full:
        (dest / "project").mkdir(mode=0o700)
    fd, name = tempfile.mkstemp(dir=dest)
    os.close(fd)
    tmp = Path(name)
    try:
        with closing(sqlite3.connect(tmp)) as db:
            db.execute("PRAGMA cache_size = -1024")
            db.execute("""CREATE TABLE files(
                path TEXT PRIMARY KEY, size INTEGER, mtime_ns INTEGER, mode INTEGER,
                sha256 TEXT, text BLOB)""")
            for rel, info in entries(root, excludes, cancel):
                digest = content = None
                if stat.S_ISDIR(info.st_mode):
                    if not full:
                        continue
                    (dest / "project" / rel).mkdir()
                else:
                    path = safe(root, rel)
                    if path != root / rel:
                        raise ValueError("项目路径已被替换")
                    if full:
                        saved = dest / "project" / rel
                        with saved.open("xb") as out:
                            digest, _ = read_file(path, info, out, cancel=cancel)
                            os.fchmod(out.fileno(), info.st_mode & 0o777)
                        os.utime(saved, ns=(info.st_mtime_ns, info.st_mtime_ns))
                    else:
                        digest, content = read_file(path, info, text=True, cancel=cancel)
                db.execute(
                    "INSERT INTO files VALUES (?, ?, ?, ?, ?, ?)",
                    (rel, info.st_size, info.st_mtime_ns, info.st_mode & 0o777, digest, content),
                )
            db.commit()
        checkpoint(cancel)
        if (
            _directory(root) != root
            or _directory(dest) != dest
            or not os.path.samestat(root_stat, root.stat())
        ):
            raise ValueError("项目路径已被替换")
        tmp.replace(dest / MANIFEST)
    finally:
        tmp.unlink(missing_ok=True)


def manifest_uri(folder):
    path = safe(folder, MANIFEST)
    return path.as_uri() + "?mode=ro&immutable=1"


def manifest(folder):
    db = sqlite3.connect(manifest_uri(folder), uri=True)
    db.execute("PRAGMA trusted_schema = OFF")
    db.row_factory = sqlite3.Row
    return db


def changes(before: Path, after: Path):
    # Only changed paths reach Python. No historical text is read here.
    with closing(manifest(before)) as db:
        db.execute("ATTACH DATABASE ? AS newer", (manifest_uri(after),))
        rows = db.execute("""
            SELECT a.path AS path, CASE WHEN b.path IS NULL THEN 'D' ELSE 'M' END AS status
            FROM main.files a LEFT JOIN newer.files b USING(path)
            WHERE b.path IS NULL OR a.sha256 IS NOT b.sha256 OR a.mode != b.mode
            UNION ALL
            SELECT b.path, 'A' FROM newer.files b LEFT JOIN main.files a USING(path)
            WHERE a.path IS NULL ORDER BY path""")
        return [dict(row) for row in rows]


def unified(before: Path, after: Path, rel: str) -> str:
    rel = str(relative(rel))
    rows = []
    for folder in (before, after):
        with closing(manifest(folder)) as db:
            row = db.execute("SELECT * FROM files WHERE path=?", (rel,)).fetchone()
            if row and row["text"] is None:
                return "已跳过二进制、非 UTF-8 或超过 128 KiB 的文件。"
            rows.append(row)
    old, new = rows
    if not old and not new:
        raise ValueError("清单中不存在此文件")
    lines = []
    for row in rows:
        raw = zlib.decompressobj().decompress(row["text"], TEXT_LIMIT + 1) if row else b""
        if len(raw) > TEXT_LIMIT or raw.count(b"\n") + raw.count(b"\r") > 6000:
            return "行数或文件过大，已跳过对比。"
        lines.append(raw.decode("utf-8").splitlines(keepends=True))
    result = ""
    if old and new and old["mode"] != new["mode"]:
        result = f"文件权限 {old['mode']:03o} → {new['mode']:03o}\n"
    for line in difflib.unified_diff(
        *lines, f"a/{rel}" if old else "/dev/null", f"b/{rel}" if new else "/dev/null"
    ):
        if len(result) + len(line) > DIFF_LIMIT:
            return result + line[: DIFF_LIMIT - len(result)] + "\n…（差异已截断）"
        result += line if line.endswith("\n") else line + "\n\\ No newline at end of file\n"
    return result or ("空文件" if not old or not new else "没有文本差异")


def evidence(folder, paths):
    """Bounded review context from the same immutable data as the diff."""
    listing = []
    notes = {}
    with closing(manifest(folder)) as db:
        count = db.execute("SELECT count(*) FROM files").fetchone()[0]
        budget = 6500
        for row in db.execute("SELECT path,size FROM files ORDER BY path LIMIT 150"):
            line = f"{row['path']} ({row['size']} B)"
            if len(line) + 1 > budget:
                break
            budget -= len(line) + 1
            listing.append(line)
        for path in paths:
            row = db.execute("SELECT size,text FROM files WHERE path=?", (path,)).fetchone()
            if row is None:
                notes[path] = "已删除"
            elif row["text"] is None:
                notes[path] = f"{row['size']} B，无法展示正文"
            else:
                raw = zlib.decompressobj().decompress(row["text"], TEXT_LIMIT + 1)
                if len(raw) > TEXT_LIMIT:
                    raise ValueError("清单文本超过上限")
                encoding = "UTF-8 有 BOM" if raw.startswith(b"\xef\xbb\xbf") else "UTF-8 无 BOM"
                endings = []
                crlf = raw.count(b"\r\n")
                if crlf:
                    endings.append("CRLF")
                if raw.count(b"\n") > crlf:
                    endings.append("LF")
                if raw.count(b"\r") > crlf:
                    endings.append("CR")
                final_newline = "是" if raw.endswith((b"\n", b"\r")) else "否"
                notes[path] = (
                    f"{len(raw)} B，{encoding}，换行 {'/'.join(endings) or '无'}，末尾换行 {final_newline}"
                )
    return f"受管文件 {count} 个，列出 {len(listing)} 个\n" + "\n".join(listing), notes
