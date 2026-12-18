import json
import re
import shutil
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta

from diff.fs_diff import safe_path, validate_root


class DB:
    def __init__(self, data, snapshots=()):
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

            columns = {row[1] for row in db.execute("PRAGMA table_info(tasks)")}
            for name in ("root", "thread", "updated", "mode", "title"):
                if name not in columns:
                    db.execute(f"ALTER TABLE tasks ADD COLUMN {name} TEXT")
            db.execute("CREATE INDEX IF NOT EXISTS conversations ON tasks(thread,updated)")
            db.execute("CREATE INDEX IF NOT EXISTS recent ON tasks(updated DESC)")
            # Older builds recorded only the task id. Use the existing message and
            # snapshot indexes or the AG init event as a label, never as a command.
            roots = {s["task_id"]:s.get("root","") for s in snapshots}
            for row in db.execute("SELECT id FROM tasks WHERE updated IS NULL").fetchall():
                tid = row[0]
                last = db.execute("SELECT MAX(time) FROM messages WHERE task_id=?", (tid,)).fetchone()[0]
                user = db.execute("SELECT substr(body,1,100) FROM messages WHERE task_id=? AND role='user' "
                                  "ORDER BY id LIMIT 1", (tid,)).fetchone()
                manual = db.execute("SELECT 1 FROM messages WHERE task_id=? AND phase='SAVING' "
                                    "AND role='system' LIMIT 1", (tid,)).fetchone()
                root = roots.get(tid) or self._legacy_label(db, tid)
                db.execute("UPDATE tasks SET root=?,thread=?,updated=?,mode='auto',title=? WHERE id=?",
                           (root, tid if user and not manual else "", last or "", user[0] if user else "", tid))

    def _legacy_label(self, db, tid):
        try:
            row = db.execute("SELECT raw FROM messages WHERE task_id=? AND role='agy' AND raw!='' "
                             "ORDER BY id LIMIT 1", (tid,)).fetchone()
            if row:
                with safe_path(self.folder(tid), row[0]).open(encoding="utf-8", errors="replace") as log:
                    for _ in range(10):
                        line = log.readline(65536)
                        if not line:
                            break
                        try:
                            obj = json.loads(line.removeprefix("[out] "))
                            if obj.get("event") == "init":
                                cwd = obj["init"]["cwd"]
                                return cwd if isinstance(cwd, str) and len(cwd) < 4096 else ""
                        except (ValueError, KeyError, AttributeError, TypeError, RecursionError):
                            continue
        except (OSError, ValueError):
            pass
        return ""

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

    @staticmethod
    def cutoff():
        return (datetime.now() - timedelta(days=30)).isoformat(timespec="seconds")

    def chats(self, offset=0, root="", task_id=""):
        with self.connect() as db:
            rows = db.execute("""
                WITH recent AS (
                    SELECT id,root,thread,title,updated,mode,
                        row_number() OVER (PARTITION BY thread ORDER BY updated DESC,rowid DESC) AS rn
                    FROM tasks WHERE thread!='' AND updated>=?)
                SELECT id,root,thread,title,updated,mode FROM recent
                WHERE rn=1 AND (?='' OR root=? COLLATE NOCASE) AND (?='' OR id=?)
                ORDER BY updated DESC,id DESC LIMIT 31 OFFSET ?""",
                (self.cutoff(), root, root, task_id, task_id, max(0,int(offset)))).fetchall()
        return {"items":[dict(r) for r in rows[:30]], "more":len(rows)>30}

    def context(self, tid):
        with self.connect() as db:
            rows = db.execute("""SELECT role,substr(body,1,2500) FROM messages
                WHERE task_id IN (SELECT id FROM tasks WHERE thread=(SELECT thread FROM tasks WHERE id=?)
                AND updated>=?) AND role!='system' ORDER BY id DESC LIMIT 8""", (tid, self.cutoff())).fetchall()
        return "\n".join(f"{role} · {body}" for role,body in reversed(rows))[-8000:]

    def new(self, root="", title="", mode="auto", prior=None):
        tid = uuid.uuid4().hex
        self.folder(tid).mkdir()
        with self.connect() as db:
            db.execute("INSERT INTO tasks(id,root,thread,updated,mode,title) VALUES (?,?,?,?,?,?)",
                       (tid, str(root), prior["thread"] if prior else tid if title else "",
                        datetime.now().isoformat(timespec="microseconds"), mode,
                        prior["title"] if prior else title[:100]))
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
            for row in db.execute("SELECT id FROM tasks WHERE thread='' OR updated<?",
                                  (self.cutoff(),)).fetchall():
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
            db.execute("UPDATE tasks SET updated=? WHERE id=?",
                       (datetime.now().isoformat(timespec="microseconds"), tid))
            return db.execute("""INSERT INTO messages(task_id,role,phase,round,body,time,raw)
                VALUES(?,?,?,?,?,?,?)""", (tid, role, phase, n, body,
                datetime.now().isoformat(timespec="seconds"), raw)).lastrowid

    def timeline(self, task_id, before=0, thread=False):
        with self.connect() as db:
            where, args = "task_id=?", (task_id,)
            if thread:
                where = """task_id IN (SELECT id FROM tasks WHERE thread!='' AND
                           thread=(SELECT thread FROM tasks WHERE id=?) AND updated>=?)"""
                args = (task_id, self.cutoff())
            rows = db.execute(f"""SELECT id,role,phase,round,substr(body,1,64000) body,time,raw!='' raw
                FROM messages WHERE {where} AND id<? ORDER BY id DESC LIMIT 17""",
                (*args, int(before or 2**62))).fetchall()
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
