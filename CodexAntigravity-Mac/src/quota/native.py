"""Read-only CLI quota snapshots, separate from task calls and local estimates."""

import json
import os
import re
import tempfile
import threading
import time
from pathlib import Path

import config
from adapters.base import PROTECTION, stream
from diff.fs_diff import safe, validate_root
from quota.tracker import _dict, _epoch, _number

# No prompt, model turn or session. CLI state and logs live in a disposable directory.
READ_POLICY = (
    """
(version 1)
(allow default)
(deny file-write*)
(allow file-write* (subpath (param "RUNTIME")))
(allow file-write-data (literal "/dev/null"))
(deny file-read-data (subpath (param "ROOT")) (subpath (param "HISTORY"))
 (subpath (param "ARCHIVE")))
(deny process-exec (require-not (literal (param "CLI"))))
"""
    + PROTECTION
)


def agy_windows(event, model=""):
    groups = _dict(_dict(event.get("command")).get("data")).get("groups", [])
    if not isinstance(groups, list):
        return {}
    valid = [g for g in groups if isinstance(g, dict) and g.get("buckets")]
    if len(valid) > 1:
        valid = [
            g
            for g in valid
            if model and model.casefold() in str(g.get("description", "")).casefold()
        ]
    if len(valid) != 1:
        return {}
    result = {}
    for b in valid[0]["buckets"]:
        if not isinstance(b, dict):
            continue
        span = {"weekly": "weekly", "5h": "5h", "5_hour": "5h", "five_hour": "5h"}.get(
            b.get("window")
        )
        remaining = _number(b.get("remaining_fraction"))
        if span and remaining is not None and 0 <= remaining <= 1:
            result[span] = {
                "used": (1 - remaining) * 100,
                "reset": _epoch(b.get("reset_time")),
                "group": str(valid[0].get("name", ""))[:80],
            }
    return result


def codex_windows(event):
    rates = _dict(event.get("rateLimits"))
    result = {}
    for key in ("primary", "secondary"):
        window = _dict(rates.get(key))
        span = {300: "5h", 10080: "weekly"}.get(window.get("windowDurationMins"))
        percent = _number(window.get("usedPercent"))
        if span and percent is not None and 0 <= percent <= 100:
            result[span] = {"used": percent, "reset": _epoch(window.get("resetsAt"))}
    return result


def codex_levels(event):
    result = {}
    for model in event.get("data", []):
        if not isinstance(model, dict) or model.get("hidden"):
            continue
        name = model.get("model")
        levels = config.levels(
            _dict(x).get("reasoningEffort") for x in model.get("supportedReasoningEfforts", [])
        )
        if name and levels:
            result[name] = levels
            if model.get("isDefault"):
                result[""] = levels
    return result


def packet(*items):
    return b"".join(json.dumps(item).encode() + b"\n" for item in items)


def codex_read(argv, root, env, cancel):
    replies = {}

    def handle(line, err):
        if err:
            return
        try:
            msg = json.loads(line)
        except ValueError:
            return
        key = msg.get("id")
        if key == 0:
            return packet(
                {"method": "initialized", "params": {}},
                {
                    "id": 1,
                    "method": "account/rateLimits/read",
                    "params": {"excludeResetCreditDetails": True},
                },
                {"id": 2, "method": "model/list", "params": {}},
            )
        if key in (1, 2):
            replies[key] = _dict(msg.get("result"))
            return len(replies) == 2

    init = packet(
        {
            "id": 0,
            "method": "initialize",
            "params": {"clientInfo": {"name": "orchestrator_quota", "version": "1.2.1"}},
        }
    )
    stream(
        argv + ["--no-daemon", "app-server", "--stdio"],
        root,
        env,
        init,
        cancel,
        handle,
        timeout=20,
        dialogue=True,
    )
    return codex_windows(replies.get(1, {})), codex_levels(replies.get(2, {}))


def agy_read(argv, root, env, cancel, model, tmp):
    def query(args):
        lines = []

        def consume(line, err):
            if (not err or args == ["--help"]) and len(lines) < 512:
                lines.append(line[:65536])

        code = stream(
            argv + ["--log-file", str(tmp / "usage.log")] + args,
            root,
            env,
            b"",
            cancel,
            consume,
            timeout=20,
        )
        return "\n".join(lines) if code == 0 else ""

    help_text = query(["--help"])
    # Go's flag module prints help to stderr on some versions.
    levels = {}
    match = re.search(r"--effort[^\n]*\(([a-z|0-9_-]+)\)", help_text)
    if match:
        levels[""] = config.levels(match.group(1).split("|"))
    if "usage" not in help_text:
        return {}, levels
    try:
        data = json.loads(query(["usage", "--json"]))
    except ValueError:
        return {}, levels
    return agy_windows(data, model), levels


def read(data, provider, cfg, root, cancel):
    path = config.system_path(data)
    exe = config.executable(provider, cfg, path)
    if not exe:
        raise FileNotFoundError(provider)
    if Path(exe).resolve().is_relative_to(root):
        raise ValueError("请选择项目外的可信 CLI")
    account = cfg["quota_account"]
    home = Path.home() if account == "local" else safe(data, "runtime/" + provider)
    with tempfile.TemporaryDirectory(prefix="meter-", dir=safe(data, "runtime")) as td:
        tmp = Path(td)
        env = {k: os.environ[k] for k in ("LANG", "USER", "LOGNAME", "SHELL") if k in os.environ}
        env.update(HOME=str(home), PATH=path, TMPDIR=td, PWD=str(root), CODEX_SQLITE_HOME=td)
        policy = READ_POLICY
        params = dict(
            ROOT=root,
            RUNTIME=tmp,
            CLI=Path(exe).resolve(),
            HISTORY=home / ".codex/sessions",
            ARCHIVE=home / ".codex/archived_sessions",
        )
        # Codex opens its existing installation marker in read/write mode even for metadata.
        # Permit neither creation nor replacement of this file in the user's home.
        marker = home / ".codex/installation_id"
        if provider == "codex":
            if account == "task":
                params["PRIVATE"] = home
                policy += '\n(allow file-write* (subpath (param "PRIVATE")))'
            elif marker.is_file() and marker.resolve() == marker and marker.stat().st_nlink == 1:
                params["INSTALL"] = marker
                policy += '\n(allow file-write-data (literal (param "INSTALL")))'
        if provider == "agy":
            # The signed Google CLI launches these two native macOS helpers for a
            # regular account usage check. The app never handles sign-in material.
            policy += (
                '\n(allow process-exec (literal "/usr/bin/security") (literal "/usr/sbin/scutil"))'
            )
        argv = ["/usr/bin/sandbox-exec"]
        for k, v in params.items():
            argv += ["-D", f"{k}={v}"]
        argv += ["-p", policy, exe]
        if provider == "codex":
            return codex_read(argv, root, env, cancel)
        return agy_read(argv, root, env, cancel, cfg["model"], tmp)


def store(data, filename, record):
    target = safe(data, filename)
    encoded = json.dumps(record, ensure_ascii=False)
    if target.is_file() and target.read_text("utf-8") == encoded:
        return
    temp = safe(data, filename + ".tmp")
    temp.write_text(encoded, "utf-8")
    temp.replace(target)


class Monitor:
    """Only run on a selected project. Never persist raw CLI protocol messages."""

    def __init__(self, data, tracker):
        self.data = data
        self.tracker = tracker
        self.lock = threading.RLock()
        self.stop = threading.Event()
        self.threads = {}
        self.errors = {}
        self.active = set()
        self.due = 0
        try:
            self.cache = json.loads(safe(data, "quota-cache.json").read_text("utf-8"))
        except (OSError, ValueError):
            self.cache = {}

    @staticmethod
    def key(name, cfg):
        return json.dumps(
            [name, cfg["quota_account"], cfg["path"], cfg["model"] if name == "agy" else ""]
        )

    def refresh(self, root, cfg, force=False):
        with self.lock:
            now = time.monotonic()
            if not force and now < self.due:
                return
            self.due = now + 5
            self.stop.clear()
            for name in config.PROVIDERS:
                if name in self.threads and self.threads[name].is_alive():
                    continue
                self.active.add(name)
                thread = threading.Thread(
                    target=self._run, args=(root, cfg, root.stat(), name), name="quota-" + name
                )
                self.threads[name] = thread
                thread.start()

    def close(self):
        with self.lock:
            self.stop.set()
            threads = list(self.threads.values())
        for thread in threads:
            thread.join()

    def _run(self, root, cfg, identity, name):
        p = cfg[name]
        key = self.key(name, p)
        try:
            if self.stop.is_set():
                return
            if validate_root(root, self.data) != root or not os.path.samestat(
                root.stat(), identity
            ):
                raise ValueError()
            windows, capabilities = read(self.data, name, p, root, self.stop.is_set)
            if self.stop.is_set():
                return
            if capabilities:
                store(self.data, name + "-capabilities.json", capabilities)
            with self.lock:
                if not windows:
                    self.errors[key] = "未获取额度，请检查登录、网络或模型分组"
                    return
                if p["quota_account"] == "task":
                    self.tracker.native(
                        name,
                        {
                            k: {"usedPercent": w["used"], "resetsAt": w["reset"]}
                            for k, w in windows.items()
                        },
                    )
                self.errors.pop(key, None)
                self.cache[key] = {"time": time.time(), "windows": windows}
                self.cache = dict(
                    sorted(self.cache.items(), key=lambda pair: pair[1]["time"])[-20:]
                )
                store(self.data, "quota-cache.json", self.cache)
        except InterruptedError:
            pass
        except Exception as exc:
            with self.lock:
                self.errors[key] = (
                    "查询超时" if isinstance(exc, TimeoutError) else "额度查询失败，请检查 CLI"
                )
        finally:
            with self.lock:
                self.active.discard(name)

    def view(self, cfg, quota):
        now = time.time()
        details = {}
        with self.lock:
            for name in config.PROVIDERS:
                p = cfg[name]
                key = self.key(name, p)
                saved = self.cache.get(key, {})
                stamp = saved.get("time")
                details[name] = {
                    "account": p["quota_account"],
                    "time": stamp,
                    "error": self.errors.get(key, ""),
                    "busy": name in self.active,
                }
                for span, row in quota[name].items():
                    native = saved.get("windows", {}).get(span)
                    if native and (native["reset"] or stamp + 300) > now:
                        row.update(native, source="官方")
                    elif stamp and not native and row["used"] is None:
                        row.update(source="未提供", reset=None)
                    elif native and row["used"] is None:
                        row.update(source="待刷新", reset=None)
        return details
