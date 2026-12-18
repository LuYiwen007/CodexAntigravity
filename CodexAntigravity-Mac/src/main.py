"""Finder entry point. Everything displayed is bundled in one in-memory HTML document."""

import fcntl
import logging
import os
import sys
import time
from logging.handlers import RotatingFileHandler

import config
from diff.fs_diff import safe
from orchestrator.state_machine import Machine


def html():
    base = config.RESOURCES / "src/web"
    doc = (base / "index.html").read_text("utf-8")
    css = (base / "app.css").read_text("utf-8")
    js = (base / "app.js").read_text("utf-8")
    return doc.replace('<link rel="stylesheet" href="app.css">', f"<style>{css}</style>").replace(
        '<script src="app.js"></script>', f"<script>{js}</script>"
    )


class Bridge:
    """Only this single method is exposed to JS. Paths never select a backend action."""

    def __init__(self, machine):
        self._machine = machine
        self._window = None

    def call(self, action, payload=None):
        try:
            return {"ok": True, "data": self._dispatch(action, payload or {})}
        except Exception as exc:
            logging.warning("操作失败 %s · %s", action, type(exc).__name__)
            return {"ok": False, "error": str(exc) or "操作未完成"}

    def _dispatch(self, action, p):
        m = self._machine
        if m.closed:
            raise ValueError("应用正在关闭")
        if action == "status":
            return m.status()
        if action == "settled":
            return p["task_id"] == m.task_id and m.state in (
                "DONE",
                "ERROR",
                "STOPPED",
                "PAUSED",
                "MANUAL_REVIEW",
                "QUOTA_WAIT",
            )
        if action == "config":
            return m.cfg
        if action in ("pick", "pick_storage"):
            import webview

            folders = self._window.create_file_dialog(
                webview.FileDialog.FOLDER, allow_multiple=False
            )
            if not folders:
                return False
            if action == "pick_storage":
                return str(folders[0])
            m.select(folders[0])
        elif action == "select":
            m.select(p["path"])
        elif action == "configure":
            m.configure(p["config"])
        elif action == "quota":
            m.refresh_quota()
        elif action == "start":
            m.start(p["prompt"], p.get("mode"))
        elif action == "open_chat":
            m.open_chat(p.get("task_id", ""))
        elif action == "chats":
            return m.db.chats(m.check(reading=True), p.get("offset", 0))
        elif action == "retry_review":
            m.retry_review(p["task_id"])
        elif action == "resume":
            m.resume(p.get("prompt", ""), p.get("mode"))
        elif action == "pause":
            m.pause()
        elif action == "stop":
            m.stop()
        elif action == "judge":
            m.judge(p["verdict"], p.get("prompt", ""), p.get("mode"))
        elif action == "save":
            m.manual(p["title"])
        elif action == "restore":
            m.restore(p["name"], p.get("confirm"))
        else:
            valid = {row["name"]: row["task_id"] for row in m.history.list(m.check(reading=True))}
            allowed = {tid for tid in [*valid.values(), m.task_id] if tid}
            allowed.update(m.db.members(m.root, m.task_id))
            if action == "snapshot" and p["name"] in valid:
                return m.history.meta(p["name"])
            if action == "log":
                return m.db.log(p["id"], p.get("offset", 0), allowed)
            task = p.get("task_id")
            if task not in allowed:
                raise ValueError("请选择当前项目内的任务")
            if action == "events":
                return m.db.events(
                    task, p.get("before"), bool(p.get("conversation")) and task == m.task_id
                )
            if action == "rounds":
                return m.db.rounds(task)
            if action == "diff":
                return m.db.diff(task, p["round"], p["path"])
            raise ValueError("不支持的操作")
        return True


def main():
    os.umask(0o077)
    data = config.init_data()
    lock = safe(data, "instance.lock").open("a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return

    def configure_logs(folder):
        logging.basicConfig(
            force=True,
            handlers=[
                RotatingFileHandler(
                    safe(folder, "application.log"),
                    maxBytes=512000,
                    backupCount=2,
                    encoding="utf-8",
                )
            ],
            level=logging.INFO,
            format="%(asctime)s %(levelname)s %(message)s",
        )

    import webview

    os.environ["PATH"] = config.system_path(data)
    try:
        engine = Machine(data)
        engine.on_logs = configure_logs
        if engine.locations:
            configure_logs(engine.locations["logs"])
        api = Bridge(engine)
        window = webview.create_window(
            "Codex × Antigravity 协作编排器",
            html=html(),
            js_api=api,
            width=1240,
            height=820,
            min_size=(1000, 680),
            background_color="#101216",
        )
        api._window = window

        def shutdown():
            engine.stop(closing=True)
            logging.info("任务已停止，窗口关闭")

        window.events.closing += shutdown

        def ready():
            logging.info("WKWebView 已载入")

        window.events.loaded += ready

        def verify_window():
            # Optional launch diagnostics do not select a project or start providers.
            try:
                for _ in range(25):
                    time.sleep(0.4)
                    state = window.evaluate_js("""[document.querySelectorAll('#providers .provider').length,
                        document.querySelector('#history').innerText.length,
                        document.body.scrollWidth<=innerWidth,
                        document.getElementById('toast').innerText,
                        [...document.querySelectorAll('.effort')].map(el=>el.options.length),
                        [...document.querySelectorAll('.quota .used')].map(el=>el.innerText.includes('%'))]""")
                    if state and state[1]:
                        break
                logging.info("窗口自测 %r", state)
                time.sleep(6)
            except Exception:
                logging.exception("窗口自测失败")
            finally:
                window.destroy()

        try:
            webview.start(
                verify_window if "--window-check" in sys.argv else None,
                gui="cocoa",
                private_mode=True,
                http_server=False,
                debug=False,
            )
        finally:
            engine.stop(closing=True)
            logging.info("进程退出，工作线程已回收")
    except Exception:
        logging.exception("应用初始化失败")
        from AppKit import NSAlert

        alert = NSAlert.alloc().init()
        alert.setMessageText_("编排器未能启动")
        alert.setInformativeText_(f"请检查存储目录及配置文件。\n{data}/providers.yaml")
        alert.runModal()


if __name__ == "__main__":
    main()
