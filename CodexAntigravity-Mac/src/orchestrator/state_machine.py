"""Single-worker checkpoint machine. A suspended job owns no thread or process."""

import json
import os
import stat
import threading
import time
import uuid
from pathlib import Path

import config
from adapters.antigravity_adapter import Antigravity
from adapters.base import Limited, ToolDenied
from adapters.codex_adapter import Codex
from diff import fs_diff as fs
from orchestrator import prompts, routing
from quota.native import Monitor
from quota.tracker import Tracker
from snapshots.manager import Manager
from storage.db import Storage
from storage.paths import defaults, locations

READY = ("IDLE", "STOPPED", "DONE")
WAITING = ("ERROR", "PAUSED", "QUOTA_WAIT")
PLANNING, CODING, REVIEW, REVISING, CHECK = prompts.ACTIONS


class Machine:
    def __init__(self, data, adapters=None):
        self.data = config.init_data(data)
        self.cfg = config.load(data)
        self.tracker = Tracker(data / "quota.sqlite")
        for p in config.PROVIDERS:
            self.tracker.calibrate(p, self.cfg[p]["limits"])
        self.monitor = Monitor(data, self.tracker) if adapters is None else None
        self.cfg.setdefault("storage", defaults(self.data))
        if not isinstance(self.cfg["storage"], dict):
            self.cfg["storage"] = {k: "" for k in defaults(self.data)}
        self.history = self.db = self.locations = None
        self.path_error = ""
        self.mode = "auto"
        self.review_available = self.check_retry = False
        self.on_logs = None
        self.next_prune = 0
        self.adapters = adapters or {
            "codex": Codex(data, self.tracker),
            "agy": Antigravity(data, self.tracker),
        }
        self.lock = threading.RLock()
        self.worker = None
        self.cancel = threading.Event()
        self.pause_requested = self.closed = False
        self.root = self.identity = self.retry_at = None
        self.task_id = self.provider = self.message = ""
        self.state = "IDLE"
        self.round = self.revision = 0
        try:
            self._attach(locations(self.data, self.cfg["storage"]))
        except (OSError, ValueError) as e:
            self.path_error = str(e)

    def _attach(self, paths):
        history = Manager(self.data, paths["history"])
        db = Storage(paths["chat"], paths["logs"])
        self.db, self.history, self.locations = db, history, paths
        self.path_error = ""
        if self.on_logs:
            self.on_logs(paths["logs"])
        self.prune()

    def _storage(self):
        paths = locations(self.data, self.cfg["storage"], self.root)
        if self.locations is None:
            self._attach(paths)
        elif paths != self.locations:
            raise ValueError("存储位置发生变化，请重新指定记录目录")
        self.path_error = ""

    def prune(self, *_):
        keep = {s["task_id"] for s in self.history.list()}
        active = self.task_id if self.state not in READY else ""
        self.db.prune(keep, active)
        self.next_prune = time.monotonic() + 3600
        if self.task_id and not active and not self.db.members(self.root, self.task_id):
            self._open("")

    def require(self, states):
        if self.closed or self.state not in states:
            raise ValueError("当前状态不支持此操作")

    def check(self, reading=False):
        if not reading:
            fs.checkpoint(self.cancel.is_set)
        self._storage()
        if not self.root:
            raise ValueError("请先选择目标项目")
        path = fs.validate_root(self.root, self.data)
        if path != self.root or not os.path.samestat(self.identity, path.stat()):
            raise ValueError("项目目录已被替换，请重新选择")
        return path

    def status(self):
        with self.lock:
            cfg, root = self.cfg, self.root
            try:
                self._storage()
                if time.monotonic() >= self.next_prune and self.state in READY:
                    self.prune()
            except (ValueError, OSError) as exc:
                self.path_error = str(exc)
            data = dict(
                root=str(root or ""),
                mode=self.mode,
                path_error=self.path_error,
                defaults=defaults(self.data),
                projects=[],
                chats=[],
                history=[],
                task_id=self.task_id,
                provider=self.provider,
                state=self.state,
                round=self.round,
                message=self.message,
                revision=self.revision,
                pause_requested=self.pause_requested,
                retry_at=self.retry_at,
                review_available=self.review_available,
            )
        data["paths"] = {
            p: config.executable(p, cfg[p], config.system_path(self.data)) for p in config.PROVIDERS
        }
        data["quota"] = {p: self.tracker.status(p, cfg[p]["limits"]) for p in config.PROVIDERS}
        data["levels"] = config.catalog(self.data)
        if self.monitor:
            data["sync"] = self.monitor.view(cfg, data["quota"])
            with self.lock:
                if (
                    root
                    and not self.path_error
                    and cfg is self.cfg
                    and root == self.root
                    and not self.closed
                    and root.is_dir()
                    and os.path.samestat(self.identity, root.stat())
                ):
                    self.monitor.refresh(root, cfg)
        else:
            data["sync"] = {}
        with self.lock:
            if not self.path_error and self.db:
                data["projects"] = self.db.projects()
                if root and root == self.root:
                    data["history"] = [s for s in self.history.list() if s["root"] == str(root)]
                    data["chats"] = self.db.chats(root)
        data["alerts"] = []
        for name, windows in data["quota"].items():
            for period, quota in windows.items():
                if quota.get("used") == 100:
                    source = quota["source"]
                    if source == "官方":
                        source = "本机账号" if cfg[name]["quota_account"] == "local" else "任务账号"
                        if not root or data["sync"].get(name, {}).get("error"):
                            source += "缓存"
                    data["alerts"].append(
                        dict(provider=name, period=period, source=source, reset=quota["reset"])
                    )

        return data

    def refresh_quota(self):
        with self.lock:
            if self.closed or not self.monitor:
                return
            self.monitor.refresh(self.check(reading=True), self.cfg, True)

    def configure(self, cfg):
        with self.lock:
            self.require(READY + WAITING)
            if self.state in WAITING and cfg["excludes"] != self.cfg["excludes"]:
                raise ValueError("请结束当前任务后再更改排除列表")
            changed = any(
                Monitor.key(p, self.cfg[p]) != Monitor.key(p, cfg[p]) for p in config.PROVIDERS
            )
            config.validate(cfg, config.catalog(self.data))
            values = cfg.setdefault("storage", defaults(self.data))
            relocate = values != self.cfg["storage"] or bool(self.path_error)
            if relocate:
                if self.state not in READY:
                    raise ValueError("请先终止当前任务，再更改存储位置")
                paths = locations(
                    self.data,
                    values,
                    self.root,
                    setup=True,
                    previous=None if self.path_error else self.locations,
                )
                cfg["storage"] = {kind: str(path) for kind, path in paths.items()}
                self._open("")
                self._attach(paths)
            else:
                self._storage()
            config.save(self.data, cfg)
            if changed and self.monitor:
                self.monitor.close()
                self.monitor.due = 0
            self.cfg = cfg
            for p in config.PROVIDERS:
                self.tracker.calibrate(p, cfg[p]["limits"])
            if relocate and self.root:
                self._latest()
            if self.state == "QUOTA_WAIT":
                self.retry_at = self.tracker.blocked_until(
                    self.provider, cfg[self.provider]["limits"]
                )

    def select(self, path):
        with self.lock:
            self.require(READY)
            self._storage()
            root = fs.validate_root(Path(path), self.data)
            locations(self.data, self.cfg["storage"], root)
            if self.monitor:
                self.monitor.close()
                self.monitor.due = 0
            self.root, self.identity = root, root.stat()
            self.cancel.clear()
            self._latest()

    def _latest(self):
        self._open(self.db.focus(self.root))

    def open_chat(self, task=""):
        with self.lock:
            self.require(READY)
            self.check(reading=True)
            self._open(task)
            if task:
                self.db.focus(self.root, task)

    def _open(self, task):
        row = self.db.session(self.root, task) if task else None
        self.review_available = bool(task and self.db.pending_review(task))
        self.check_retry = False
        self.task_id = task
        self.mode = row["mode"] if row else "auto"
        self.message = self.provider = self.prompt = ""
        self.models = []
        self.round = 0
        self.retry_at = None
        self.pause_requested = False
        self.state = "IDLE"
        if row:
            self.prompt = row["title"]
            self.round = self.db.last_round(task)
            self.folder = self.db.folder(task)
            self.baseline = self.folder / "0"
        self.revision += 1

    def _recent(self):
        if not self.task_id:
            return ""
        events = self.db.events(self.task_id, conversation=True)
        # Avoid forwarding raw logs, system notices or material from other threads.
        return "\n".join(
            e["role"] + " · " + e["text"][:1800] for e in events[-10:] if e["role"] != "system"
        )[-9000:]

    def _event(self, role, text, raw=False):
        idx = self.db.event(self.task_id, role, self.state, self.round, text, raw)
        self.revision += 1
        return idx

    def _spawn(self):
        self.cancel.clear()
        self.pause_requested = False
        self.message = ""
        self.retry_at = None
        self.state = self.stage
        self.provider = self._provider()
        self.worker = threading.Thread(target=self._drive, name="orchestrator")
        self.worker.start()

    def _provider(self):
        if self.stage == "SAVING":
            return ""
        return "agy" if self.stage.startswith("AG_") else "codex"

    def start(self, prompt, mode=None):
        with self.lock:
            self.require(READY)
            self.cancel.clear()
            self.check()
            if not prompt.strip() or len(prompt) > 32000:
                raise ValueError("任务需为 1–32000 字")
            config.validate(self.cfg, config.catalog(self.data))
            choice = routing.resolve(prompt, self.mode if mode is None else mode)
            if self.monitor:
                required = config.PROVIDERS if choice == "auto" else [choice]
                for name in required:
                    if not config.executable(name, self.cfg[name], config.system_path(self.data)):
                        raise ValueError(f"请先在设置中指定 {name} 可执行文件的位置")
            self.review_available = self.check_retry = False
            self.mode = choice
            previous = self.task_id
            self.recent = self._recent()
            self.prompt = prompt.strip()
            self.plan = self.feedback = self.report = ""
            self.models = []
            self.round = 1
            self.task_id = uuid.uuid4().hex
            self.folder = self.db.folder(self.task_id)
            self.folder.mkdir()
            self.baseline = self.folder / "0"
            self.db.begin(self.task_id, self.root, self.prompt, self.mode, previous)
            self.stage = routing.SOLO.get(self.mode, PLANNING)
            self._event("user", self.prompt)
            self._spawn()

    def pause(self):
        with self.lock:
            self.require((*prompts.ACTIONS, *routing.SOLO.values()))
            self.pause_requested = True

    def _redirect(self, prompt, mode=None):
        target = routing.resolve(prompt, mode or self.mode)
        if self.mode != "auto" and target == "auto":
            raise ValueError("单独执行不能进入协作循环，请新建对话")
        if target == self.mode:
            return False
        self.review_available = self.check_retry = False
        self.mode = target
        self.stage = routing.SOLO[target]
        self.round = self.db.last_round(self.task_id) + 1
        with self.db.connect() as con:
            con.execute("UPDATE sessions SET mode=? WHERE task_id=?", (target, self.task_id))
        self.provider = target
        return True

    def resume(self, prompt="", mode=None):
        with self.lock:
            self.require(WAITING)
            self.check(reading=True)
            if len(self.prompt) + len(prompt) > 48000:
                raise ValueError("追加指令过长")
            redirected = self._redirect(prompt, mode)
            if self.state == "QUOTA_WAIT" and not redirected:
                retry = self.tracker.blocked_until(self.provider, self.cfg[self.provider]["limits"])
                if retry:
                    self.retry_at = retry
                    raise ValueError("仍处于限额等待期，请先核对配额")
            if prompt.strip():
                self.prompt += "\n追加要求：" + prompt.strip()
                self._event("user", prompt)
                if self.stage == "SAVING":
                    self.stage = REVIEW
            self._spawn()

    def judge(self, verdict, prompt="", mode=None):
        with self.lock:
            self.require(("MANUAL_REVIEW",))
            if verdict not in ("APPROVED", "REVISE"):
                raise ValueError("判定无效")
            if self._redirect(prompt, mode):
                self.prompt += "\n追加要求：" + prompt.strip()
                self._event("user", prompt or "仅 " + routing.LABEL[self.mode])
                self._spawn()
                return
            value = dict(
                verdict=verdict,
                summary=prompt.strip() or "人工判定 " + verdict,
                issues=[],
                manual=True,
            )
            self._event("user", verdict + " · " + value["summary"])
            self.review_available = False
            self._verdict(value)
            self._spawn()

    def stop(self, closing=False):
        with self.lock:
            if closing:
                self.closed = True
            self.cancel.set()
            worker = self.worker
            if self.state in WAITING + ("MANUAL_REVIEW",):
                self.review_available = False
                self.state = "STOPPED"
                self.pause_requested = False
                self.message = "任务已终止。已写入的修改保留在项目中。"
        if self.monitor:
            self.monitor.close()
        if worker and worker is not threading.current_thread():
            worker.join()

    def retry_review(self, task):
        """Explicit action only. No planning or writing while recovering an interrupted review."""
        with self.lock:
            self.require(("IDLE", "MANUAL_REVIEW"))
            self.check(reading=True)
            if (
                not self.review_available
                or self.mode != "auto"
                or not task
                or task != self.task_id
                or not self.db.pending_review(task)
            ):
                raise ValueError("当前对话没有可恢复的审查")
            self.db.session(self.root, task)
            if self.state == "IDLE":
                self.prompt, self.plan, self.report = self.db.review_material(task)
                self.recent = ""
                previous = [r for r in self.db.reviews(task) if r["round"] < self.round]
                self.feedback = json.dumps(previous[-1], ensure_ascii=False) if previous else ""
            if not self.round or not fs.safe(self.baseline, fs.MANIFEST).is_file():
                raise ValueError("缺少原始文件基线，无法恢复审查")
            self.stage = REVIEW
            self.review_available = False
            self.check_retry = True
            self._spawn()

    def _verify_retry(self):
        import tempfile

        # Do not quietly replace the failed review's evidence with later edits.
        with tempfile.TemporaryDirectory(dir=self.folder) as scratch:
            fs.capture(self.check(), Path(scratch), self.cfg["excludes"], self.cancel.is_set)
            if fs.changes(fs.safe(self.folder, str(self.round)), Path(scratch)):
                raise ValueError(
                    "文件在上次审查后已变化，已停止重试。请点「终止」，核对变更后再新建任务。"
                )
        self.check_retry = False

    def _context(self):
        _, files = self.db.latest(self.task_id)
        listing = "\n".join(f"{f['status']} {f['path']}" for f in files[:300])
        listing = listing[:12000]
        text = f"累计变更 {len(files)} 个文件\n" + listing + "\n"
        if self.stage == REVIEW:
            tree, notes = fs.evidence(
                self.folder / str(self.round), [f["path"] for f in files[:40]]
            )
            text = tree + "\n" + text
        else:
            notes = {}
        shown = 0
        for f in files[:40]:
            self.check()
            path = f["path"]
            patch = self.db.diff(self.task_id, self.round, path)
            if len(patch) > 9000:
                patch = patch[:9000] + "\n（此文件的差异已截断）"
            chunk = f"\n{path}  {notes.get(path, '')}\n{patch}\n"
            left = 36000 - len(text)
            if len(chunk) > left:
                text += chunk[: max(left, 0)] + "\n（差异达到长度上限）"
                break
            text += chunk
            shown += 1
        if shown < len(files):
            text += f"\n还有 {len(files) - shown} 个文件的差异未完整列出。"
        return text

    def _manual_review(self, verdict, text, message):
        self.feedback = text
        self.db.review(self.task_id, self.round, dict(verdict=verdict, summary=text, issues=[]))
        with self.lock:
            self.state = "MANUAL_REVIEW"
            self.message = message
            self.review_available = True
            self.pause_requested = False
            self.revision += 1
        return True

    def _capture(self):
        target = self.folder / str(self.round)
        fs.capture(self.check(), target, self.cfg["excludes"], self.cancel.is_set)
        files = fs.changes(self.baseline, target)
        self.db.record(self.task_id, self.round, files)
        self.revision += 1

    def _invoke(self, prompt):
        provider = self.provider
        if self.mode != "auto" and self.mode != provider:
            raise ValueError("本任务只允许 " + routing.LABEL[self.mode] + " 执行")
        cfg = dict(self.cfg[provider], _solo=self.mode != "auto", _stage=self.stage)
        until = self.tracker.blocked_until(provider, cfg["limits"])
        if until:
            raise Limited(until)
        if provider == "codex" or self.mode != "auto":
            for path, info in fs.entries(self.check(), self.cfg["excludes"], self.cancel.is_set):
                if stat.S_ISREG(info.st_mode) and info.st_nlink > 1:
                    raise ValueError(f"项目存在多重硬链接，请隔离后再继续：{path}")
        idx = self._event(provider, "正在执行…", True)
        try:
            response = self.adapters[provider].run(
                self.check(), cfg, prompt, self.db.logpath(self.task_id, idx), self.cancel.is_set
            )
            self.check()
            self.models.append(
                dict(
                    stage=self.stage,
                    round=self.round,
                    provider=provider,
                    model=cfg["model"],
                    effort=cfg["effort"],
                )
            )
            self.db.finish(idx, response)
            return response
        except Exception as exc:
            self.db.finish(idx, str(exc) or "操作已终止")
            raise
        finally:
            self.revision += 1

    def _verdict(self, value):
        self.db.review(self.task_id, self.round, value)
        self.revision += 1
        if value["verdict"] == "APPROVED":
            self.stage = "SAVING"
        else:
            self.feedback = json.dumps(value, ensure_ascii=False)
            self.stage = REVISING

    def _step(self):
        root = self.check()
        stage = self.stage
        if stage in routing.SOLO.values():
            if not (self.baseline / fs.MANIFEST).exists():
                fs.capture(root, self.baseline, self.cfg["excludes"], self.cancel.is_set)
            self.report = self._invoke(
                prompts.make(stage, self.prompt, 近期对话=self.recent, 已完成的工作=self.report)
            )
            self._capture()
            with self.lock:
                self.state = "DONE"
                self.pause_requested = False
                self.revision += 1
            return True
        if stage == PLANNING:
            self.plan = self._invoke(
                prompts.make(
                    stage,
                    self.prompt,
                    近期对话=self.recent,
                    目录=fs.summary(root, self.cfg["excludes"]),
                )
            )
            self.stage = CODING
            return
        if stage == CODING and not (self.baseline / fs.MANIFEST).exists():
            fs.capture(root, self.baseline, self.cfg["excludes"], self.cancel.is_set)
        if stage == REVISING:
            reviewed = len(self.db.reviews(self.task_id))
            if reviewed >= self.cfg["max_rounds"]:
                raise ValueError("已到最大审查轮次。可提高设置中的上限后继续，或终止。")
            self.round = reviewed + 1
        if stage == REVIEW:
            if self.check_retry:
                self._verify_retry()
            else:
                self._capture()
        context = self._context() if stage in (CHECK, REVIEW) else ""
        args = prompts.make(
            stage,
            self.prompt,
            近期对话=self.recent,
            设计=self.plan,
            上次审查=self.feedback,
            最新报告=self.report,
            差异=context,
        )
        try:
            text = self._invoke(args)
        except ToolDenied as exc:
            if stage != REVIEW:
                raise
            return self._manual_review(
                "DENIED", str(exc), "审查工具请求被拒绝。可从审查继续，或查看文件变更后人工判定。"
            )
        if stage == REVIEW:
            value = prompts.review(text)
            if value is None:
                return self._manual_review(
                    "UNPARSED", text, "审查格式无效，可重试或查看原文后人工判定。"
                )
            self._verdict(value)
        else:
            self.report = text
            self._capture()
            self.stage = CHECK if stage == REVISING else REVIEW

    def _drive(self):
        try:
            while True:
                with self.lock:
                    self.check()
                    if self.pause_requested:
                        self.state = "PAUSED"
                        self.message = "已到达检查点，可以追加指令。"
                        self.pause_requested = False
                        return
                    self.state, self.provider = self.stage, self._provider()
                if self.stage == "SAVING":
                    name = self._save(self.prompt, False)
                    with self.lock:
                        self.state = "DONE"
                        if self.monitor:
                            self.monitor.due = 0
                        self._event("system", "审查通过，已保存快照 " + name)
                        self.revision += 1
                    return
                if self._step():
                    return
        except Exception as exc:
            with self.lock:
                self.pause_requested = False
                if self.cancel.is_set():
                    self.state = "STOPPED"
                    self.message = "任务已终止。已写入的修改保留在项目中。"
                elif isinstance(exc, Limited):
                    self.state = "QUOTA_WAIT"
                    self.retry_at = exc.until
                    reason = "请求过于频繁，已触发限流" if exc.rate_only else "额度已用完"
                    self.message = (
                        f"{routing.LABEL[self.provider]} {reason}。请核对任务账号后继续。"
                    )
                    self._event("system", self.message)
                else:
                    self.state = "ERROR"
                    self.message = str(exc) or type(exc).__name__
                self.revision += 1

    def _save(self, title, manual):
        task = self.task_id
        if manual:
            task = uuid.uuid4().hex
            if self.task_id:
                self.db.fork(self.task_id, task)
            else:
                self.db.folder(task).mkdir()
                self.db.event(task, "user", "SAVING", 0, title)
        last, files = self.db.latest(task)
        profiles = {p: {k: self.cfg[p][k] for k in ("model", "effort")} for p in config.PROVIDERS}
        payload = dict(
            task_id=task,
            prompt=self.prompt if self.task_id else title,
            providers=profiles,
            invocations=self.models if self.task_id else [],
            rounds=self.round,
            reviews=self.db.reviews(task) if task else [],
            changes=files,
            manual=manual,
        )

        def verify(temp):
            if manual:
                # Capture the exact saved bytes. Keep model-reviewed rounds immutable.
                folder = self.db.folder(task)
                before = folder / "0"
                previous = self.history.list(self.root)
                if not before.is_dir() and previous:
                    prior = fs.safe(self.history.history, previous[0]["name"] + "/project")
                    fs.capture(prior, before, self.cfg["excludes"], self.cancel.is_set)
                if before.is_dir():
                    current = folder / str(last + 1)
                    fs.capture(temp / "project", current, self.cfg["excludes"], self.cancel.is_set)
                    payload["changes"] = fs.changes(before, current)
                    if not last or fs.changes(folder / str(last), current):
                        self.db.record(task, last + 1, payload["changes"])
                        self.db.event(
                            task,
                            "system",
                            "SAVING",
                            last + 1,
                            "手动保存时的项目状态，未经过新一轮审查。",
                        )
                    else:
                        import shutil

                        shutil.rmtree(current)
                return
            # A full snapshot also tracks directories. Compare only file entries.
            from contextlib import closing

            with closing(fs.manifest(self.folder / str(self.round))) as db:
                db.execute("ATTACH DATABASE ? AS actual", (fs.manifest_uri(temp),))
                for a, b in (("main", "actual"), ("actual", "main")):
                    if db.execute(f"""SELECT path,sha256,mode FROM {a}.files WHERE sha256 IS NOT NULL
                                    EXCEPT SELECT path,sha256,mode FROM {b}.files WHERE sha256 IS NOT NULL
                                    LIMIT 1""").fetchone():
                        self.stage = REVIEW
                        raise ValueError("审查后文件发生变化。点击继续重新审查。")

        return self.history.save(
            self.check(),
            title,
            payload,
            self.cfg["excludes"],
            self.prune,
            self.cancel.is_set,
            verify=verify,
        )

    def manual(self, title):
        with self.lock:
            self.require(READY + WAITING)
            self.cancel.clear()
            old = self.state
            self.state = "SAVING"
            self.worker = threading.current_thread()
        try:
            return self._save(title or "手动快照", True)
        finally:
            with self.lock:
                self.state = old
                self.worker = None
                self.revision += 1

    def restore(self, name, confirm):
        with self.lock:
            self.require(READY)
            if confirm is not True:
                raise ValueError("恢复前必须再次确认")
            self.cancel.clear()
            self.worker = threading.current_thread()
            old, self.state = self.state, "SAVING"
        try:
            self.history.restore(self.check(), name, self.cfg["excludes"], self.cancel.is_set)
            self.check()
            self._open("")
            old = "IDLE"
        finally:
            with self.lock:
                self.state = old
                self.worker = None
                self.revision += 1
