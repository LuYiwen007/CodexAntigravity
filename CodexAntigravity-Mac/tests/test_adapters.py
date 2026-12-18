import ast
import json
import os
import sys
import time
from pathlib import Path

import pytest

import config
from adapters import base
from adapters.antigravity_adapter import Antigravity
from adapters.base import Limited, sandbox, stream
from adapters.codex_adapter import Codex
from main import Bridge
from orchestrator.state_machine import Machine
from quota.tracker import Tracker


def test_only_process_launcher_and_no_repository_commands():
    launchers = []
    for f in (Path(__file__).resolve().parents[1] / "src").rglob("*.py"):
        for node in ast.walk(ast.parse(f.read_text())):
            if isinstance(node, ast.Call):
                name = ast.unparse(node.func)
                if name.startswith(("subprocess.", "os.spawn", "os.exec", "os.popen", "os.system")):
                    launchers.append((f.name, name))
                    kw = {a.arg: ast.unparse(a.value) for a in node.keywords}
                    assert (
                        kw["cwd"] == "root"
                        and "shell" not in kw
                        and kw["start_new_session"] == "True"
                    )
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                assert not node.value.strip().startswith(("git ", "/usr/bin/git "))
    assert launchers == [("base.py", "subprocess.Popen")]
    args = sandbox("/bin/example", "/project", "/private/home", True)
    assert args[0] == "/usr/bin/sandbox-exec"
    assert "deny process-exec" in args[-2] and "deny file-write*" in args[-2]


def test_stream_cwd_and_large_duplex(tmp_path):
    log = tmp_path / "test.log"
    lines = []
    args = [
        sys.executable,
        "-c",
        "import os,sys;print(os.getcwd());print('a'*98000);print(len(sys.stdin.buffer.read()))",
    ]
    with log.open("wb") as out:
        code = stream(
            args,
            tmp_path,
            dict(os.environ),
            b"0" * 172000,
            lambda: False,
            lambda s, e: lines.append(s),
            out,
            timeout=8,
        )
    assert code == 0 and lines == [str(tmp_path.resolve()), "a" * 98000, "172000"]
    assert log.stat().st_size >= 98000


def test_cancel_live_process_and_child(tmp_path):
    pids = []
    args = [
        sys.executable,
        "-c",
        "import os,time; c=os.fork();print(os.getpid(),flush=True);time.sleep(6)",
    ]
    with pytest.raises(InterruptedError):
        stream(
            args,
            tmp_path,
            dict(os.environ),
            b"",
            lambda: len(pids) == 2,
            lambda s, e: pids.append(int(s)),
            timeout=5,
        )
    for pid in pids:
        for _ in range(50):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            time.sleep(0.02)
        else:
            pytest.fail("CLI descendant remained alive")


@pytest.mark.parametrize("kind", [Codex, Antigravity])
def test_real_mapping_and_bounded_stream(monkeypatch, tmp_path, kind):
    data = config.init_data(tmp_path.resolve() / "data")
    cli = kind(data, Tracker(data / "usage"))
    cfg = config.load(data)[cli.provider]
    cfg.update(model="selected", effort="low")
    args, content = cli.arguments(cfg, "换行\n-p ; $(touch anything)")
    assert args[args.index("--model") + 1] == "selected"
    assert "换行".encode() in content and not any("touch" in arg for arg in args)
    if kind == Codex:
        assert "--skip-git-repo-check" in args and args[-1] == "-"
        assert 'model_reasoning_effort="low"' in args
        event = {"type": "item.completed", "item": {"type": "agent_message", "text": "complete"}}
    else:
        assert args.count("stream-json") == 2 and json.loads(content)["event"] == "user"
        assert args[args.index("--effort") + 1] == "low"
        event = {
            "event": "result",
            "result": {"response": "complete", "status": "SUCCESS", "usage": {"total_tokens": 412}},
        }
    root = tmp_path / "project"
    root.mkdir()

    def fake(argv, cwd, env, body, cancel, handler, log, **kw):
        assert cwd == root and body == content and argv[0] == "/usr/bin/sandbox-exec"
        handler(json.dumps(event), False)
        return 0

    monkeypatch.setattr(base, "stream", fake)
    monkeypatch.setattr(cli, "prepare", lambda *_: ("/bin/" + cli.provider, data, {}))
    log = data / "raw.log"
    assert cli.run(root, cfg, "换行\n-p ; $(touch anything)", log, lambda: False) == "complete"
    if kind == Antigravity:
        assert cli.tracker.status("agy", cfg["limits"])["5h"]["tokens"] == 412
    event.clear()
    event.update({"event": "result", "result": {"status": "ERROR", "error": "quota exceeded"}})
    with pytest.raises(Limited):
        cli.run(root, cfg, "换行\n-p ; $(touch anything)", log, lambda: False)


def test_bridge_permissions_and_history(tmp_path):
    m = Machine(tmp_path.resolve() / "private", adapters={"codex": None, "agy": None})
    b = Bridge(m)
    assert b.call("status")["data"]["state"] == "IDLE"
    assert not b.call("start", {"prompt": "no directory"})["ok"]
    root = tmp_path / "root"
    root.mkdir()
    assert b.call("select", {"path": str(root)})["ok"]
    assert b.call("save", {"title": "首次"})["ok"]
    assert not b.call("events", {"task_id": "../escape"})["ok"]
    assert not b.call("snapshot", {"name": "../escape"})["ok"]
    assert not b.call("restore", {"name": "anything"})["ok"]
    m.stop(closing=True)
    assert not b.call("status")["ok"]
