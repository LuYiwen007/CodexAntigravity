"""Windows Job Object. Bind a suspended process before it can spawn children."""
import ctypes as ct
from ctypes import wintypes as w
import os
import queue
import subprocess
import threading
import time
from pathlib import Path


class _Basic(ct.Structure):
    _fields_ = [("proc", ct.c_longlong), ("job", ct.c_longlong), ("flags", w.DWORD),
                ("min", ct.c_size_t), ("max", ct.c_size_t), ("active", w.DWORD),
                ("affinity", ct.c_size_t), ("priority", w.DWORD), ("sched", w.DWORD)]


class _Limits(ct.Structure):
    _fields_ = [("basic", _Basic), ("io", ct.c_ulonglong * 6), ("mem", ct.c_size_t * 4)]


class _Thread(ct.Structure):
    _fields_ = [(k, w.DWORD) for k in ("size", "use", "tid", "pid", "prio", "delta", "flags")]


if os.name == "nt":
    kernel = ct.WinDLL("kernel32", use_last_error=True)

    def _api(name, result, *args):
        proc = getattr(kernel, name)
        proc.restype, proc.argtypes = result, args
        return proc

    H, D, P = w.HANDLE, w.DWORD, ct.c_void_p
    create = _api("CreateJobObjectW", H, P, w.LPCWSTR)
    limit = _api("SetInformationJobObject", w.BOOL, H, D, P, D)
    assign = _api("AssignProcessToJobObject", w.BOOL, H, H)
    close = _api("CloseHandle", w.BOOL, H)
    snapshot = _api("CreateToolhelp32Snapshot", H, D, D)
    first = _api("Thread32First", w.BOOL, H, P)
    following = _api("Thread32Next", w.BOOL, H, P)
    open_thread = _api("OpenThread", H, D, w.BOOL, D)
    resume = _api("ResumeThread", D, H)


def _attach(job, process):
    limits = _Limits()
    limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not (limit(job, 9, ct.byref(limits), ct.sizeof(limits))
            and assign(job, int(process._handle))):
        raise ct.WinError(ct.get_last_error())
    threads = snapshot(4, 0)  # TH32CS_SNAPTHREAD
    if threads == H(-1).value:
        raise ct.WinError(ct.get_last_error())
    try:
        item = _Thread()
        item.size = ct.sizeof(item)
        ok = first(threads, ct.byref(item))
        while ok:
            if item.pid == process.pid:
                handle = open_thread(2, False, item.tid)
                if not handle:
                    raise ct.WinError(ct.get_last_error())
                try:
                    if resume(handle) == 0xffffffff:
                        raise ct.WinError(ct.get_last_error())
                    return
                finally:
                    close(handle)
            ok = following(threads, ct.byref(item))
        raise OSError("无法找到挂起的主线程，已终止进程")
    finally:
        close(threads)


def _command(args, env):
    if Path(args[0]).suffix.lower() not in (".cmd", ".bat"):
        return args
    # Never embed a prompt in the command line. Delayed expansion and AutoRun are disabled.
    for arg in args:
        if any(c in arg for c in '"\n\r%!\x00'):
            raise ValueError("批处理路径或参数包含不安全的字符")
    cmd = str(Path(env["SYSTEMROOT"]) / "System32/cmd.exe")
    return '"' + cmd + '" /d /v:off /s /c "' + " ".join('"' + a + '"' for a in args) + '"'


class Process:
    def __init__(self):
        self.lock = threading.RLock()
        self.job = None
        self.pid = None

    def kill(self):
        with self.lock:
            if self.job:
                close(self.job)
                self.job = None

    def run(self, args, cwd, env, payload, emit, cancel, timeout=3600, *, interactive=False):
        if os.name != "nt":
            raise OSError("仅支持 Windows")
        with self.lock:
            if cancel.is_set():
                raise InterruptedError
            if self.pid is not None:
                raise RuntimeError("已有 CLI 进程")
            self.job = create(None, None)
            if not self.job:
                raise ct.WinError(ct.get_last_error())
            p = None
            try:
                p = subprocess.Popen(_command(args, env), cwd=str(cwd), env=env,
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, text=True,
                                     encoding="utf-8", errors="replace", shell=False,
                                     creationflags=subprocess.CREATE_NO_WINDOW | 0x4)
                _attach(self.job, p)
                self.pid = p.pid
            except BaseException:
                self.kill()
                if p:
                    p.kill()
                    p.wait()
                raise

        output = queue.Queue(24)
        closing = threading.Event()

        def enqueue(data):
            while not closing.is_set():
                try:
                    output.put(data, timeout=.1)
                    return
                except queue.Full:
                    pass

        def read(stream, name):
            try:
                with stream:
                    while line := stream.readline(256 * 1024):
                        enqueue((name, line))
            finally:
                enqueue((name, None))

        # JSON-RPC clients must wait for initialize before sending the next request.
        inbox = queue.Queue()
        inbox.put(payload)

        def write():
            try:
                with p.stdin:
                    while not closing.is_set():
                        message = inbox.get()
                        if message is None:
                            return
                        if message:
                            p.stdin.write(message)
                            p.stdin.flush()
                        if not interactive:
                            return
            except OSError:
                pass

        threads = [threading.Thread(target=read, args=(s, n), daemon=True)
                   for s, n in ((p.stdout, "out"), (p.stderr, "err"))]
        threads.append(threading.Thread(target=write, daemon=True))
        try:
            for t in threads:
                t.start()
            done, deadline = 0, time.monotonic() + timeout
            while done < 2 or p.poll() is None:
                if cancel.is_set():
                    raise InterruptedError
                if time.monotonic() > deadline:
                    raise TimeoutError("CLI 等待超时，已终止进程树。可检查登录后继续。")
                if p.poll() is not None:
                    self.kill()  # orphaned descendants may still hold a pipe
                try:
                    channel, line = output.get(timeout=.1)
                except queue.Empty:
                    continue
                if line is None:
                    done += 1
                else:
                    reply = emit(channel, line)
                    if interactive and reply is not None:
                        inbox.put(reply or None)
            if cancel.is_set():
                raise InterruptedError
            return p.returncode
        finally:
            closing.set()
            inbox.put(None)
            self.kill()
            p.wait(timeout=6)
            for t in threads:
                if t.ident:
                    t.join(timeout=.5)
            with self.lock:
                self.pid = None
