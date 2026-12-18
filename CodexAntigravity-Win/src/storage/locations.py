"""Explicit writable destinations. Copy only the app-owned record sets on relocation."""
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import shutil
import tempfile

from diff.fs_diff import validate_root, safe_path

LABELS = {"chats":"聊天记录", "logs":"运行日志", "history":"项目快照", "quota":"额度记录"}


def defaults(data):
    return {"chats":data, "logs":data/"logs", "history":data/"history", "quota":data}


def read(data):
    path = safe_path(data, "locations.json")
    if not path.exists():
        return {key:str(p) for key,p in defaults(data).items()}
    try:
        settings = json.loads(path.read_text(encoding="utf-8"))
        return {k:v if isinstance(v := settings.get(k), str) else "" for k in LABELS}
    except (ValueError, AttributeError, OSError):
        return dict.fromkeys(LABELS, "")


def validate(data, values, project=None, probe=False):
    paths = {}
    original = defaults(data)
    protected = [Path.home()/".gemini", Path.home()/".codex", Path.home()/".antigravity",
                 Path.home()/"AppData/Local/agy"]
    if os.getenv("CODEX_HOME"):
        protected.append(Path(os.environ["CODEX_HOME"]))
    for key, label in LABELS.items():
        try:
            raw = values.get(key, "").strip()
            path = validate_root(raw)
            if path != original[key]:
                if any(path.is_relative_to(p) or p.is_relative_to(path)
                       for p in [data.parent, *protected] + ([project] if project else [])):
                    raise ValueError("请使用安装、配置及项目目录之外的独立文件夹")
                if any(path.is_relative_to(p) or p.is_relative_to(path) for p in paths.values()):
                    raise ValueError("请为每类记录选择独立文件夹")
            if probe:
                with tempfile.TemporaryFile(dir=path) as test:
                    test.write(b"ok")
                    test.flush()
            if key == "chats":
                safe_path(path, "tasks.sqlite")
                safe_path(path, "tasks")
            if key == "quota":
                safe_path(path, "quota.sqlite")
            if key == "logs":
                for name in ("app.log", "agy.log", "app.log.1", "app.log.2", "app.log.3"):
                    safe_path(path, name)
            paths[key] = path
        except (ValueError, OSError, AttributeError) as exc:
            raise ValueError(f"{label}路径无效，请指向一个已存在且可写的本地文件夹。{exc}") from exc
    return paths


def files(key, path):
    if key == "history":
        from snapshots.manager import SnapshotManager
        return [i["name"] for i in SnapshotManager(path).list()]
    names = {"logs":["app.log", "app.log.1", "app.log.2", "app.log.3", "agy.log"],
             "chats":["tasks.sqlite", "tasks"], "quota":["quota.sqlite"]}
    return [name for name in names[key] if safe_path(path, name).exists()]


def copy_item(source, target):
    if source.is_dir():
        target.mkdir()
        for name in os.listdir(source):
            copy_item(safe_path(source, name), target/name)
    else:
        with source.open("rb") as inp, target.open("xb") as out:
            shutil.copyfileobj(inp, out, length=256*1024)


def relocate(data, old, new):
    moves = []
    for key, target in new.items():
        if old.get(key) and Path(old[key]) == target:
            continue
        src = Path(old.get(key, ""))
        if not old.get(key) or not src.is_absolute() or not src.is_dir():
            if target != defaults(data)[key] and any(target.iterdir()):
                raise ValueError(f"{LABELS[key]}请指向空文件夹，或者重新连接原来的存储目录。")
            continue  # Explicit repair of an unavailable drive.
        src = validate_root(src)
        if target.is_relative_to(src) or src.is_relative_to(target):
            raise ValueError("新旧记录文件夹不能嵌套")
        if (target != defaults(data)[key] and any(target.iterdir())) or files(key, target):
            raise ValueError(f"{LABELS[key]}目标已有文件，请指向一个空文件夹，避免覆盖原有记录。")
        for name in files(key, src):
            moves.append((safe_path(src, name), target/name))
    for src, dst in moves:
        copy_item(src, dst)


def commit(data, paths):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=data, delete=False) as f:
        json.dump({k:str(v) for k,v in paths.items()}, f, ensure_ascii=False, indent=2)
    os.replace(f.name, safe_path(data, "locations.json"))


def switch_log(path=None):
    logger = logging.getLogger()
    for handler in list(logger.handlers):
        if getattr(handler,"orchestrator",False):
            logger.removeHandler(handler)
            handler.close()
    if path:
        handler = RotatingFileHandler(safe_path(path, "app.log"), maxBytes=1024*1024, backupCount=3,
                                      encoding="utf-8", errors="replace")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        handler.orchestrator = True
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
