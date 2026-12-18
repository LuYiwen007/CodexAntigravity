"""Stream content hashes; keep only small text blobs in each on-disk manifest."""
from __future__ import annotations

import difflib
import hashlib
import io
import os
from contextlib import closing
from pathlib import Path, PureWindowsPath
import re
import sqlite3
import stat
import uuid
import zlib

MAX_TEXT = 256 * 1024
MAX_DIFF = 96 * 1024
CHUNK = 256 * 1024
_BAD = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_DEVICE = re.compile(r'^(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9¹²³])$', re.I)


def reserved(name):
    return bool(_DEVICE.fullmatch(name.split('.', 1)[0].rstrip()))


def _component(name):
    if (not name or name.rstrip(' .') != name or _BAD.search(name)
            or name.casefold() == '.git' or reserved(name)):
        raise ValueError(f'不安全的文件名或保留名：{name}')


def _plain(path, info):
    if (stat.S_ISLNK(info.st_mode)
            or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError(f'不允许符号链接、联接点或其他重解析点：{path}')
    if not stat.S_ISDIR(info.st_mode):
        if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
            raise ValueError(f'不允许特殊文件或硬链接：{path}')


def _inside(root, child):
    # WindowsPath comparisons fold case and respect component boundaries.
    resolved = child.resolve(strict=False)
    if resolved == root or not resolved.is_relative_to(root):
        raise ValueError(f'路径越过项目边界：{child}')
    return resolved


def validate_root(path, forbidden=None):
    """Require an explicitly selected local directory with no redirected ancestors."""
    candidate = Path(path)
    if (not candidate.is_absolute() or candidate == candidate.parent
            or (os.name == 'nt' and not re.fullmatch('[A-Za-z]:', candidate.drive))):
        raise ValueError('请选择本地磁盘上的项目子目录，不能选择盘符根目录')
    current = Path(candidate.anchor)
    for component in candidate.parts[1:]:
        _component(component)
        current /= component
        _plain(current, current.lstat())
    root = candidate.resolve(strict=True)
    if not root.is_dir() or root == root.parent:
        raise ValueError('目标必须是项目文件夹')
    if forbidden is not None:
        app = Path(forbidden).resolve()
        if root.is_relative_to(app) or app.is_relative_to(root):
            raise ValueError('项目目录不能与编排器的安装或数据目录重叠')
    return root


def _parts(rel):
    raw = str(rel)
    win = PureWindowsPath(raw)
    if win.anchor or not win.parts or '..' in win.parts:
        raise ValueError(f'需要项目内相对路径：{raw}')
    for part in win.parts:
        _component(part)
    return win.parts


def safe_path(root, rel):
    """Validate each existing segment before resolving, including the final file."""
    root = validate_root(root)
    result = root
    for part in _parts(rel):
        result /= part
        try:
            info = result.lstat()
        except FileNotFoundError:
            continue
        _plain(result, info)
    return _inside(root, result)


def check_cancel(cancel):
    if cancel is not None and cancel.is_set():
        raise InterruptedError('操作已终止')


def exclusions(excludes):
    names = {'.git'}
    for item in excludes or ():
        name = str(item).strip().replace('\\', '/').strip('/').casefold()
        if name:
            names.add(name)
    return names


def ignored(rel, names):
    """Also handle descendants when restore combines old and current exclusions."""
    parts = rel.casefold().split('/')
    return any(p in names or '/'.join(parts[:i+1]) in names for i, p in enumerate(parts))


def entries(root, excludes, cancel=None):
    """Walk without traversing ignored entries. Never silently skip inaccessible files."""
    root = validate_root(root)
    omitted = exclusions(excludes)

    def walk(folder, prefix):
        check_cancel(cancel)
        with os.scandir(folder) as stream:
            for ent in stream:
                check_cancel(cancel)
                rel = prefix + ent.name
                if ent.name.casefold() in omitted or rel.casefold() in omitted:
                    continue
                _component(ent.name)
                path = Path(ent.path)
                info = ent.stat(follow_symlinks=False)
                _plain(path, info)
                if stat.S_ISDIR(info.st_mode):
                    _inside(root, path)
                    yield rel, path, True
                    yield from walk(path, rel + '/')
                else:
                    yield rel, path, False

    return walk(root, '')


def tree_summary(root, excludes, cancel=None):
    lines, used, extra = [], 0, 0
    for rel, _, directory in entries(root, excludes, cancel):
        if used + len(rel) < 12000 and len(lines) < 400:
            lines.append(rel + ('/' if directory else ''))
            used += len(rel) + 2
        else:
            extra += 1
    if extra:
        lines.append(f'… 另有 {extra} 项')
    return '\n'.join(lines) or '（空目录）'


def stream_file(root, path, cancel=None, sink=None, keep_text=False):
    """Hash and optionally copy in a single pass. Refuse unstable source files."""
    _inside(root, path)
    _plain(path, path.lstat())
    sha = hashlib.sha256()
    with path.open('rb') as src:
        before = os.fstat(src.fileno())
        _plain(path, before)
        text = bytearray() if keep_text and before.st_size <= MAX_TEXT else None
        while True:
            check_cancel(cancel)
            chunk = src.read(CHUNK)
            if not chunk:
                break
            sha.update(chunk)
            if sink is not None:
                sink.write(chunk)
            if text is not None:
                if len(text) + len(chunk) > MAX_TEXT:
                    text = None
                else:
                    text.extend(chunk)
        after = os.fstat(src.fileno())
    if ((before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns)
            or not os.path.samestat(before, path.stat(follow_symlinks=False))):
        raise OSError(f'文件正在被修改，请稍后重试：{path}')
    return before, sha.hexdigest(), text


def _kind(data):
    if data is None:
        return '大文件（超过 256 KiB）'
    if b'\x00' in data:
        return '二进制文件'
    try:
        data.decode('utf-8')
    except UnicodeDecodeError:
        return '非 UTF-8 或二进制文件'
    return ''


def capture(root, dest, excludes, cancel=None):
    root = validate_root(root)
    dest = Path(dest)
    if dest.resolve().is_relative_to(root):
        raise ValueError('清单目录不能放在目标项目中')
    dest.mkdir(parents=True, exist_ok=True)
    validate_root(dest)
    temp = dest / (uuid.uuid4().hex + '.tmp')
    try:
        with closing(sqlite3.connect(temp)) as db:
            db.executescript("""
                PRAGMA cache_size=-1024;
                CREATE TABLE files(path TEXT PRIMARY KEY, size INTEGER, mtime_ns INTEGER,
                                   sha TEXT NOT NULL, reason TEXT NOT NULL);
                CREATE TABLE blobs(sha TEXT PRIMARY KEY, data BLOB NOT NULL);
            """)
            for rel, path, directory in entries(root, excludes, cancel):
                if directory:
                    continue
                info, sha, data = stream_file(root, path, cancel, keep_text=True)
                reason = _kind(data)
                db.execute('INSERT INTO files VALUES(?,?,?,?,?)',
                           (rel, info.st_size, info.st_mtime_ns, sha, reason))
                if not reason:
                    db.execute('INSERT OR IGNORE INTO blobs VALUES(?,?)',
                               (sha, zlib.compress(data, 1)))
            check_cancel(cancel)
            db.commit()
        os.replace(temp, dest / 'manifest.sqlite')
    finally:
        temp.unlink(missing_ok=True)


def _uri(folder):
    file = safe_path(folder, 'manifest.sqlite')
    return file.as_uri() + '?mode=ro&immutable=1'


def matches_manifest(folder, rows):
    """Compare a freshly copied snapshot to the exact file set presented for review."""
    with closing(sqlite3.connect(_uri(folder), uri=True)) as db:
        count = 0
        for path, sha in rows:
            if sha is None:
                continue
            if db.execute('SELECT sha FROM files WHERE path=?', (path,)).fetchone() != (sha,):
                return False
            count += 1
        return count == db.execute('SELECT COUNT(*) FROM files').fetchone()[0]


def changes(before, after):
    """Join on disk so unchanged project entries never become Python objects."""
    with closing(sqlite3.connect(_uri(before), uri=True)) as db:
        db.execute('ATTACH DATABASE ? AS latest', (_uri(after),))
        rows = db.execute("""
            SELECT a.path, CASE WHEN b.path IS NULL THEN 'deleted' ELSE 'modified' END
            FROM main.files AS a LEFT JOIN latest.files AS b ON a.path=b.path
            WHERE b.path IS NULL OR a.sha<>b.sha
            UNION ALL
            SELECT b.path, 'added' FROM latest.files AS b LEFT JOIN main.files AS a
            ON a.path=b.path WHERE a.path IS NULL
            ORDER BY 1
        """)
        return [dict(path=path, status=status) for path, status in rows]


def _text(folder, rel):
    with closing(sqlite3.connect(_uri(folder), uri=True)) as db:
        row = db.execute("""SELECT f.reason, substr(b.data,1,?) FROM files f
                             LEFT JOIN blobs b ON b.sha=f.sha WHERE f.path=?""",
                         (MAX_TEXT + 1024, rel)).fetchone()
        if row is None:
            return None, ''
        if row[0]:
            return '', row[0]
        decoder = zlib.decompressobj()
        raw = decoder.decompress(row[1], MAX_TEXT + 1)
        if not decoder.eof or len(raw) > MAX_TEXT:
            raise ValueError('文件内容已损坏或过大')
        return raw.decode('utf-8', errors='replace'), ''


def unified(before, after, rel):
    rel = '/'.join(_parts(rel))
    old, first = _text(before, rel)
    new, second = _text(after, rel)
    if first or second:
        return f'已跳过文本比较：{first or second}。'
    if old is None and new is None:
        raise FileNotFoundError(rel)
    if old == new:
        return ''
    a = (old or '').splitlines(keepends=True)
    b = (new or '').splitlines(keepends=True)
    if len(a) + len(b) > 14000:
        return '行数过多，已跳过文本比较。'
    if not a and not b:
        return '新增空文件' if old is None else '删除空文件'
    out = io.StringIO()
    for part in difflib.unified_diff(a, b, '旧/' + rel if old is not None else '/dev/null',
                                     '新/' + rel if new is not None else '/dev/null'):
        remaining = MAX_DIFF - out.tell()
        if len(part) > remaining:
            out.write(part[:remaining] + '\n… 差异过长，显示内容已截断')
            break
        out.write(part)
        if not part.endswith('\n'):
            out.write('\n\\ 文件末尾无换行\n')
    return out.getvalue()
