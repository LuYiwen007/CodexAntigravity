"""Codex × Antigravity · Windows entry point. Only static assets go over loopback."""
import ctypes
import logging
import os
import secrets
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from config import BASE, BUNDLE, DATA
from diff.fs_diff import validate_root
from orchestrator.state_machine import Machine

TITLE = "Codex × Antigravity 协作编排器"


def has_runtime():
    import winreg
    for scope in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in (winreg.KEY_WOW64_32KEY, winreg.KEY_WOW64_64KEY):
            try:
                key = r"SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
                with winreg.OpenKey(scope, key, 0, winreg.KEY_READ | view) as h:
                    if int(winreg.QueryValueEx(h, "pv")[0].split(".")[0]) >= 86:
                        return True
            except (OSError, ValueError):
                continue
    return False


def serve():
    token = "/" + secrets.token_urlsafe(24) + "/"
    assets = {token + name: (BUNDLE / "src/web" / name, mime) for name, mime in
              (("index.html", "text/html"), ("app.js", "text/javascript"), ("style.css", "text/css"))}

    class Static(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.headers.get("Host") != self.server.host or self.path not in assets:
                self.send_error(404)
                return
            path, mime = assets[self.path]
            data = path.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", mime + "; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    class Loopback(HTTPServer):
        allow_reuse_address = False

        def get_request(self):
            conn, addr = super().get_request()
            conn.settimeout(2)
            return conn, addr

        def handle_error(self, request, client_address):
            logging.exception("Static resource error")

    server = Loopback(("127.0.0.1", 0), Static)
    server.host = "127.0.0.1:" + str(server.server_port)
    threading.Thread(target=server.serve_forever, daemon=True, name="static").start()
    return server, "http://" + server.host + token + "index.html"


class Bridge:
    def __init__(self, machine, origin=None):
        self._m = machine
        self._origin = origin
        self._window = None
        self._ready = False

    def call(self, method, args=None):
        try:
            if self._origin and str(self._window.get_current_url()) != self._origin:
                raise PermissionError("已拒绝非工作台页面的请求")
            m = self._m
            commands = {key: getattr(m, key) for key in (
                "state", "select", "configure", "start", "pause", "stop", "resume", "judge",
                "append", "snapshot", "restore", "login", "diff", "sync_quota", "storage",
                "save_storage", "open_chat", "new_chat")}
            commands.update(config=lambda: m.settings.config)
            if m.db and not m.storage_error:
                commands.update(history=m.history.list, changes=m.db.changes, raw=m.db.raw,
                                timeline=m.db.timeline, chats=m.db.chats)
            if method in ("folder", "file", "storage_folder"):
                import webview
                if method == "storage_folder":
                    result = self._window.create_file_dialog(webview.FileDialog.FOLDER)
                    data = str(result[0]) if result else ""
                elif method == "folder":
                    result = self._window.create_file_dialog(webview.FileDialog.FOLDER)
                    data = m.select(result[0]) if result else str(m.root or "")
                else:
                    result = self._window.create_file_dialog(
                        webview.FileDialog.OPEN, file_types=("CLI (*.exe;*.cmd;*.bat)",))
                    data = str(result[0]) if result else ""
            elif method in commands:
                data = commands[method](**(args or {}))
                if method == "state" and not self._ready:
                    self._ready = True
                    logging.info("UI ready. CLI paths: %s", m.paths)
            else:
                raise ValueError("未知操作")
            return dict(ok=True, data=True if data is None else data)
        except Exception as exc:
            logging.warning("UI action failed: %s: %s", method, exc)
            return dict(ok=False, error=str(exc) or type(exc).__name__)


def main():
    if not str(BASE).strip() or not BASE.is_absolute():
        raise OSError(
            "尚未配置运行根目录 BASE_DIR。\n"
            "请先编辑 src/config.py 中的 BASE_DIR（或设置环境变量 CODEX_AGY_BASE）为本机绝对路径，"
            "例如 D:\\CodexAntigravityOrchestrator。"
        )
    drive_root = Path(BASE.drive + "/") if BASE.drive else BASE.anchor
    if not Path(drive_root).is_dir():
        raise OSError(f"未检测到目标磁盘 {BASE.drive}，请检查 BASE_DIR 配置：{BASE}")
    BASE.mkdir(parents=True, exist_ok=True)
    validate_root(BASE)
    DATA.mkdir(exist_ok=True)
    validate_root(DATA)
    for folder in ("webview", "temp"):
        path = DATA / folder
        path.mkdir(exist_ok=True)
        validate_root(path)
    os.environ.update(PYTHONUTF8="1", PYTHONIOENCODING="utf-8:replace",
                      TMP=str(DATA / "temp"), TEMP=str(DATA / "temp"))
    logging.getLogger().addHandler(logging.NullHandler())
    if not has_runtime():
        raise OSError("未检测到 Microsoft Edge WebView2 运行时，请安装 Evergreen Runtime 后重试。\n"
                      "https://developer.microsoft.com/microsoft-edge/webview2/")
    import webview
    webview.settings["ALLOW_FILE_URLS"] = False
    webview.settings["ALLOW_DOWNLOADS"] = False
    machine = Machine(DATA, managed_log=True)
    logging.info("Starting %s", TITLE)
    server, url = serve()
    bridge = Bridge(machine, url)
    try:
        win = webview.create_window(TITLE, url=url, js_api=bridge, width=1280, height=820,
                                    min_size=(1030, 680), background_color="#101319",
                                    text_select=True)
        bridge._window = win
        win.events.closing += machine.close
        webview.start(gui="edgechromium", storage_path=str(DATA / "webview"),
                      private_mode=False, debug=False, icon=str(BUNDLE / "assets/app.ico"))
    finally:
        machine.close()
        server.shutdown()
        server.server_close()
        logging.info("Shutdown complete")


if __name__ == "__main__":
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateMutexW.restype = ctypes.c_void_p
    mutex = k.CreateMutexW(None, False, "Local\\CodexAntigravityOrchestratorV1")
    if ctypes.get_last_error() == 183:
        user = ctypes.windll.user32
        user.FindWindowW.restype = ctypes.c_void_p
        existing = user.FindWindowW(None, TITLE)
        if existing:
            user.ShowWindow(ctypes.c_void_p(existing), 9)
            user.SetForegroundWindow(ctypes.c_void_p(existing))
        sys.exit(0)
    try:
        main()
    except Exception as exc:
        logging.exception("Startup error")
        ctypes.windll.user32.MessageBoxW(None, f"启动失败\n{exc}", TITLE, 0x10)
