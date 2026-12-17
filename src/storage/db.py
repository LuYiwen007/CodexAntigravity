import json
import re
import shutil
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime

from diff.fs_diff import safe_path, validate_root


class DB:
    def __init__(self, data):
        self.tasks = data / "tasks"
        self.tasks.mkdir(exist_ok=True)
        validate_root(self.tasks)
        self.path = data / "tasks.sqlite"
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS tasks(id TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS messages(
                    id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT, role TEXT, phase TEXT,
                    round INTEGER, body TEXT, time TEXT, raw TEXT,
                    FOREIGN KEY(task_id) REFERENCES tasks(id) ON DELETE CASCADE);
                CREATE INDEX IF NOT EXISTS timeline ON messages(task_id,id);
                CREATE TABLE IF NOT EXISTS rounds(task_id TEXT, round INTEGER, files TEXT, issues TEXT,
                    PRIMARY KEY(task_id,round), FOREIGN KEY(task_id) REFERENCES tasks(id) ON DELETE CASCADE);
            """)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=8)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    def folder(self, tid):
        if not re.fullmatch(r"[0-9a-f]{32}", tid):
            raise ValueError("无效任务编号")
        return safe_path(self.tasks, tid)

    def new(self):
        tid = uuid.uuid4().hex
        self.folder(tid).mkdir()
        with self.connect() as db:
            db.execute("INSERT INTO tasks VALUES(?)", (tid,))
        return tid

    def freeze(self, tid):
        copy = self.new()
        if tid:
            shutil.copytree(self.folder(tid), self.folder(copy), dirs_exist_ok=True, symlinks=True)
            with self.connect() as db:
                db.execute("""INSERT INTO messages(task_id,role,phase,round,body,time,raw)
                    SELECT ?,role,phase,round,body,time,raw FROM messages WHERE task_id=? ORDER BY id""",
                           (copy, tid))
                db.execute("INSERT INTO rounds SELECT ?,round,files,issues FROM rounds WHERE task_id=?",
                           (copy, tid))
        return copy

    def prune(self, keep):
        with self.connect() as db:
            for row in db.execute("SELECT id FROM tasks").fetchall():
                tid = row["id"]
                if tid not in keep:
                    folder = self.folder(tid)
                    try:
                        if folder.exists():
                            shutil.rmtree(folder)
                    except PermissionError:
                        continue
                    db.execute("DELETE FROM tasks WHERE id=?", (tid,))

    def add(self, tid, role, phase, n, body, raw=""):
        with self.connect() as db:
            return db.execute("""INSERT INTO messages(task_id,role,phase,round,body,time,raw)
                VALUES(?,?,?,?,?,?,?)""", (tid, role, phase, n, body,
                datetime.now().isoformat(timespec="seconds"), raw)).lastrowid

    def timeline(self, task_id, before=0):
        with self.connect() as db:
            rows = db.execute("""SELECT id,role,phase,round,substr(body,1,64000) body,time,raw!='' raw
                FROM messages WHERE task_id=? AND id<? ORDER BY id DESC LIMIT 17""",
                (task_id, int(before or 2**62))).fetchall()
        return {"items": [dict(r) for r in reversed(rows[:16])], "more": len(rows) > 16}

    def raw(self, id, page=0):
        with self.connect() as db:
            row = db.execute("SELECT task_id,raw FROM messages WHERE id=?", (int(id),)).fetchone()
        if not row or not row["raw"]:
            raise ValueError("该消息没有原始日志")
        log = safe_path(self.folder(row["task_id"]), row["raw"])
        # Seek by bytes, advancing boundaries past UTF-8 continuation bytes.
        with log.open("rb") as f:
            length = 32768
            f.seek(max(0, int(page)) * length)
            chunk = f.read(length + 4)
            start, end = 0, length
            while start < len(chunk) and (chunk[start] & 192) == 128:
                start += 1
            while end < len(chunk) and (chunk[end] & 192) == 128:
                end += 1
            return dict(text=chunk[start:end].decode("utf-8", errors="replace"), more=len(chunk) > end)

    def set_round(self, tid, n, files, issues=()):
        with self.connect() as db:
            db.execute("INSERT OR REPLACE INTO rounds VALUES (?,?,?,?)",
                       (tid, n, json.dumps(files, ensure_ascii=False), json.dumps(issues, ensure_ascii=False)))

    def changes(self, task_id):
        with self.connect() as db:
            return [dict(round=r["round"], files=json.loads(r["files"]), issues=json.loads(r["issues"]))
                    for r in db.execute("SELECT * FROM rounds WHERE task_id=? ORDER BY round", (task_id,))]
