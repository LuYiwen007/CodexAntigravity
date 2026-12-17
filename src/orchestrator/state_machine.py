"""One checkpointed workflow per app, no background triggers or automatic retries."""
from __future__ import annotations

import copy
import json
import logging
import os
from pathlib import Path
import threading
import time
import uuid

from adapters.antigravity_adapter import Antigravity
from adapters.base import QuotaError
from adapters.codex_adapter import Codex
from config import PROVIDERS, Settings, locate, update_catalog
from quota.account import fetch
from diff.fs_diff import capture, changes, check_cancel, tree_summary, unified, validate_root
from orchestrator.prompts import compose, review
from quota.tracker import Tracker
from snapshots.manager import SnapshotManager, StaleReview
from storage.db import DB

PARKED = {"PAUSED", "MANUAL", "ERROR", "QUOTA_WAIT"}
TERMINAL = {"IDLE", "DONE", "STOPPED"}
PLAN, CODE, REVIEW = "AG_PLANNING", "CODEX_CODING", "AG_REVIEWING"
REVISE, CHECK = "CODEX_REVISING", "CODEX_SELF_CHECK"


class Machine:
    def __init__(self, data, adapters=None):
        self.data = validate_root(data)
        self.settings = Settings(data)
        self.tracker = Tracker(data / "quota.sqlite")
        self.db = DB(data)
        self.history = SnapshotManager(data / "history")
        self.adapters = adapters or {"codex": Codex(data, self.tracker), "agy": Antigravity(data, self.tracker)}
        self.lock = threading.RLock()
        self.live = adapters is None
        self.sync_thread = None
        self.sync_cancel = threading.Event()
        self.sync_errors = {}
        self.catalog_rev = 0
        self.last_attempt = 0
        self.closing = False
        self.cancel = threading.Event()
        self.worker = None
        self.rev = 0
        self.root = None
        self._reset()
        self._locate()
        self._prune()

    def _reset(self):
        self.phase, self.step = "IDLE", PLAN
        self.pending = self.active = False
        self.provider = self.error = self.task_id = ""
        self.plan = self.prompt = self.report = self.feedback = self.extra = ""
        self.round = 0
        self.reviews, self.files = [], []
        self.base_ready = False
        self.config = copy.deepcopy(self.settings.config)
        self.retry_job = None

    def _locate(self):
        self.paths = {p: locate(p, self.settings.config[p]["path"], self.data.parent) for p in PROVIDERS}
        # A Store update replaces the whole versioned directory.
        old = self.settings.config["codex"]["path"]
        if not self.paths["codex"] and r"\windowsapps\openai.codex_" in old.lower():
            self.paths["codex"] = locate("codex", base=self.data.parent)

    def _sync_one(self, p, cancel, catalog):
        with self.lock:
            selected = self.root
            root = self._target() if selected or not catalog else validate_root(self.data)
            path = self.paths[p]
            model = self.settings.config[p]["model"]
        try:
            result = fetch(p, path, root, self.data, model, cancel, catalog)
            with self.lock:
                check_cancel(cancel)
                if self.root != selected or self.paths[p] != path:
                    return
                if selected:
                    self._target()
                self.tracker.publish(p, result)
                self.sync_errors.pop(p, None)
                if catalog and result["models"] and not self.active:
                    cfg = copy.deepcopy(self.settings.config)
                    update_catalog(p, cfg[p], result["models"], result["default"])
                    if cfg != self.settings.config:
                        self.settings.save(cfg)
                        self.config[p] = copy.deepcopy(cfg[p])
                        self.catalog_rev += 1
        except InterruptedError:
            raise
        except Exception as exc:
            with self.lock:
                check_cancel(cancel)
                reason = str(exc) if isinstance(exc, RuntimeError) else "额度查询超时" if isinstance(exc,TimeoutError) else "额度同步失败"
                self.sync_errors[p] = reason
                if "登录" in reason:
                    self.tracker.forget(p)
                    if not catalog:
                        raise RuntimeError(reason + "，请在设置中登录后继续。") from exc

    def sync_quota(self):
        with self.lock:
            if not self.live or self.closing or self.active:
                return False
            if self.root:
                self._target()
            if self.sync_thread and self.sync_thread.is_alive() and not self.sync_cancel.is_set():
                return False
            self.sync_cancel = flag = threading.Event()
            self.last_attempt = time.time()
            def work():
                try:
                    for p in PROVIDERS:
                        check_cancel(flag)
                        self._sync_one(p, flag, True)
                except InterruptedError:
                    pass
                except Exception:
                    logging.exception("Quota synchronization failed")
            self.sync_thread = threading.Thread(target=work, name="quota", daemon=False)
            self.sync_thread.start()
            return True

    def _prune(self):
        keep = {s["task_id"] for s in self.history.list()}
        self.db.prune(keep | {self.task_id})

    def _target(self):
        if not self.root:
            raise ValueError("请先选择目标项目目录")
        if self.root != validate_root(self.root, self.data.parent):
            raise ValueError("项目路径发生变化，请重新选择")
        if not os.path.samestat(self.identity, self.root.stat()):
            raise ValueError("项目目录已被替换，请终止任务并重新选择")
        return self.root

    def state(self):
        with self.lock:
            if (self.root and self.live and not self.active and self.phase in TERMINAL
                    and time.time() - self.last_attempt >= 300 and not self.closing):
                self.last_attempt = time.time()
                try:
                    self.sync_quota()
                except (ValueError, OSError):
                    self.sync_errors = {p: "请重新选择目录" for p in PROVIDERS}
            return dict(root=str(self.root or ""), phase=self.phase, provider=self.provider,
                        busy=self.active or self.phase in PARKED, paused=self.phase in PARKED,
                        pending=self.pending, error=self.error, manual=self.phase == "MANUAL", retry_job=bool(self.retry_job),
                        round=self.round, task_id=self.task_id, rev=self.rev, paths=self.paths,
                        catalog_rev=self.catalog_rev, sync_errors=self.sync_errors.copy(),
                        syncing=bool(self.sync_thread and self.sync_thread.is_alive() and not self.sync_cancel.is_set()),
                        quota={p: self.tracker.stats(p, self.settings.config[p]["limits"]) for p in PROVIDERS})

    def select(self, root):
        with self.lock:
            self._idle()
            target = validate_root(root, self.data.parent)
            protected = [Path.home()/".gemini", Path.home()/".codex",
                         Path.home()/".antigravity", Path.home()/"AppData/Local/agy"]
            if os.getenv("CODEX_HOME"):
                protected.append(Path(os.environ["CODEX_HOME"]))
            if any(target.is_relative_to(p.resolve()) or p.resolve().is_relative_to(target)
                   for p in protected):
                raise ValueError("项目目录不得覆盖 Codex 或 Antigravity 全局配置")
            if target != self.root or not os.path.samestat(self.identity, target.stat()):
                self.sync_cancel.set()
                self._reset()
                self.root = target
                self.identity = target.stat()
                self.rev += 1
            self.sync_quota()
            return str(self.root)

    def configure(self, config):
        with self.lock:
            if self.active:
                raise ValueError("请等到当前步骤结束后再修改设置")
            # Never let a dialog opened before a live refresh overwrite the discovered tiers.
            config = copy.deepcopy(config)
            changed = []
            for p in PROVIDERS:
                prev = self.settings.config[p]
                for key in ("model_efforts", "default_model"):
                    config[p][key] = prev[key]
                if not config[p]["path"]:
                    config[p]["path"] = locate(p, base=self.data.parent)
                if config[p]["path"] != prev["path"] or (p == "agy" and config[p]["model"] != prev["model"]):
                    changed.append(p)
            cfg = self.settings.save(config)
            self._locate()
            previous = self.config["excludes"]
            self.config = copy.deepcopy(cfg)
            if self.phase in PARKED:
                self.config["excludes"] = previous
            if changed:
                self.sync_cancel.set()
                for p in changed:
                    self.tracker.forget(p)
                    self.sync_errors.pop(p, None)
                if self.root:
                    self.sync_quota()
            self.rev += 1
            return cfg

    def _idle(self):
        if self.active or self.phase not in TERMINAL:
            raise ValueError("请先结束当前任务")

    def _message(self, role, body, raw="", phase=None):
        self.db.add(self.task_id, role, phase or self.phase, self.round, body, raw)
        self.rev += 1

    def _launch(self, job=None):
        self.sync_cancel.set()
        self.cancel.clear()
        self.active = True
        self.error = ""
        self.pending = False
        self.retry_job = job
        self.phase = job[0] if job else self.step
        self.worker = threading.Thread(target=self._run, args=(job,), daemon=False, name="workflow")
        self.worker.start()

    def start(self, prompt):
        with self.lock:
            self._idle()
            self._target()
            prompt = prompt.strip()
            if not 1 <= len(prompt) <= 16000:
                raise ValueError("请输入 1 至 16000 字的任务说明")
            self._reset()
            self.task_id = self.db.new()
            self.prompt = prompt
            self.round = 1
            self._message("user", prompt)
            self._launch()

    def append(self, prompt):
        with self.lock:
            if self.phase == "DONE" and not self.active:
                prior = (self.prompt + "\n" + self.plan + "\n" + self.report)[:8000]
                return self.start("追加要求：" + prompt.strip() + "\n上次任务背景：\n" + prior)
            if self.phase not in PARKED or self.active or self.retry_job or not prompt.strip():
                raise ValueError("请在任务暂停或完成后追加指令")
            if len(self.prompt) + len(prompt) > 23000:
                raise ValueError("追加指令过长，请启动新任务")
            self.prompt += "\n追加要求：" + prompt.strip()
            self._message("user", prompt.strip())
            if self.step in (REVIEW, CHECK, "SAVING"):
                self.feedback = "请先落实追加要求：" + prompt
                if self.step == "SAVING":
                    self.round += 1
                self.step = REVISE
            self._launch()

    def pause(self):
        with self.lock:
            if not self.active or self.phase not in (PLAN, CODE, REVIEW, REVISE, CHECK):
                raise ValueError("当前没有可暂停的步骤")
            self.pending = True

    def resume(self):
        with self.lock:
            if self.active or self.phase not in ("ERROR", "QUOTA_WAIT", "PAUSED"):
                raise ValueError("当前没有可继续的任务")
            if self.phase == "QUOTA_WAIT" and self.provider:
                self.tracker.clear(self.provider)
            self._launch(self.retry_job)

    def judge(self, verdict):
        with self.lock:
            if self.active or self.phase != "MANUAL" or verdict not in ("APPROVED", "REVISE"):
                raise ValueError("当前不能人工判定")
            self._message("user", "人工判定 · " + verdict)
            self._decision(dict(verdict=verdict, summary="人工判定。原审查内容：" + self.feedback, issues=[]))
            self._launch()

    def stop(self):
        with self.lock:
            if self.active and self.phase == "RESTORING":
                raise ValueError("正在恢复，为保证文件一致性请等待恢复完成")
            self.cancel.set()
            self.sync_cancel.set()
            self.pending = False
            self.phase = "STOPPING" if self.active else "STOPPED"
            self.error = ""
            for cli in self.adapters.values():
                cli.process.kill()
            if not self.active:
                self.provider = ""

    def close(self):
        with self.lock:
            self.closing = True
            self.sync_cancel.set()
            reader = self.sync_thread
            if self.phase != "RESTORING":
                self.stop()
            worker = self.worker
        if worker and worker.is_alive():
            worker.join()
        if reader and reader.is_alive():
            reader.join()

    def snapshot(self, title=""):
        with self.lock:
            self._target()
            if self.active or self.phase not in TERMINAL | {"PAUSED"}:
                raise ValueError("请先暂停至检查点")
            self._launch(("SAVING", title.strip() or "手动快照", self.phase))

    def restore(self, name):
        with self.lock:
            self._idle()
            self._target()
            self._launch(("RESTORING", name, self.phase))

    def login(self):
        with self.lock:
            if self.active:
                raise ValueError("当前步骤正在运行")
            root = self._target()
            self._locate()
            if not self.paths["agy"]:
                raise ValueError("请设置 agy 路径")
            self.sync_cancel.set()
            self.active = True
            self.cancel.clear()
        try:
            cli = self.adapters["agy"]
            rc, _ = cli.utility(self.paths["agy"], root, ["login", "--status"], self.cancel, 20)
            if rc:
                rc, _ = cli.utility(self.paths["agy"], root, ["login"], self.cancel, 180)
            if rc:
                raise ValueError("登录未完成，请在默认浏览器中完成授权后重试")
            return "Antigravity 已登录"
        finally:
            with self.lock:
                self.active = False
                if self.cancel.is_set():
                    self.phase = "STOPPED"
                else:
                    self.sync_quota()

    def _save(self, title=""):
        tid = self.db.freeze(self.task_id) if title else self.task_id
        if title:
            self.db.add(tid, "system", "SAVING", self.round, "手动快照 · " + title)
        cfg = self.config
        meta = dict(prompt=self.prompt or title, task_id=tid, title=title, rounds=self.round,
                    reviews=self.reviews, changes=self.files,
                    providers={p: {k: cfg[p][k] for k in ("model", "effort")} for p in PROVIDERS})
        reviewed = None if title else self.db.folder(tid) / str(self.round)
        try:
            name = self.history.save(self._target(), meta, cfg["excludes"], self.cancel, reviewed)
        except StaleReview:
            self.step = REVIEW
            self.round += 1
            raise
        if not title:
            self._message("system", "已通过验收并保存快照 · " + name, phase="DONE")
        self.rev += 1
        self._prune()

    def _run(self, job):
        final, error = "DONE", ""
        try:
            if job:
                phase, arg, previous = job
                if phase == "RESTORING":
                    self.history.restore(arg, self._target(), self.config["excludes"])
                    with self.lock:
                        self._reset()
                        self.active = True
                        self.phase = "RESTORING"
                    self.rev += 1
                    final = "IDLE"
                else:
                    self._save(arg)
                    final = previous
            else:
                self._prune()
                while True:
                    with self.lock:
                        check_cancel(self.cancel)
                        if self.pending:
                            final = "PAUSED"
                            break
                        self.phase = self.step
                        self.provider = ("agy" if self.step.startswith("AG_") else
                                         "codex" if self.step.startswith("CODEX_") else "")
                    if self.step == "SAVING":
                        self._save()
                        break
                    if self.round > self.config["max_rounds"]:
                        raise ValueError("已达审查轮数上限。可在设置调高上限后继续，或终止任务。")
                    if not self._advance():
                        final, error = "MANUAL", "审查结果未通过 JSON 校验，请阅读原文后人工判定。"
                        break
        except QuotaError as exc:
            final, error = "QUOTA_WAIT", str(exc)
        except InterruptedError:
            final = "STOPPED"
        except Exception as exc:
            logging.exception("Workflow failed")
            final, error = "ERROR", str(exc) or type(exc).__name__
        finally:
            with self.lock:
                if self.cancel.is_set() and final not in ("DONE", "IDLE"):
                    final, error = "STOPPED", ""
                if final in TERMINAL:
                    self.provider = ""
                if final != "ERROR":
                    self.retry_job = None
                self.phase, self.error = final, error
                self.active = self.pending = False
                self.rev += 1
                if not job and final == "DONE":
                    self.last_attempt = 0

    def _capture(self, name):
        folder = self.db.folder(self.task_id) / str(name)
        capture(self._target(), folder, self.config["excludes"], self.cancel)
        return folder

    def _refresh(self):
        after = self._capture(self.round)
        self.files = changes(self.db.folder(self.task_id) / "base", after)
        self.db.set_round(self.task_id, self.round, self.files)
        self.rev += 1

    def diff(self, task_id, round, path):
        folder = self.db.folder(task_id)
        return unified(folder / "base", folder / str(int(round)), path)

    def _context(self):
        names = "\n".join(f"{f['status']} {f['path']}" for f in self.files[:400])
        out = f"共 {len(self.files)} 项变更（可显示部分）\n" + names[:8000]
        for f in self.files[:50]:
            check_cancel(self.cancel)
            if len(out) >= 32000:
                break
            out += "\n" + self.diff(self.task_id, self.round, f["path"])[:12000]
        if len(out) > 32000 or len(self.files) > 50:
            out = out[:32000] + "\n上下文已截断，请明确说明尚未验证的范围。"
        return out

    def _advance(self):
        root, step, provider = self._target(), self.step, self.provider
        cfg = self.config[provider]
        if not self.paths[provider]:
            raise ValueError(f"未找到 {provider}，请在设置中指定可执行文件路径后继续")
        cli = self.adapters[provider]
        if self.live:
            synced = self.tracker.stats(provider, cfg["limits"])["synced"]
            if time.time() - synced > 30 or provider in self.sync_errors:
                self._sync_one(provider, self.cancel, False)
        if self.tracker.stats(provider, cfg["limits"])["blocked_until"] > time.time():
            raise QuotaError("额度不足或已达本地上限，请等待重置或在设置中校准。")
        tree = tree_summary(root, self.config["excludes"], self.cancel) if step in (PLAN, REVISE) else ""
        if step == CODE and not self.base_ready:
            self._capture("base")
            self.base_ready = True
        if step in (REVIEW, CHECK):
            self._refresh()
        ctx = self._context() if step in (REVIEW, CHECK) else ""
        prompt = compose(step, self.prompt, self.plan,
                         self.feedback if step == REVISE else self.report, ctx, tree)
        log = self.db.folder(self.task_id) / (uuid.uuid4().hex + ".log")
        check_cancel(self.cancel)
        try:
            answer = cli.run(self.paths[provider], self._target(), cfg, prompt, log, self.cancel)
        except Exception as exc:
            self._message(provider, "已终止" if self.cancel.is_set() else str(exc)[:1600],
                          log.name if log.exists() else "", phase=step)
            raise
        check_cancel(self.cancel)
        self._target()
        raw = log.name if log.exists() else ""
        self._message(provider, answer, raw, phase=step)
        if step == PLAN:
            self.plan = answer
            self.step = CODE
        elif step in (CODE, REVISE, CHECK):
            self.report = answer
            self.step = CHECK if step == REVISE else REVIEW
            self._refresh()
        else:
            self.feedback = answer
            result = review(answer)
            if result is None:
                return False
            self._decision(result)
        return True

    def _decision(self, result):
        self.reviews.append(dict(round=self.round, **{k: result[k] for k in ("verdict", "summary", "issues")}))
        self.db.set_round(self.task_id, self.round, self.files, result["issues"])
        self.rev += 1
        if result["verdict"] == "APPROVED":
            self.step = "SAVING"
        else:
            self.feedback = json.dumps(result, ensure_ascii=False)
            self.round += 1
            self.step = REVISE
