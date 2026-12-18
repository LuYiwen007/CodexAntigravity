import time
from copy import deepcopy
from datetime import datetime

import pytest
from test_state import LOG, REVISE, wait

from adapters.antigravity_adapter import Antigravity
from main import Bridge
from orchestrator.routing import resolve
from orchestrator.state_machine import Machine
from quota import native
from storage.db import month_ago
from storage.paths import defaults

pytest_plugins = ["test_state"]


def test_reopen_and_continue_per_project(job):
    b = Bridge(job)
    root = job.root
    job.start("只让 Codex 修复超时")
    wait(job, "DONE")
    first = job.task_id
    job.start("再调大一点")
    wait(job, "DONE")
    second = job.task_id
    assert not job.adapters["agy"].prompts
    assert "set timeout to 10" in job.adapters["codex"].prompts[1]
    assert len(job.status()["chats"]) == 1
    events = b.call("events", dict(task_id=second, conversation=True))["data"]
    assert [e["text"] for e in events if e["role"] == "user"] == [
        "只让 Codex 修复超时",
        "再调大一点",
    ]
    assert LOG.startswith(b.call("log", {"id": events[1]["id"]})["data"]["text"])
    assert b.call("open_chat")["ok"]
    job.start("仅使用 Antigravity 检查文件")
    wait(job, "DONE")
    third = job.task_id
    assert "修复超时" not in job.adapters["agy"].prompts[0]
    other = root.parent / "other"
    other.mkdir()
    job.select(other)
    assert not job.task_id and not job.status()["chats"]
    assert not b.call("events", {"task_id": first})["ok"]
    assert not b.call("open_chat", {"task_id": second})["ok"]
    assert not b.call("log", {"id": events[1]["id"]})["ok"]
    job.select(root)
    assert job.task_id == third
    job.stop(closing=True)
    m = Machine(job.data, job.adapters)
    assert not m.root and m.status()["projects"] == [str(root)]
    m.select(root)
    assert m.task_id == third
    assert len(m.status()["chats"]) == 2
    m.open_chat(second)
    assert m.mode == "codex" and m.state == "IDLE" and not m.worker
    assert len(m.db.events(second, conversation=True)) == 4
    m.stop(closing=True)


def test_month_retention_independent_of_ten_snapshots(job):
    job.start("一个月内的独立执行", "codex")
    wait(job, "DONE")
    recent = job.task_id
    for i in range(11):
        job.manual(f"checkpoint{i}")
    assert len(job.history.list()) == 10
    assert job.db.events(recent)
    job.open_chat()
    job.start("过期的对话", "codex")
    wait(job, "DONE")
    expired = job.task_id
    with job.db.connect() as con:
        con.execute("UPDATE sessions SET updated=? WHERE task_id=?", (month_ago() - 1, expired))
    assert [i["task_id"] for i in job.status()["chats"]] == [recent]
    job.prune()
    assert not job.db.events(expired)
    assert not job.task_id and not job.db.folder(expired).exists()
    assert not (job.db.logs / "cli" / expired).exists()
    assert job.db.events(recent) and job.db.folder(recent).exists()
    assert len(job.history.list()) == 10
    assert datetime.fromtimestamp(month_ago(datetime(2024, 3, 31, 8, 5))) == datetime(
        2024, 2, 29, 8, 5
    )
    assert datetime.fromtimestamp(month_ago(datetime(2026, 1, 2))) == datetime(2025, 12, 2)


def test_project_and_thread_pagination(job):
    for i in range(54):
        task = f"{i:032x}"
        job.db.begin(task, job.root, "history " + str(i), "auto")
    assert len(job.db.chats(job.root)) == 51
    assert len(job.db.chats(job.root, 50)) == 4
    for i in range(30):
        job.db.event(task, "user", "IDLE", 1, str(i))
    last = job.db.events(task, conversation=True)
    more = job.db.events(task, last[0]["id"], True)
    assert [e["text"] for e in more + last] == list(map(str, range(30)))


@pytest.mark.parametrize(
    "prompt,expected",
    [
        ("只让 Codex 改代码，不要轮回", "codex"),
        ("仅由 AGY 单独负责", "agy"),
        ("只需要用 Antigravity 来操作", "agy"),
        ("不要调用 Codex", "agy"),
        ("Codex 独立完成这个任务", "codex"),
        ("此次禁止 Antigravity 参与", "codex"),
        ("Only use Codex for this", "codex"),
        ("Antigravity only", "agy"),
        ("让 Codex 修复，AG 不参与", "codex"),
        ("这次只用 AG，不用 Codex", "agy"),
        ("请 Codex 和 Antigravity 协作处理", "auto"),
        ("单独测试这个模块", "auto"),
        ("本轮只让codex进行操作，不允许进行轮回对话", "codex"),
        ("只使用 Antigravity，禁止 Codex 参与", "agy"),
    ],
)
def test_routing(prompt, expected):
    assert resolve(prompt) == expected


@pytest.mark.parametrize(
    "prompt", ["只让 Codex，且只让 AG", "不要轮回对话", "禁止使用Codex，禁止使用Antigravity"]
)
def test_conflicts_never_start_workers(job, prompt):
    with pytest.raises(ValueError):
        job.start(prompt)
    assert job.worker is None


def test_solo_ignores_other_provider_and_review_protocol(job):
    job.adapters["agy"].actions = [REVISE]
    job.start("请仅让 Antigravity 进行代码审查", "codex")
    wait(job, "DONE")
    assert len(job.adapters["agy"].prompts) == 1
    assert not job.adapters["codex"].prompts
    assert not job.history.list()
    assert job.db.events(job.task_id)[-1]["text"] == REVISE
    cfg = job.cfg["agy"]
    agy = Antigravity(job.data, job.tracker)
    assert "--mode" not in agy.arguments(cfg, "test")[0]
    assert agy.arguments(dict(cfg, _solo=True), "test")[0][1] == "accept-edits"


def test_quota_message_then_redirect(job):
    opts = deepcopy(job.cfg)
    opts["agy"]["limits"]["weekly"]["remaining"] = 0
    job.configure(opts)
    job.start("check the project")
    wait(job, "QUOTA_WAIT")
    assert "Antigravity 额度已用完" in job.db.events(job.task_id)[-1]["text"]
    assert job.status()["alerts"][0]["provider"] == "agy"
    job.resume("只让 Codex 处理")
    wait(job, "DONE")
    assert not job.adapters["agy"].prompts and len(job.adapters["codex"].prompts) == 1


def test_pause_redirect_only_requested_agent(job):
    ag = job.adapters["agy"]
    ag.release.clear()
    job.start("generate")
    assert ag.entered.wait(2)
    job.pause()
    ag.release.set()
    wait(job, "PAUSED")
    job.resume("仅由 Antigravity 执行，无需循环")
    wait(job, "DONE")
    assert len(ag.prompts) == 2 and not job.adapters["codex"].prompts


def test_locations_copy_and_missing_recovery(job):
    job.start("保存本次工作", "codex")
    wait(job, "DONE")
    task = job.task_id
    idx = job.db.events(task)[1]["id"]
    snapshot = job.manual("before")
    cfg = deepcopy(job.cfg)
    paths = {k: job.root.parent / k for k in cfg["storage"]}
    for p in paths.values():
        p.mkdir()
    cfg["storage"] = {k: str(p) for k, p in paths.items()}
    job.configure(cfg)
    assert job.task_id == task and job.db.db.parent == paths["chat"]
    assert job.db.logpath(task, idx).parent.parent.parent == paths["logs"]
    assert LOG.startswith(job.db.log(idx, 0, {task})["text"])
    assert (paths["history"] / snapshot / "snapshot_meta.json").is_file()
    job.start("follow up")
    wait(job, "DONE")
    assert job.db.events(job.task_id, conversation=True)[0]["text"] == "保存本次工作"
    assert job.manual("new") and len(job.history.list()) == 2
    paths["chat"].rename(paths["chat"].with_name("offline"))
    assert "聊天记录" in job.status()["path_error"]
    assert not paths["chat"].exists()
    with pytest.raises(ValueError):
        job.start("invalid")
    job.stop(closing=True)
    m = Machine(job.data, job.adapters)
    assert m.status()["path_error"] and not paths["chat"].exists()
    m.configure(dict(m.cfg, storage=defaults(job.data)))
    assert not m.status()["path_error"]
    m.select(job.root)
    assert m.task_id == task
    m.stop(closing=True)


@pytest.mark.parametrize("kind", ["chat", "logs", "history"])
def test_invalid_location_validation(job, kind):
    nonempty = job.root.parent / "busy"
    nonempty.mkdir()
    (nonempty / "private").write_text("unchanged")
    link = job.root.parent / "link"
    link.symlink_to(nonempty)
    for path in (
        "",
        "relative",
        nonempty,
        link,
        job.root,
        job.root.parent / "missing",
        job.root / "main.py",
        job.data / "runtime",
    ):
        cfg = deepcopy(job.cfg)
        cfg["storage"][kind] = str(path)
        with pytest.raises(ValueError, match="请在设置中指向"):
            job.configure(cfg)
    assert (nonempty / "private").read_text() == "unchanged"
    assert not job.status()["path_error"]


def test_both_refresh_at_five_seconds(job, monkeypatch):
    calls = []
    clock = [30.0]
    monkeypatch.setattr(native.time, "monotonic", lambda: clock[0])

    def read(data, name, p, root, stop):
        calls.append(name)
        return {"5h": {"used": 100, "reset": time.time() + 600}}, {}

    monkeypatch.setattr(native, "read", read)
    job.monitor = native.Monitor(job.data, job.tracker)
    for stamp, n in [(30, 2), (34.99, 2), (35, 4)]:
        clock[0] = stamp
        job.status()
        for t in job.monitor.threads.values():
            t.join()
        assert len(calls) == n
    assert calls.count("agy") == calls.count("codex") == 2
    assert {item["provider"] for item in job.status()["alerts"]} == {"codex", "agy"}


def test_selected_thread_is_remembered_after_switch(job):
    job.start("只让 Codex 处理需求")
    wait(job, "DONE")
    first = job.task_id
    job.open_chat()
    job.start("只用 Codex 处理第二个需求")
    wait(job, "DONE")
    assert job.task_id != first
    job.open_chat(first)
    root = job.root
    other = root.parent / "another"
    other.mkdir()
    job.select(other)
    job.select(root)
    assert job.task_id == first


def test_429_does_not_falsely_claim_weekly_quota_is_zero(job):
    from adapters.base import Limited

    def rate_limit(root):
        raise Limited(time.time() + 20, rate_only=True)

    job.adapters["codex"].actions = [rate_limit]
    job.start("仅由 Codex 单独完成")
    wait(job, "QUOTA_WAIT")
    assert "Codex 请求过于频繁" in job.db.events(job.task_id)[-1]["text"]
    assert "用完" not in job.message
