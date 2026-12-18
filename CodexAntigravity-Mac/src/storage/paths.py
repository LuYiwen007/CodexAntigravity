"""Resolve record locations independently of credentials and CLI runtime state."""

import os
import shutil
import tempfile
from pathlib import Path

from diff.fs_diff import _overlap, safe, validate_root

LABELS = {"chat": "聊天记录", "logs": "运行日志", "history": "代码快照"}


def defaults(data):
    return {"chat": str(data), "logs": str(data), "history": str(data / "history")}


def locations(data, values, project=None, *, setup=False, previous=None):
    paths = {}
    for kind, label in LABELS.items():
        try:
            value = values.get(kind, "") if isinstance(values, dict) else ""
            if not isinstance(value, str) or not value.strip():
                raise ValueError("路径不能为空")
            path = Path(value).expanduser()
            default = Path(defaults(data)[kind])
            if path != default:
                path = validate_root(path, data)
                if project and _overlap(path, project):
                    raise ValueError("不能与当前项目重叠")
                if any(_overlap(path, p) for p in paths.values()):
                    raise ValueError("请为不同类型的记录分别选择文件夹")
                marker = safe(path, ".codex-antigravity-" + kind)
                if not marker.is_file():
                    if not setup or any(child.name != ".DS_Store" for child in path.iterdir()):
                        raise ValueError("请选择空文件夹或该类型原先的存放目录")
            if (
                not path.is_dir()
                or path.is_symlink()
                or not os.access(path, os.R_OK | os.W_OK | os.X_OK)
            ):
                raise ValueError("文件夹不存在或不可写")
            if setup:
                with tempfile.NamedTemporaryFile(dir=path) as f:
                    f.write(b"ok")
                    f.flush()
            paths[kind] = path
        except (OSError, ValueError, RuntimeError) as exc:
            raise ValueError(f"{label}路径无效，请在设置中指向可写文件夹。{exc}") from None
    if setup:
        for kind, path in paths.items():
            if path == Path(defaults(data)[kind]):
                continue
            marker = safe(path, ".codex-antigravity-" + kind)
            if marker.exists():
                continue
            if previous and previous[kind] != path:
                copy_records(kind, previous[kind], path)
            marker.touch(mode=0o600, exist_ok=False)
    return paths


def copy_records(kind, source, dest):
    """Seed an empty destination. Never replace files or move login/runtime data."""
    import re

    from snapshots.manager import Manager

    if kind == "history":
        names = [item["name"] for item in Manager(source.parent, source).list()]
    elif kind == "chat":
        names = ["events.sqlite", "runs"]
    else:
        names = ["application.log", "application.log.1", "application.log.2", "cli"]

    def exclude(folder, children):
        ignored = []
        for child in children:
            if child.casefold() == ".git" or (kind == "chat" and re.fullmatch(r"\d+\.log", child)):
                ignored.append(child)
            elif (Path(folder) / child).is_symlink():
                raise ValueError("记录目录含有符号链接，已停止复制")
        return ignored

    with tempfile.TemporaryDirectory(dir=dest) as staging:
        for name in names:
            src = safe(source, name)
            if src.is_dir():
                shutil.copytree(src, Path(staging) / name, ignore=exclude)
            elif src.is_file():
                shutil.copy2(src, Path(staging) / name)
        for child in Path(staging).iterdir():
            target = safe(dest, child.name)
            if target.exists():
                raise ValueError("目标文件夹已变化，请重新选择")
            child.rename(target)
