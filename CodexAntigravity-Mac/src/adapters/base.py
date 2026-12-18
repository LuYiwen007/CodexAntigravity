"""One cancellable, non-blocking process at a time. No shell or HTTP server."""

import ctypes
import json
import os
import selectors
import signal
import subprocess
import time
from pathlib import Path

from config import executable, system_path
from diff.fs_diff import safe, validate_root

# Literal parameters avoid putting any user paths in executable policy text.
# macOS refuses a second sandbox_init. Apply this policy to the entire CLI tree.
POLICY = r"""
(version 1)
(allow default)
(deny file-write*)
(deny file-read-data)
(import "dyld-support.sb")
(allow file-read-data (vnode-type DIRECTORY))
(allow file-read-data
 (subpath "/System") (subpath "/usr") (subpath "/bin") (subpath "/sbin")
 (subpath "/Library/Frameworks") (subpath "/Library/Developer") (subpath "/opt/homebrew")
 (subpath "/Applications/Xcode.app") (subpath "/private/etc") (subpath "/dev")
 (subpath "/private/var/db/timezone") (subpath "/private/var/db/dyld")
 (literal (param "CLI")) (subpath (param "ROOT")) (subpath (param "RUNTIME")))
(allow file-write* (subpath (param "RUNTIME")))
(allow file-write-data (literal "/dev/null") (literal "/dev/zero"))
"""
PROTECTION = r"""
(deny file-read* file-read-data file-read-metadata file-test-existence file-write*
 (regex #"/[.][gG][iI][tT](/|$)"))
(deny file-write* (require-all (regex #"/[.](codex|gemini|antigravity)(/|$)") (require-not (subpath (param "RUNTIME")))))
(deny process-exec (regex #"/([gG][iI][tT]|[gG][iI][tT]-[^/]+|gitk|osascript|open|launchctl|automator)$"))
(deny appleevent-send)
"""
# A file with two independent names can point at an inode owned outside the project.
# The state machine additionally checks hard links before all write phases.


class ToolDenied(RuntimeError):
    """Headless tool permission failure, distinct from login or rate errors."""

    def __init__(self, stage):
        if stage == "AG_REVIEWING":
            msg = "Antigravity 的工具请求被拒绝，未完成审查。已保留文件和差异。"
        else:
            msg = "Antigravity 请求的工具需要交互授权。请调整指令或选择其他执行方式。"
        super().__init__(msg)


class Limited(Exception):
    def __init__(self, until, rate_only=False):
        self.rate_only = rate_only
        self.until = until
        super().__init__("已达到限额。请核对套餐或等倒计时结束后继续。")


def sandbox(exe, root, home, writable, solo=None):
    policy = (
        POLICY + ('(allow file-write* (subpath (param "ROOT")))\n' if writable else "") + PROTECTION
    )
    if solo:
        other = "[aA][gG][yY]" if solo == "codex" else "[cC][oO][dD][eE][xX]"
        policy += f'\n(deny process-exec (regex #"/{other}$"))\n'
    return [
        "/usr/bin/sandbox-exec",
        "-D",
        f"ROOT={root}",
        "-D",
        f"RUNTIME={home}",
        "-D",
        f"CLI={Path(exe).resolve()}",
        "-p",
        policy,
        exe,
    ]


def _identity(lib, pid):
    # macOS PROC_PIDTBSDINFO ends in the process creation timestamp.
    # Re-check it before signalling a PID, which the OS may have reused.
    info = ctypes.create_string_buffer(136)
    read = lib.proc_pidinfo(pid, 3, ctypes.c_uint64(0), info, ctypes.sizeof(info))
    return info.raw[-16:] if read == 136 else None


def _descendants(pid, known):
    try:
        lib = ctypes.CDLL("/usr/lib/libproc.dylib")
    except OSError:
        return
    pending = [pid]
    visited = set()
    buf = (ctypes.c_int * 512)()
    for child, stamp in list(known.items()):
        if stamp != _identity(lib, child):
            del known[child]
        else:
            pending.append(child)
    while pending:
        parent = pending.pop()
        if parent in visited:
            continue
        visited.add(parent)
        count = lib.proc_listchildpids(parent, buf, ctypes.sizeof(buf))
        for child in buf[: max(0, count)]:
            if child > 1 and child not in visited:
                stamp = _identity(lib, child)
                if stamp:
                    known[child] = stamp
                    pending.append(child)


def _terminate(proc, children):
    # Always clear the group, even if the leader has exited before its children.
    for sig in (signal.SIGTERM, signal.SIGKILL):
        _descendants(proc.pid, children)
        try:
            os.killpg(proc.pid, sig)
        except ProcessLookupError:
            pass
        for child in children:
            try:
                os.kill(child, sig)
            except ProcessLookupError:
                pass
        if sig == signal.SIGTERM and (children or proc.poll() is None):
            try:
                proc.wait(0.45)
            except subprocess.TimeoutExpired:
                pass
    proc.wait()


def stream(argv, root, env, content, cancel, handler, log=None, timeout=1800, dialogue=False):
    """Pump both output pipes and stdin. Store raw bytes before parsing bounded JSONL."""
    if cancel():
        raise InterruptedError()
    proc = subprocess.Popen(
        argv,
        cwd=root,
        env=env,
        start_new_session=True,
        close_fds=True,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        bufsize=0,
    )
    deadline = time.monotonic() + timeout
    buffers = {proc.stdout: bytearray(), proc.stderr: bytearray()}
    children = {}
    scan = 0
    try:
        with selectors.DefaultSelector() as sel:
            for pipe in (proc.stdin, proc.stdout, proc.stderr):
                os.set_blocking(pipe.fileno(), False)
                sel.register(
                    pipe, selectors.EVENT_WRITE if pipe is proc.stdin else selectors.EVENT_READ
                )
            while sel.get_map() or proc.poll() is None:
                if cancel():
                    raise InterruptedError()
                now = time.monotonic()
                if now >= deadline:
                    raise TimeoutError("CLI 超时，已终止进程组")
                if now >= scan:
                    _descendants(proc.pid, children)
                    scan = now + 0.4
                for key, _ in sel.select(0.12):
                    pipe = key.fileobj
                    if pipe is proc.stdin:
                        if content:
                            try:
                                content = content[os.write(key.fd, content[:8192]) :]
                            except BlockingIOError:
                                continue
                            except BrokenPipeError:
                                content = b""
                        if not content:
                            sel.unregister(pipe)
                            if not dialogue:
                                pipe.close()
                        continue
                    try:
                        chunk = os.read(key.fd, 32768)
                    except BlockingIOError:
                        continue
                    if chunk and log:
                        log.write(chunk)
                    buf = buffers[pipe]
                    buf.extend(chunk)
                    if not chunk:
                        sel.unregister(pipe)
                        buf.extend(b"\n")
                    while (pos := buf.find(b"\n")) >= 0:
                        if pos:
                            response = handler(
                                bytes(buf[:pos]).decode("utf-8", "replace"), pipe is proc.stderr
                            )
                            if dialogue and response is True:
                                return 0
                            if dialogue and isinstance(response, bytes) and response:
                                if not content:
                                    sel.register(proc.stdin, selectors.EVENT_WRITE)
                                content += response
                        del buf[: pos + 1]
                    if len(buf) > 2_097_152:
                        buf.clear()
            return proc.wait()
    finally:
        _terminate(proc, children)
        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            pipe.close()


class Adapter:
    provider = ""
    flags = ()

    def __init__(self, data, tracker):
        self.data = data
        self.tracker = tracker
        self.checked = None
        self.supports_schema = False

    def prepare(self, root, cfg, cancel):
        root = validate_root(root, self.data)
        name = self.provider
        exe = executable(name, cfg, system_path(self.data))
        if not exe:
            raise ValueError(f"找不到 {name} 可执行文件，请在设置中指定路径")
        home = safe(self.data, "runtime/" + name)
        tmp = safe(home, "tmp")
        tmp.mkdir(exist_ok=True, mode=0o700)
        env = {
            k: os.environ[k]
            for k in ("LANG", "USER", "LOGNAME", "SHELL", "__CF_USER_TEXT_ENCODING")
            if k in os.environ
        }
        env.update(
            HOME=str(home),
            TMPDIR=str(tmp),
            PATH=system_path(self.data),
            LC_ALL="en_US.UTF-8",
            TERM="dumb",
            NO_COLOR="1",
            PWD=str(root),
        )
        if name == "codex":
            private = safe(home, ".codex")
            private.mkdir(exist_ok=True, mode=0o700)
            env["CODEX_HOME"] = str(private)
        prefix = sandbox(exe, root, home, False)

        def query(args, seconds=10):
            lines = []

            def collect(line, err):
                if len(lines) < 300:
                    lines.append(line[:2048])

            code = stream(prefix + args, root, env, b"", cancel, collect, timeout=seconds)
            if code:
                raise RuntimeError(name + " 探测失败 " + (" ".join(lines)[-360:] or str(code)))
            return "\n".join(lines)

        key = (exe, Path(exe).stat().st_mtime_ns, cfg.get("_solo", False))
        if self.checked != key:
            help_text = query(["--help"])
            if name == "codex":
                help_text += query(["exec", "--help"])
            else:
                self.supports_schema = "--json-schema" in help_text
                help_text += query(["usage", "--help"]) + query(["login", "--help"])
            missing = [f for f in self.flags if f not in help_text]
            if name == "agy" and cfg.get("_solo") and "accept-edits" not in help_text:
                missing.append("accept-edits")
            if missing:
                raise ValueError(name + " 版本不兼容，缺少 " + "、".join(missing))
            self.checked = key
        try:
            query(["login", "--status"] if name == "agy" else ["--no-daemon", "login", "status"])
        except RuntimeError:
            raise RuntimeError(
                f"无法确认 {name} 的独立登录。请打开设置，按提示完成授权后继续。"
            ) from None
        if name == "agy":
            try:
                from quota.native import agy_windows

                windows = agy_windows(json.loads(query(["usage", "--json"], 8)), cfg["model"])
                self.tracker.native(
                    name,
                    {
                        k: {"usedPercent": w["used"], "resetsAt": w["reset"]}
                        for k, w in windows.items()
                    },
                )
            except (TimeoutError, RuntimeError, ValueError):
                pass
        return exe, home, env

    def arguments(self, cfg, prompt):
        raise NotImplementedError

    def run(self, root, cfg, prompt, logpath, cancel):
        exe, home, env = self.prepare(root, cfg, cancel)
        name = self.provider
        until = self.tracker.blocked_until(name, cfg["limits"])
        if until:
            raise Limited(until)
        args, content = self.arguments(cfg, prompt)
        solo = name if cfg.get("_solo") else None
        command = sandbox(exe, root, home, name == "codex" or bool(solo), solo=solo) + args
        call = self.tracker.begin(name, prompt)
        result = error = diagnostic = ""
        denied = False

        def consume(line, err):
            nonlocal result, error, diagnostic, denied
            try:
                obj = json.loads(line)
            except (json.JSONDecodeError, RecursionError):
                obj = None
            if not isinstance(obj, dict):
                if name == "agy" and "headless mode cannot prompt" in line:
                    denied = True
                diagnostic = line[-480:]
                until = self.tracker.feed(call, line)
            else:
                terminal = obj.get("result") if obj.get("event") == "result" else None
                until = self.tracker.feed(call, terminal if isinstance(terminal, dict) else obj)
                if name == "agy":
                    step = obj.get("step_update")
                    if isinstance(step, dict) and step.get("state") == "ERROR":
                        info = step.get("tool_info")
                        desc = (
                            str(info.get("error") or "").casefold()
                            if isinstance(info, dict)
                            else ""
                        )
                        if "permission check failed" in desc or "denied permission" in desc:
                            denied = True
                if isinstance(terminal, dict):
                    denied = denied or bool(terminal.get("denied_actions"))
                    if terminal.get("status") == "SUCCESS":
                        body = terminal.get("response")
                        if cfg.get("_stage") == "AG_REVIEWING":
                            body = terminal.get("structured_output") or body
                        result = (
                            json.dumps(body, ensure_ascii=False)
                            if isinstance(body, dict)
                            else str(body or "")
                        )[:48000]
                    else:
                        error = str(terminal.get("error") or "Antigravity 返回失败")[-480:]
                if obj.get("type") == "item.completed":
                    item = obj.get("item", {})
                    if item.get("type") == "agent_message":
                        result = str(item.get("text", ""))[:48000]
                if obj.get("type") == "turn.failed":
                    error = str(obj.get("error") or "Codex 未完成")[-480:]
                elif obj.get("type") == "error":
                    diagnostic = str(obj.get("message", ""))[-480:]
            if until:
                import re

                rate_only = bool(
                    re.search(r"429|rate[ _-]?limit|too many requests", line, re.I)
                ) and not re.search(r"quota|配额|额度|usage[ _-]?limit", line, re.I)
                raise Limited(until, rate_only=rate_only)

        with logpath.open("wb", buffering=0) as output:
            code = stream(command, root, env, content, cancel, consume, output)
        if name == "agy" and denied and (cfg.get("_stage") == "AG_REVIEWING" or not result.strip()):
            raise ToolDenied(cfg.get("_stage"))
        if code or error or not result.strip():
            message = error or diagnostic or f"未取得完成事件（退出码 {code}）"
            raise RuntimeError(f"{name} · {message}。请检查原始日志、隔离登录与模型设置。")
        return result
