"""Bounded parsing and streaming logs shared by both installed CLIs."""
import json
import os
from pathlib import Path
from adapters.process import Process
from diff.fs_diff import validate_root


class QuotaError(RuntimeError):
    pass


def environment(data, name):
    env = dict(os.environ)
    env.update(PYTHONUTF8="1", PYTHONIOENCODING="utf-8:replace", NO_COLOR="1")
    # Don't expose VCS executables on PATH to project tools. Ignore empty/current directory entries.
    clean = []
    for entry in os.get_exec_path():
        folder = Path(entry.strip('"'))
        if folder.is_absolute() and not str(folder).startswith("\\\\") and not any(
                (folder / ("git" + ext)).is_file() for ext in (".exe", ".cmd", ".bat", ".com")):
            clean.append(entry)
    env["PATH"] = os.pathsep.join(clean)
    # Keep the signed-in Windows user identity. The CLI resolves its own credentials.
    return env


class Adapter:
    def __init__(self, data, tracker):
        self.data = data
        self.tracker = tracker
        self.process = Process()
        self.checked = set()

    def verify(self, exe, root, env, cancel):
        k = (exe, Path(exe).stat().st_mtime_ns)
        if k in self.checked:
            return
        info = []
        rc = self.process.run([exe, *self.help_args], root, env, "",
                              lambda _, line: info.append(line) if len(info) < 500 else None,
                              cancel, timeout=20)
        missing = [f for f in self.required if f not in "".join(info)]
        if rc or missing:
            raise RuntimeError(f"{self.name} 帮助检查失败，缺少参数 {' '.join(missing)}。请检查路径及版本。")
        self.checked.add(k)

    def run(self, exe, root, cfg, prompt, log, cancel):
        root = validate_root(root, self.data.parent)
        env = environment(self.data, self.name)
        self.verify(exe, root, env, cancel)
        argv, payload = self.build(cfg, prompt)
        result, failure, tail, size = "", "", "", 0
        with log.open("w", encoding="utf-8", errors="replace") as out:
            def emit(channel, line):
                nonlocal result, failure, tail, size
                out.write(f"[{channel}] {line}")
                out.flush()
                size += len(line)
                tail = (tail + line)[-1400:]
                if fault := self.tracker.observe(self.name, line):
                    raise QuotaError(fault)
                if channel == "out":
                    try:
                        event = json.loads(line)
                    except (ValueError, RecursionError):
                        return
                    if isinstance(event, dict):
                        answer, error = self.extract(event)
                        if answer:
                            result = str(answer)[:64000]
                        if error:
                            failure = str(error)[:1200]

            try:
                rc = self.process.run([exe, *argv], root, env, payload, emit, cancel)
            finally:
                self.tracker.record(self.name, max(1, (len(payload) + size) // 3))
        if rc or failure or not result.strip():
            detail = failure or tail.strip() or "未收到可识别的最终回复"
            raise RuntimeError(f"{self.name} (退出码 {rc}) · {detail}")
        return result.strip()
