import json
import threading
import time

import pytest

import config
from adapters.antigravity_adapter import Antigravity
from adapters.codex_adapter import Codex
from quota import native
from quota.tracker import Tracker


@pytest.fixture
def data(tmp_path):
    return config.init_data(tmp_path.resolve() / "app")


def test_codex_actual_schema_uses_window_minutes():
    assert native.codex_windows(
        {
            "rateLimits": {
                "primary": {"usedPercent": 50, "windowDurationMins": 300, "resetsAt": 1797525414},
                "secondary": {
                    "usedPercent": 26,
                    "windowDurationMins": 10080,
                    "resetsAt": 1798075915,
                },
            }
        }
    ) == {"5h": {"used": 50, "reset": 1797525414}, "weekly": {"used": 26, "reset": 1798075915}}
    assert not native.codex_windows(
        {"rateLimits": {"primary": {"usedPercent": 22, "windowDurationMins": 180}}}
    )


def test_ag_bucket_fraction_and_missing_5h():
    event = {
        "command": {
            "data": {
                "groups": [
                    {
                        "name": "Gemini Models",
                        "buckets": [
                            {
                                "window": "weekly",
                                "remaining_fraction": 0.9670343995,
                                "reset_time": "2026-12-24T11:43:35Z",
                            }
                        ],
                    }
                ]
            }
        }
    }
    output = native.agy_windows(event)
    assert set(output) == {"weekly"}
    assert output["weekly"]["used"] == pytest.approx(3.29656005)
    assert output["weekly"]["reset"] == 1798112615
    event["command"]["data"]["groups"].append(
        {
            "name": "Other",
            "buckets": [{"window": "weekly", "remaining_fraction": 0}],
            "description": "Models: abc",
        }
    )
    assert not native.agy_windows(event)
    assert native.agy_windows(event, "abc")["weekly"]["used"] == 100


@pytest.mark.parametrize("kind", [Codex, Antigravity])
def test_all_supported_efforts_and_auto(data, kind):
    name = kind.provider
    instance = kind(data, None)
    cfg = config.load(data)
    options = config.catalog(data)
    for level in ["", *options[name][""]]:
        cfg[name]["effort"] = level
        config.validate(cfg, options)
        args, _ = instance.arguments(cfg[name], "hi")
        if name == "codex":
            assert ("-c" in args) == bool(level)
            if level:
                assert f'model_reasoning_effort="{level}"' in args
        else:
            assert ("--effort" in args) == bool(level)
            if level:
                assert args[args.index("--effort") + 1] == level


def test_legacy_and_incompatible_levels(data):
    cfg = config.load(data)
    cfg["codex"].update(effort="light", effort_map={"light": "low"})
    config.save(data, cfg)
    assert config.load(data)["codex"]["effort"] == "low"
    cfg["codex"].update(model="gpt-6.2-astra", effort="persistent")
    with pytest.raises(ValueError):
        config.save(data, cfg)
    cfg["codex"].update(model="gpt-6-luna", effort="max")
    config.save(data, cfg)
    assert config.load(data)["codex"]["model"] == "gpt-6-luna"


def test_codex_rpc_handshake(monkeypatch):
    def run(argv, root, env, content, cancel, handler, **kwargs):
        assert kwargs["dialogue"] and json.loads(content)["method"] == "initialize"
        messages = handler('{"id":0,"result":{}}', False)
        assert [json.loads(x)["method"] for x in messages.splitlines()] == [
            "initialized",
            "account/rateLimits/read",
            "model/list",
        ]
        assert not handler(
            '{"id":2,"result":{"data":[{"model":"native","isDefault":true,"supportedReasoningEfforts":[{"reasoningEffort":"low"}]}]}}',
            False,
        )
        assert handler(
            '{"id":1,"result":{"rateLimits":{"primary":{"windowDurationMins":300,"usedPercent":3}}}}',
            False,
        )

    monkeypatch.setattr(native, "stream", run)
    windows, levels = native.codex_read([], None, {}, lambda: False)
    assert levels == {"native": ["low"], "": ["low"]} and windows["5h"]["used"] == 3


def test_refresh_cache_account_isolation_and_cancel(monkeypatch, data):
    root = data.parent / "project"
    root.mkdir()
    cfg = config.load(data)
    tracker = Tracker(data / "quota.sqlite")
    m = native.Monitor(data, tracker)
    started = threading.Event()
    calls = []

    def query(data, name, provider, selected, cancel):
        calls.append(name)
        assert selected == root
        if len(calls) > 2:
            started.set()
            while not cancel():
                time.sleep(0.01)
            raise InterruptedError
        return {"weekly": {"used": 100, "reset": time.time() + 90}}, {}

    monkeypatch.setattr(native, "read", query)
    m.refresh(root, cfg)
    for thread in m.threads.values():
        thread.join(2)
    assert not any(t.is_alive() for t in m.threads.values())
    assert sorted(calls) == ["agy", "codex"]
    m.refresh(root, cfg)
    assert not any(t.is_alive() for t in m.threads.values())
    assert not tracker.blocked_until("codex", {})

    def status():
        return {p: tracker.status(p, {}) for p in cfg if p in config.PROVIDERS}

    q = status()
    native.Monitor(data, tracker).view(cfg, q)
    assert q["agy"]["weekly"]["used"] == 100 and q["agy"]["5h"]["source"] == "未提供"
    cfg["agy"]["quota_account"] = "task"
    q = status()
    m.view(cfg, q)
    assert q["agy"]["weekly"]["used"] is None
    m.refresh(root, cfg, True)
    assert started.wait(1)
    m.close()
    assert not any(t.is_alive() for t in m.threads.values())
