"""Paged timeline and per-round indexes. Logs and manifests stay on disk."""

import calendar
import json
import re
import shutil
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime

from diff.fs_diff import safe, unified


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def month_ago(now=None):
    date = now or datetime.now()
    month = date.month - 1 or 12
    year = date.year - int(date.month == 1)
    return date.replace(
        year=year, month=month, day=min(date.day, calendar.monthrange(year, month)[1])
    ).timestamp()


class Storage:
    def __init__(self, data, logs=None):
        self.logs = logs or data
        safe(data, "runs").mkdir(mode=0o700, exist_ok=True)
        safe(self.logs, "cli").mkdir(mode=0o700, exist_ok=True)
        self.data = data
        self.db = safe(data, "events.sqlite")
        with self.connect() as c:
            c.executescript("""
            CREATE TABLE IF NOT EXISTS timeline(
              id INTEGER PRIMARY KEY AUTOINCREMENT,task_id TEXT,role TEXT,stage TEXT,
              round INTEGER,text TEXT,time TEXT,raw INTEGER);
            CREATE INDEX IF NOT EXISTS bytask ON timeline(task_id,id);
            CREATE TABLE IF NOT EXISTS sessions(
              task_id TEXT PRIMARY KEY, root TEXT NOT NULL, thread TEXT NOT NULL, title TEXT NOT NULL,
              updated REAL NOT NULL, mode TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS focus(root TEXT PRIMARY KEY,task_id TEXT);
            CREATE INDEX IF NOT EXISTS recent_threads ON sessions(root,thread,updated DESC);
            CREATE TABLE IF NOT EXISTS rounds(
              task_id TEXT,round INTEGER,files TEXT,review TEXT,PRIMARY KEY(task_id,round));
            """)

    @contextmanager
    def connect(self):
        c = sqlite3.connect(self.db, timeout=5)
        c.row_factory = sqlite3.Row
        try:
            with c:
                yield c
        finally:
            c.close()

    def folder(self, task):
        if not re.fullmatch("[0-9a-f]{32}", task):
            raise ValueError("任务编号无效")
        return safe(self.data, "runs/" + task)

    def begin(self, task, root, prompt, mode, previous=""):
        with self.connect() as c:
            row = c.execute(
                "SELECT thread,title FROM sessions WHERE task_id=? AND root=?",
                (previous, str(root)),
            ).fetchone()
            thread, title = row if row else (task, " ".join(prompt.split())[:80])
            c.execute(
                "INSERT INTO sessions VALUES(?,?,?,?,?,?)",
                (task, str(root), thread, title, time.time(), mode),
            )

            c.execute("INSERT OR REPLACE INTO focus VALUES(?,?)", (str(root), task))

    def focus(self, root, task=None):
        with self.connect() as c:
            if task:
                c.execute("INSERT OR REPLACE INTO focus VALUES(?,?)", (str(root), task))
                return task
            row = c.execute(
                """SELECT s.task_id FROM sessions s
                LEFT JOIN focus f ON f.root=s.root AND s.task_id=f.task_id
                WHERE s.root=? AND updated>=?
                ORDER BY f.task_id IS NOT NULL DESC, updated DESC LIMIT 1""",
                (str(root), month_ago()),
            ).fetchone()
            return row[0] if row else ""

    def chats(self, root, offset=0):
        with self.connect() as c:
            rows = c.execute(
                """SELECT task_id,thread,title,updated,mode FROM (
              SELECT *,row_number() over (partition by thread order by updated desc,rowid desc) as pos
              FROM sessions WHERE root=? AND updated>=?)
              WHERE pos=1 ORDER BY updated DESC LIMIT 51 OFFSET ?""",
                (str(root), month_ago(), max(0, int(offset))),
            )
            return [dict(r) for r in rows]

    def projects(self):
        with self.connect() as c:
            return [
                r[0]
                for r in c.execute(
                    "SELECT root FROM sessions WHERE updated>=? GROUP BY root ORDER BY max(updated) DESC LIMIT 30",
                    (month_ago(),),
                )
            ]

    def session(self, root, task):
        with self.connect() as c:
            r = c.execute(
                "SELECT * FROM sessions WHERE root=? AND task_id=? AND updated>=?",
                (str(root), task, month_ago()),
            ).fetchone()
            if not r:
                raise ValueError("当前项目没有这条对话，可能已超过一个月")
            return dict(r)

    def members(self, root, task):
        with self.connect() as c:
            return {
                r[0]
                for r in c.execute(
                    """SELECT task_id FROM sessions WHERE root=? AND
              thread=(SELECT thread FROM sessions WHERE task_id=?) AND updated>=?""",
                    (str(root), task, month_ago()),
                )
            }

    def event(self, task, role, stage, number, text, raw=False):
        with self.connect() as c:
            c.execute("UPDATE sessions SET updated=? WHERE task_id=?", (time.time(), task))
            return c.execute(
                "INSERT INTO timeline VALUES(NULL,?,?,?,?,?,?,?)",
                (
                    task,
                    role,
                    stage,
                    number,
                    text,
                    datetime.now().astimezone().isoformat(),
                    int(raw),
                ),
            ).lastrowid

    def finish(self, idx, text):
        with self.connect() as c:
            c.execute("UPDATE timeline SET text=? WHERE id=?", (text[:48000], idx))

    def events(self, task, before=None, conversation=False):
        with self.connect() as c:
            if conversation:
                rows = c.execute(
                    """SELECT t.* FROM timeline t JOIN sessions s ON t.task_id=s.task_id
                  JOIN sessions active ON active.task_id=? AND s.thread=active.thread AND s.root=active.root
                  WHERE s.updated>=? AND t.id<? ORDER BY t.id DESC LIMIT 20""",
                    (task, month_ago(), int(before or 2**62)),
                )
                return [dict(row, raw=bool(row["raw"])) for row in rows][::-1]
            rows = c.execute(
                """SELECT * FROM timeline WHERE task_id=? AND id<?
                                ORDER BY id DESC LIMIT 20""",
                (task, int(before or 2**62)),
            )
            return [dict(row, raw=bool(row["raw"])) for row in rows][::-1]

    def logpath(self, task, idx):
        self.folder(task)  # validate the ID
        folder = safe(self.logs, "cli/" + task)
        folder.mkdir(mode=0o700, exist_ok=True)
        return safe(folder, f"{int(idx)}.log")

    def log(self, idx, offset, allowed):
        with self.connect() as c:
            row = c.execute(
                "SELECT task_id FROM timeline WHERE id=? AND raw=1", (int(idx),)
            ).fetchone()
        if not row or row[0] not in allowed:
            raise ValueError("当前项目没有此日志")
        path = self.logpath(row[0], idx)
        if not path.exists() and self.folder(row[0]).is_dir():
            path = safe(self.folder(row[0]), f"{int(idx)}.log")
        if not path.exists():
            return dict(text="", next=None)
        with path.open("rb") as f:
            f.seek(max(0, int(offset)))
            buf = f.read(16384)
            while (
                len(buf) >= 16384
                and (tail := f.peek(1))
                and tail[0] & 192 == 128
                and len(buf) < 16388
            ):
                buf += f.read(1)
            return dict(text=buf.decode("utf8", "replace"), next=f.tell() if f.peek(1) else None)

    def record(self, task, number, files):
        with self.connect() as c:
            c.execute(
                "INSERT OR REPLACE INTO rounds VALUES(?,?,?,NULL)", (task, number, encode(files))
            )

    def review(self, task, number, review):
        with self.connect() as c:
            c.execute(
                "UPDATE rounds SET review=? WHERE task_id=? AND round=?",
                (encode(review), task, number),
            )

    def pending_review(self, task):
        """Recognize the v1.2 empty headless result as well as newer blocked reviews."""
        with self.connect() as c:
            last = c.execute(
                """SELECT t.role,t.stage,t.text,t.round,r.review FROM timeline t
                JOIN sessions s ON s.task_id=t.task_id
                LEFT JOIN rounds r ON r.task_id=t.task_id AND r.round=t.round
                WHERE t.task_id=? AND s.mode='auto' ORDER BY t.id DESC LIMIT 1""",
                (task,),
            ).fetchone()
            if not last or last["stage"] != "AG_REVIEWING" or last["role"] != "agy":
                return False
            if last["review"]:
                return json.loads(last["review"]).get("verdict") in ("DENIED", "UNPARSED")
            return "headless mode cannot prompt" in last["text"] and "auto-denied" in last["text"]

    def review_material(self, task):
        with self.connect() as c:
            rows = c.execute(
                """SELECT role,stage,text FROM timeline WHERE task_id=?
                    AND (role='user' OR (role='agy' AND stage='AG_PLANNING') OR role='codex')
                    ORDER BY id""",
                (task,),
            )
            prompt = plan = report = ""
            for row in rows:
                if row["role"] == "user":
                    prompt = (prompt + "\n" + row["text"]).strip()[-48000:]
                elif row["role"] == "agy":
                    plan = row["text"]
                else:
                    report = row["text"]
            if not all((prompt, plan, report)):
                raise ValueError("缺少原始任务、设计或修改报告，无法直接重试审查。")
            return prompt, plan, report

    def last_round(self, task):
        with self.connect() as c:
            return c.execute(
                "SELECT coalesce(max(round),0) FROM rounds WHERE task_id=?", (task,)
            ).fetchone()[0]

    def latest(self, task):
        with self.connect() as c:
            row = c.execute(
                "SELECT round,files FROM rounds WHERE task_id=? ORDER BY round DESC LIMIT 1",
                (task,),
            ).fetchone()
            return (row[0], json.loads(row[1])) if row else (0, [])

    def rounds(self, task):
        with self.connect() as c:
            rows = c.execute("SELECT * FROM rounds WHERE task_id=? ORDER BY round", (task,))
            return [
                dict(
                    round=r["round"],
                    files=json.loads(r["files"]),
                    issues=json.loads(r["review"] or "{}").get("issues", []),
                )
                for r in rows
            ]

    def reviews(self, task):
        with self.connect() as c:
            return [
                dict(json.loads(r[1]), round=r[0])
                for r in c.execute(
                    "SELECT round,review FROM rounds WHERE task_id=? AND review IS NOT NULL ORDER BY round",
                    (task,),
                )
            ]

    def diff(self, task, number, rel):
        number = int(number)
        if not 1 <= number <= 101:
            raise ValueError("轮次无效")
        folder = self.folder(task)
        return unified(safe(folder, "0"), safe(folder, str(number)), rel)

    def prune(self, keep, active=""):
        # The snapshot index owns diff evidence. Conversation lifetime is independent.
        with self.connect() as c:
            cutoff = month_ago()
            expired = {
                r[0]
                for r in c.execute(
                    "SELECT task_id FROM sessions WHERE updated<? AND task_id<>?", (cutoff, active)
                )
            }
            # A manually frozen copy may still be referenced by an older snapshot.
            # Expire its chat and logs too, while retaining the snapshot's review evidence.
            expired.update(
                row[0]
                for row in c.execute(
                    """SELECT t.task_id FROM timeline t
                LEFT JOIN sessions s ON t.task_id=s.task_id WHERE s.task_id IS NULL
                GROUP BY t.task_id HAVING max(julianday(t.time))<julianday(?,'unixepoch')""",
                    (cutoff,),
                )
            )
            for task in expired:
                c.execute("DELETE FROM focus WHERE task_id=?", (task,))
                c.execute("DELETE FROM sessions WHERE task_id=?", (task,))
                c.execute("DELETE FROM timeline WHERE task_id=?", (task,))
            keep = set(keep) | {r[0] for r in c.execute("SELECT task_id FROM sessions")}
        for task in expired:
            self.folder(task)
            logs = safe(self.logs, "cli/" + task)
            if logs.is_dir():
                shutil.rmtree(logs)

        for p in safe(self.data, "runs").iterdir():
            if p.name in keep or p.is_symlink() or not re.fullmatch("[0-9a-f]{32}", p.name):
                continue
            with self.connect() as c:
                c.execute("DELETE FROM timeline WHERE task_id=?", (p.name,))
                c.execute("DELETE FROM rounds WHERE task_id=?", (p.name,))
            shutil.rmtree(self.folder(p.name))
            logs = safe(self.logs, "cli/" + p.name)
            if logs.is_dir():
                shutil.rmtree(logs)

    def fork(self, task, frozen):
        """Freeze a manual save point without duplicating immutable log/manifest bytes."""
        import os

        origin = self.folder(task)
        target = self.folder(frozen)
        target.mkdir()
        for child in origin.iterdir():
            if child.name.isdigit() and child.is_dir() and not child.is_symlink():
                shutil.copytree(child, target / child.name, copy_function=os.link)
        with self.connect() as c:
            c.execute(
                "INSERT INTO rounds SELECT ?,round,files,review FROM rounds WHERE task_id=?",
                (frozen, task),
            )
            for row in c.execute("SELECT * FROM timeline WHERE task_id=? ORDER BY id", (task,)):
                idx = c.execute(
                    "INSERT INTO timeline VALUES(NULL,?,?,?,?,?,?,?)",
                    (
                        frozen,
                        row["role"],
                        row["stage"],
                        row["round"],
                        row["text"],
                        row["time"],
                        row["raw"],
                    ),
                ).lastrowid
                if row["raw"]:
                    src = self.logpath(task, row["id"])
                    if src.exists():
                        os.link(src, self.logpath(frozen, idx))
