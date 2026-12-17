import ast
import json
from pathlib import Path
import threading
import time
import urllib.error
import urllib.request

import pytest

from adapters.base import QuotaError
from main import Bridge, serve
from orchestrator.state_machine import Machine, PLAN, CODE, REVIEW, REVISE, CHECK

GOOD = '{"verdict":"APPROVED","summary":"验收通过","issues":[]}'
BAD = json.dumps(dict(verdict="REVISE", summary="修订",
    issues=[dict(file="例子.py", line=1, severity="high", comment="拼写", suggestion="改为正确值")]),
    ensure_ascii=False)


class Mock:
    def __init__(self, calls):
        self.process = self
        self.calls = calls
        self.replies = []
        self.wait = threading.Event()
        self.enter = threading.Event()
        self.wait.set()

    def kill(self):
        self.wait.set()

    def run(self, exe, root, cfg, prompt, log, cancel):
        self.calls.append((exe, prompt))
        self.enter.set()
        assert self.wait.wait(5)
        log.write_text("中文" * 20000, encoding="utf-8")
        if cancel.is_set():
            raise InterruptedError
        value = self.replies.pop(0)
        if isinstance(value, Exception):
            raise value
        if exe == "codex" and value != "自检通过":
            (root / "例子.py").write_text(value, encoding="utf-8")
        return value


def settled(m):
    m.worker.join(12)
    assert not m.worker.is_alive()
    return m.phase


@pytest.fixture
def m(tmp_path):
    data, root = tmp_path / "app/data", tmp_path / "target"
    data.mkdir(parents=True)
    root.mkdir()
    calls = []
    agy, codex = Mock(calls), Mock(calls)
    agy.replies = ["设计", BAD, "日志\n" + GOOD]
    codex.replies = ["原始值", "正确值", "自检通过"]
    m = Machine(data, {"codex": codex, "agy": agy})
    m.paths = {"codex":"codex", "agy":"agy"}
    m.select(str(root))
    yield m
    m.close()


def test_complete_loop(m):
    m.start("修复登录超时")
    assert settled(m) == "DONE", m.error
    tid = m.task_id
    events = m.db.timeline(tid)["items"]
    assert [i["phase"] for i in events if i["raw"]] == [PLAN, CODE, REVIEW, REVISE, CHECK, REVIEW]
    assert [c[0] for c in m.adapters["agy"].calls] == ["agy","codex","agy","codex","codex","agy"]
    assert "正确值" in m.adapters["agy"].calls[-1][1]
    assert "自检通过" in m.adapters["agy"].calls[-1][1]
    assert "拼写" in m.adapters["agy"].calls[3][1]
    assert len(m.history.list()) == 1
    snap = m.history.metadata(m.history.list()[0]["name"])
    assert snap["rounds"] == 2 and snap["reviews"][0]["verdict"] == "REVISE"
    assert "原始值" in m.diff(tid,1,"例子.py")
    assert "正确值" in m.diff(tid,2,"例子.py")
    assert m.db.changes(tid)[0]["issues"][0]["severity"] == "high"
    assert "".join(m.db.raw(events[1]["id"], i)["text"] for i in range(4)) == "中文"*20000
    assert m.state()["busy"] is False


def test_checkpoint_with_manual_snapshot_and_continue(m):
    agy = m.adapters["agy"]
    agy.wait.clear()
    m.start("暂停")
    assert agy.enter.wait(3)
    m.pause()
    assert m.state()["pending"]
    with pytest.raises(ValueError):
        m.select(str(m.root))
    agy.wait.set()
    assert settled(m) == "PAUSED"
    assert len(agy.calls) == 1
    m.snapshot("保持进度")
    assert settled(m) == "PAUSED"
    tid = m.history.list()[0]["task_id"]
    m.resume()
    assert settled(m) == "DONE", m.error
    assert len(m.history.list()) == 2
    assert len(m.db.timeline(tid)["items"]) == 3


@pytest.mark.parametrize("method", ["close", "stop"])
def test_stop(m, method):
    agy = m.adapters["agy"]
    agy.wait.clear()
    m.start("终止")
    assert agy.enter.wait(3)
    getattr(m,method)()
    assert settled(m) == "STOPPED"
    assert not m.history.list() and len(agy.calls) == 1


@pytest.mark.parametrize("verdict", ["APPROVED","REVISE"])
def test_manual_verdict(m, verdict):
    m.adapters["agy"].replies[1] = "无法解析"
    m.start("测试")
    assert settled(m) == "MANUAL"
    assert not m.history.list()
    m.judge(verdict)
    assert settled(m) == "DONE", m.error
    assert m.round == (1 if verdict == "APPROVED" else 2)


def test_quota_wait_and_resume(m):
    m.adapters["agy"].replies.insert(0, QuotaError("额度不足"))
    m.start("暂停等待")
    assert settled(m) == "QUOTA_WAIT"
    assert m.step == PLAN
    m.resume()
    assert settled(m) == "DONE", m.error


def test_local_quota(m):
    m.tracker.record("agy", 22)
    m.config["agy"]["limits"]["5h"]["calls"] = 1
    m.settings.config = m.config
    m.start("检查限额")
    assert settled(m) == "QUOTA_WAIT"
    assert not m.adapters["agy"].calls


def test_error_retry_append(m):
    m.adapters["codex"].replies.insert(0, RuntimeError("失败"))
    m.start("开始")
    assert settled(m) == "ERROR"
    assert m.step == CODE
    m.append("增加测试说明")
    assert settled(m) == "DONE"
    assert "增加测试说明" in m.adapters["agy"].calls[-1][1]


def test_maxrounds(m):
    m.settings.config["max_rounds"] = 1
    m.start("避免死循环")
    assert settled(m) == "ERROR"
    assert "上限" in m.error and not m.history.list()
    m.config["max_rounds"] = 2
    m.resume()
    assert settled(m) == "DONE"


def test_bridge_and_restore(m):
    bridge = Bridge(m)
    assert not bridge.call("__dict__")["ok"]
    assert bridge.call("snapshot", {"title":"CON"})["ok"]
    assert settled(m) == "IDLE"
    name = m.history.list()[0]["name"]
    (m.root / "a").write_text("x", encoding="utf-8")
    m.restore(name)
    assert settled(m) == "IDLE"
    assert not (m.root / "a").exists()
    assert not bridge.call("select", {"root":str(m.data)})["ok"]


def test_no_invocation_or_dependency_on_repository():
    for file in (Path(__file__).parents[1]/"src").rglob("*.py"):
        tree = ast.parse(file.read_text(encoding="utf-8"))
        for item in ast.walk(tree):
            if isinstance(item, ast.Import):
                assert all("git" not in mod.name.lower() for mod in item.names)
            if isinstance(item, ast.ImportFrom):
                assert "git" not in (item.module or "").lower()
            if isinstance(item, ast.Call):
                name = ast.unparse(item.func)
                if name.startswith(("subprocess.", "os.system", "os.popen")):
                    assert file.name == "process.py" and name == "subprocess.Popen"
                    assert ast.unparse(item.args[0]) == "_command(args, env)"


def test_loopback_only_static():
    server, url = serve()
    try:
        client = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        for name in ("index.html", "app.js", "style.css"):
            with client.open(url.replace("index.html",name),timeout=5) as r:
                assert len(r.read()) > 500
        with pytest.raises(urllib.error.HTTPError):
            client.open(url.replace("index.html","../config.py"),timeout=5)
    finally:
        server.shutdown()
        server.server_close()


def test_approved_content_changed_after_review(m):
    m.adapters["agy"].replies = ["规划", "无法解析", GOOD]
    m.start("验收")
    assert settled(m) == "MANUAL"
    (m.root / "例子.py").write_text("外部改动", encoding="utf-8")
    m.judge("APPROVED")
    assert settled(m) == "ERROR"
    assert "审查后" in m.error and not m.history.list()
    m.resume()
    assert settled(m) == "DONE", m.error
    assert "外部改动" in m.adapters["agy"].calls[-1][1]


def test_bridge_rejects_other_pages(m):
    bridge = Bridge(m, "http://127.0.0.1:1234/private/index.html")
    bridge._window = type("Window", (), {"get_current_url": lambda _: "about:blank"})()
    assert not bridge.call("start", {"prompt":"ignored"})["ok"]
    assert m.phase == "IDLE"


def test_global_configs_not_selectable(m, tmp_path, monkeypatch):
    home = tmp_path / "private-cli"
    home.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(home))
    with pytest.raises(ValueError):
        m.select(str(home))


def test_login_needed_stops_before_prompt(m, monkeypatch):
    cli = m.adapters["agy"]
    def signed_out(*args):
        raise RuntimeError("Antigravity 需要登录")
    monkeypatch.setattr("orchestrator.state_machine.fetch", signed_out)
    m.live = True
    m.start("不会提交")
    assert settled(m) == "ERROR"
    assert "登录" in m.error and cli.calls == []
