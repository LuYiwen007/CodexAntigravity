"""Full worker/DB/filesystem flow with deterministic, process-free CLI doubles."""

import json
import threading
from copy import deepcopy

import pytest

from adapters.base import Limited
from orchestrator.state_machine import Machine

ISSUE = {
    "file": "main.py",
    "line": "1",
    "severity": "high",
    "comment": "timeout too low",
    "suggestion": "increase to 30",
}
REVISE = json.dumps({"verdict": "REVISE", "summary": "adjust timeout", "issues": [ISSUE]})
APPROVE = json.dumps({"verdict": "APPROVED", "summary": "all checks passed", "issues": []})
LOG = "记录" * 3000


class MockAdapter:
    def __init__(self, provider, actions):
        self.provider = provider
        self.actions = list(actions)
        self.prompts = []
        self.entered = threading.Event()
        self.release = threading.Event()
        self.release.set()

    def run(self, root, cfg, prompt, logpath, cancel):
        self.prompts.append(prompt)
        self.entered.set()
        while not self.release.wait(0.01):
            if cancel():
                raise InterruptedError()
        logpath.write_text(LOG, encoding="utf-8")
        if not self.actions:
            raise AssertionError(f"Unexpected extra {self.provider} call")
        action = self.actions.pop(0)
        return action(root) if callable(action) else action


def write(seconds):
    def edit(root):
        (root / "main.py").write_text(f"timeout = {seconds}\n")
        return f"set timeout to {seconds}"

    return edit


@pytest.fixture
def job(tmp_path):
    root = tmp_path.resolve() / "project"
    root.mkdir()
    write(5)(root)
    adapters = {
        "agy": MockAdapter("agy", ["plan for main.py", REVISE, APPROVE]),
        "codex": MockAdapter("codex", [write(10), write(30), "self-test passed"]),
    }
    machine = Machine(root.parent / "data", adapters)
    machine.select(root)
    try:
        yield machine
    finally:
        machine.stop(closing=True)


def wait(job, state):
    job.worker.join(timeout=8)
    assert not job.worker.is_alive(), "worker did not reach a checkpoint"
    assert job.state == state, (job.state, job.message)


def test_review_loop_and_lazy_history(job):
    job.start("修复登录超时")
    wait(job, "DONE")
    task = job.task_id
    events = job.db.events(task)
    stages = [e["stage"] for e in events if e["raw"]]
    assert stages == [
        "AG_PLANNING",
        "CODEX_CODING",
        "AG_REVIEWING",
        "CODEX_REVISING",
        "CODEX_SELF_CHECK",
        "AG_REVIEWING",
    ]
    agy, codex = job.adapters["agy"], job.adapters["codex"]
    assert "main.py" in agy.prompts[0] and "plan for main.py" in codex.prompts[0]
    assert "+timeout = 10" in agy.prompts[1]
    assert "increase to 30" in codex.prompts[1]
    assert "+timeout = 30" in codex.prompts[2]
    assert "self-test passed" in agy.prompts[2] and "+timeout = 30" in agy.prompts[2]
    assert (job.root / "main.py").read_text() == "timeout = 30\n"
    rounds = job.db.rounds(task)
    assert [r["round"] for r in rounds] == [1, 2]
    assert rounds[0]["issues"] == [ISSUE] and not rounds[1]["issues"]
    assert rounds[1]["files"] == [{"path": "main.py", "status": "M"}]
    (snapshot,) = job.history.list(job.root)
    meta = job.history.meta(snapshot["name"])
    assert meta["task_id"] == task and meta["rounds"] == 2 and not meta["manual"]
    assert [r["verdict"] for r in meta["reviews"]] == ["REVISE", "APPROVED"]
    assert meta["changes"] == rounds[1]["files"]
    assert [m["stage"] for m in meta["invocations"]] == stages
    # The next task cannot invalidate the prior snapshot's logs or before-images.
    agy.actions = ["second plan", APPROVE]
    codex.actions = [write(60)]
    job.start("new task")
    wait(job, "DONE")
    assert job.task_id != task
    assert "-timeout = 5\n+timeout = 10" in job.db.diff(task, 1, "main.py")
    assert "-timeout = 5\n+timeout = 30" in job.db.diff(task, 2, "main.py")
    idx = next(e["id"] for e in events if e["raw"])
    first = job.db.log(idx, 0, {task})
    assert first["next"] is not None
    assert first["text"] + job.db.log(idx, first["next"], {task})["text"] == LOG
    with pytest.raises(ValueError):
        job.db.log(idx, 0, {job.task_id})


def test_pause_only_at_checkpoint_append_and_resume(job):
    planner = job.adapters["agy"]
    planner.release.clear()
    job.start("initial")
    assert planner.entered.wait(3)
    job.pause()
    assert job.pause_requested and job.state == "AG_PLANNING"
    with pytest.raises(ValueError):
        job.start("concurrent")
    planner.release.set()
    wait(job, "PAUSED")
    assert not job.adapters["codex"].prompts
    job.resume("include edge cases")
    wait(job, "DONE")
    assert "include edge cases" in job.adapters["codex"].prompts[0]
    assert len(planner.prompts) == 3


@pytest.mark.parametrize("closing", [False, True])
def test_stop_active_worker_and_close(job, closing):
    planner = job.adapters["agy"]
    planner.release.clear()
    job.start("cancel")
    assert planner.entered.wait(3)
    job.stop(closing=closing)
    wait(job, "STOPPED")
    assert job.cancel.is_set() and not job.history.list()
    assert not job.adapters["codex"].prompts
    with pytest.raises(ValueError):
        job.resume()
    if closing:
        with pytest.raises(ValueError):
            job.start("already closed")


def test_rate_error_stops_before_coding_and_resumes_same_step(job):
    now = [1_800_000_000.0]
    job.tracker.clock = lambda: now[0]

    def limit(_root):
        call = job.tracker.begin("agy", "task")
        until = job.tracker.feed(call, "HTTP 429 Retry-After: 60")
        raise Limited(until)

    job.adapters["agy"].actions.insert(0, limit)
    job.start("quota")
    wait(job, "QUOTA_WAIT")
    assert job.provider == "agy" and job.retry_at == now[0] + 60
    assert not job.adapters["codex"].prompts
    with pytest.raises(ValueError):
        job.resume()
    now[0] += 60
    job.resume()
    wait(job, "DONE")
    assert len(job.adapters["agy"].prompts) == 4


def test_manual_quota_calibration_blocks_before_cli_invocation(job):
    cfg = deepcopy(job.cfg)
    cfg["codex"]["limits"]["weekly"]["remaining"] = 0
    job.configure(cfg)
    job.start("quota")
    wait(job, "QUOTA_WAIT")
    assert job.provider == "codex" and not job.adapters["codex"].prompts
    cfg = deepcopy(job.cfg)
    cfg["codex"]["limits"]["weekly"]["remaining"] = 80
    job.configure(cfg)
    assert job.retry_at is None
    job.resume()
    wait(job, "DONE")
    assert len(job.adapters["agy"].prompts) == 3


@pytest.mark.parametrize("decision", ["APPROVED", "REVISE"])
def test_malformed_review_needs_explicit_judgment(job, decision):
    job.adapters["agy"].actions[1] = 'not JSON {"verdict":"APPROVED"}'
    job.start("malformed")
    wait(job, "MANUAL_REVIEW")
    assert not job.history.list()
    assert job.db.reviews(job.task_id)[0]["verdict"] == "UNPARSED"
    with pytest.raises(ValueError):
        job.judge("unknown")
    job.judge(decision, "human decision")
    wait(job, "DONE")
    review = job.db.reviews(job.task_id)[0]
    assert review["manual"] and review["verdict"] == decision
    assert job.round == (1 if decision == "APPROVED" else 2)
    if decision == "REVISE":
        assert "human decision" in job.adapters["codex"].prompts[1]


def test_max_rounds_requires_intervention(job):
    job.configure(dict(job.cfg, max_rounds=1))
    job.start("bounded")
    wait(job, "ERROR")
    assert "最大" in job.message and not job.history.list()
    assert job.round == 1 and len(job.adapters["codex"].prompts) == 1
    job.configure(dict(job.cfg, max_rounds=2))
    job.resume()
    wait(job, "DONE")
    assert job.round == 2


def test_manual_save_and_confirmed_restore(job):
    job.start("snapshot")
    wait(job, "DONE")
    name = job.manual("manual backup")
    meta = job.history.meta(name)
    assert meta["manual"] and meta["task_id"] != job.task_id
    assert job.db.reviews(meta["task_id"]) == job.db.reviews(job.task_id)
    write(99)(job.root)
    extra = job.root / "extra.txt"
    extra.write_text("after snapshot")
    with pytest.raises(ValueError):
        job.restore(name, False)
    assert extra.exists() and "99" in (job.root / "main.py").read_text()
    job.restore(name, True)
    assert job.state == "IDLE" and not job.task_id
    assert not extra.exists() and "30" in (job.root / "main.py").read_text()


def test_replaced_project_refused_before_second_stage(job):
    planner = job.adapters["agy"]
    planner.release.clear()
    job.start("boundary")
    assert planner.entered.wait(3)
    job.root.rename(job.root.with_name("old"))
    job.root.mkdir()
    planner.release.set()
    wait(job, "ERROR")
    assert not job.adapters["codex"].prompts and not job.history.list()


def test_concurrent_edit_invalidates_approval(job):
    def external_edit(root):
        write(91)(root)
        return APPROVE

    job.adapters["agy"].actions[1] = external_edit
    job.start("race")
    wait(job, "ERROR")
    assert not job.history.list()
    job.resume()
    wait(job, "DONE")
    assert "+timeout = 91" in job.adapters["agy"].prompts[-1]
    assert len(job.adapters["codex"].prompts) == 1


def test_manual_save_before_any_task_and_project_restriction(job):
    name = job.manual("before")
    assert job.history.meta(name)["manual"]
    other = job.root.with_name("other")
    other.mkdir()
    job.select(other)
    with pytest.raises(ValueError):
        job.restore(name, True)
    assert not list(other.iterdir())
    assert all(not adapter.prompts for adapter in job.adapters.values())


def test_hard_link_crossing_boundary_prevents_write(job):
    source = job.root.parent / "outside"
    source.write_text("protected")
    (job.root / "inside").hardlink_to(source)
    job.start("unsafe target")
    wait(job, "ERROR")
    assert not job.adapters["codex"].prompts
    assert source.read_text() == "protected"
    job.stop()
    assert job.state == "STOPPED"


def test_retry_after_partial_failure_keeps_original_baseline(job):
    def partial(root):
        write(71)(root)
        raise RuntimeError("interrupted before summary")

    job.adapters["codex"].actions.insert(0, partial)
    job.start("resume after failure")
    wait(job, "ERROR")
    assert "interrupted" in job.message and not job.history.list()
    job.resume("retry after partial edit")
    wait(job, "DONE")
    assert "retry after partial edit" in job.adapters["codex"].prompts[1]
    assert "-timeout = 5\n+timeout = 30" in job.db.diff(job.task_id, 2, "main.py")


def test_manual_comparison_to_previous_save(job):
    job.manual("before task")
    write(18)(job.root)
    meta = job.history.meta(job.manual("after local edit"))
    assert meta["changes"] == [{"path": "main.py", "status": "M"}]
    assert "+timeout = 18" in job.db.diff(meta["task_id"], 1, "main.py")


def test_manual_state_after_completed_job(job):
    job.start("update")
    wait(job, "DONE")
    write(42)(job.root)
    meta = job.history.meta(job.manual("another edit"))
    assert "+timeout = 42" in job.db.diff(meta["task_id"], 3, "main.py")
    assert "+timeout = 30" in job.db.diff(job.task_id, 2, "main.py")
    assert len(job.db.rounds(job.task_id)) == 2
