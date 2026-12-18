import json

import pytest
from test_state import APPROVE, wait, write

from adapters import base
from adapters.antigravity_adapter import Antigravity
from adapters.base import ToolDenied
from main import Bridge
from orchestrator.state_machine import REVIEW, Machine

pytest_plugins = ["test_state"]
LEGACY = 'agy · jetski: no output produced — a tool required the "command" permission that headless mode cannot prompt for, so it was auto-denied.'


def blocked(_root):
    raise ToolDenied(REVIEW)


@pytest.mark.parametrize("where", ["result", "tool", "stderr", "invalid_success"])
def test_denied_actions_never_approve_even_with_success(job, monkeypatch, where):
    cli = Antigravity(job.data, job.tracker)
    monkeypatch.setattr(cli, "prepare", lambda *_: ("/bin/agy", job.data, {}))

    def run(argv, root, env, content, cancel, consume, log):
        assert "--dangerously-skip-permissions" not in argv
        event = {"event": "result", "result": {"status": "SUCCESS", "response": ""}}
        if where in ("result", "invalid_success"):
            event["result"]["denied_actions"] = [{"action": "command", "display_name": "Bash"}]
        if where == "invalid_success":
            event["result"]["response"] = APPROVE
        if where == "stderr":
            consume(LEGACY, True)
        if where == "tool":
            consume(
                json.dumps(
                    {
                        "event": "step_update",
                        "step_update": {
                            "state": "ERROR",
                            "tool_info": {
                                "error": {
                                    "message": "permission check failed for unsandboxed command"
                                }
                            },
                        },
                    }
                ),
                False,
            )
        consume(json.dumps(event), False)
        return 0

    monkeypatch.setattr(base, "stream", run)
    with pytest.raises(ToolDenied, match="未完成审查"):
        cli.run(
            job.root,
            dict(job.cfg["agy"], _stage=REVIEW),
            "检查",
            job.data / "sample.log",
            lambda: False,
        )


def test_schema_only_for_review_and_announced_version(job):
    cli = Antigravity(job.data, job.tracker)
    cfg = dict(job.cfg["agy"], _stage=REVIEW)
    assert "--json-schema" not in cli.arguments(cfg, "检查")[0]
    cli.supports_schema = True
    args, _ = cli.arguments(cfg, "检查")
    assert "--mode" not in args and "--disable-slash-commands" in args
    assert json.loads(args[args.index("--json-schema") + 1])["required"] == [
        "verdict",
        "summary",
        "issues",
    ]
    assert "--json-schema" not in cli.arguments(dict(cfg, _stage="AG_PLANNING"), "check")[0]


def test_denied_review_resumes_same_round_with_evidence(job):
    job.adapters["agy"].actions = ["方案", blocked, APPROVE]
    job.start("改超时")
    wait(job, "MANUAL_REVIEW")
    assert not job.history.list()
    assert job.status()["review_available"]
    assert job.db.reviews(job.task_id)[0]["verdict"] == "DENIED"
    b = Bridge(job)
    assert not b.call("retry_review", {"task_id": "0" * 32})["ok"]
    assert b.call("retry_review", {"task_id": job.task_id})["ok"]
    wait(job, "DONE")
    assert not job.status()["review_available"]
    assert job.round == 1 and len(job.history.list()) == 1
    assert len(job.adapters["codex"].prompts) == 1
    assert not b.call("retry_review", {"task_id": job.task_id})["ok"]
    evidence = job.adapters["agy"].prompts[-1]
    for token in [
        "禁止调用任何工具",
        "受管文件 1 个",
        "UTF-8 无 BOM",
        "换行 LF",
        "末尾换行 是",
        "+timeout = 10",
    ]:
        assert token in evidence
    assert "请核实未展示" not in evidence


@pytest.mark.parametrize("change", [True, False])
def test_legacy_recovery_after_restart(job, change):
    def legacy(_root):
        raise RuntimeError(LEGACY)

    job.adapters["agy"].actions = ["旧方案", legacy, APPROVE]
    job.start("保留原始指令")
    wait(job, "ERROR")
    task = job.task_id
    job.stop(closing=True)
    app = Machine(job.data, job.adapters)
    try:
        app.select(job.root)
        assert app.state == "IDLE" and app.status()["review_available"] and app.worker is None
        if change:
            write(80)(job.root)
        app.retry_review(task)
        wait(app, "ERROR" if change else "DONE")
        assert len(app.adapters["codex"].prompts) == 1
        assert app.task_id == task
        if change:
            assert "已变化" in app.message
            assert len(app.adapters["agy"].prompts) == 2
            assert app.history.list() == []
            assert "+timeout = 10" in app.db.diff(task, 1, "main.py")
        else:
            for token in ("旧方案", "保留原始指令", "set timeout to 10"):
                assert token in app.adapters["agy"].prompts[-1]
            assert len(app.history.list()) == 1
    finally:
        app.stop(closing=True)


def test_manual_accept_requires_explicit_decision(job):
    job.adapters["agy"].actions = ["方案", blocked]
    job.start("检查")
    wait(job, "MANUAL_REVIEW")
    job.judge("APPROVED")
    wait(job, "DONE")
    assert job.db.reviews(job.task_id)[0]["manual"]
    assert not job.status()["review_available"]


def test_real_schema_result_uses_unique_structured_value(job, monkeypatch):
    cli = Antigravity(job.data, job.tracker)
    cli.supports_schema = True
    monkeypatch.setattr(cli, "prepare", lambda *_: ("/bin/agy", job.data, {}))

    def run(argv, root, env, content, cancel, consume, log):
        assert "--json-schema" in argv
        # The installed CLI includes the result twice in response when using a schema.
        consume(
            json.dumps(
                {
                    "event": "result",
                    "result": {
                        "status": "SUCCESS",
                        "response": APPROVE + "\n" + APPROVE,
                        "structured_output": json.loads(APPROVE),
                    },
                }
            ),
            False,
        )
        return 0

    monkeypatch.setattr(base, "stream", run)
    text = cli.run(
        job.root,
        dict(job.cfg["agy"], _stage=REVIEW),
        "检查",
        job.data / "schema.log",
        lambda: False,
    )
    assert json.loads(text) == json.loads(APPROVE)
