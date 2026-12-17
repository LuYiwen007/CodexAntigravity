import copy
import json
import threading
import time
from pathlib import Path

import pytest

from adapters.antigravity_adapter import Antigravity
from adapters.codex_adapter import Codex
from config import Settings, checked, levels, update_catalog
from orchestrator.state_machine import Machine
from quota.account import agy_models, agy_usage
from quota.codex import read_account
from quota.tracker import Tracker


def test_issued_rpc_calls_only_metadata(tmp_path):
    class Fake:
        def run(self, args, cwd, env, first, emit, cancel, **kwargs):
            assert args[1:] == ["app-server","--listen","stdio://"] and cwd == tmp_path
            assert kwargs["interactive"] is True and json.loads(first)["method"] == "initialize"
            batch = emit("out", '{"id":1,"result":{}}')
            assert [json.loads(s)["method"] for s in batch.splitlines()] == [
                "initialized","account/rateLimits/read","model/list"]
            assert emit("err","unrelated") is None
            emit("out",json.dumps({"id":3,"result":{"data":[
                {"model":"gpt-test","isDefault":True,"supportedReasoningEfforts":[
                    {"reasoningEffort":"high"},{"reasoningEffort":"persistent"}]}]}}))
            assert emit("out",json.dumps({"id":2,"result":{"rateLimits":{"primary":{
                "usedPercent":56,"resetsAt":time.time()+100,"windowDurationMins":300},
                "secondary":{"usedPercent":27,"resetsAt":time.time()+700,"windowDurationMins":10080}},
                "accountId":"never-store"}})) == ""
    result = read_account(Fake(),"codex.exe",tmp_path,tmp_path,threading.Event())
    assert result["models"] == {"gpt-test":["high","persistent"]}
    assert result["default"] == "gpt-test"
    assert "never-store" not in str(result)
    tracker = Tracker(tmp_path/"q.sqlite")
    assert tracker.publish("codex",result) == 2
    q = tracker.stats("codex",{})
    assert q["5h"]["remaining"] == 44 and q["weekly"]["remaining"] == 73
    assert q["weekly"]["calls"] == 0


def test_native_agy_groups_weekly_only(tmp_path):
    group = {"name":"Gemini Models","description":"Models within this group: Gemini 4 Hydrogen",
             "buckets":[{"window":"weekly","remaining_fraction":0.89231598,
                         "reset_time":"2099-12-24T11:43:35Z"}]}
    extra = {"name":"Another group","description":"Other models","buckets":[]}
    data = {"status":"SUCCESS","usage":{"total_tokens":0},"command":{"name":"usage","data":{"groups":[extra,group]}}}
    real = agy_usage(json.dumps(data),"gemini-4-hydrogen")
    assert real["group"] == "Gemini Models"
    with pytest.raises(RuntimeError):
        agy_usage(json.dumps(data),"unknown")
    meter = Tracker(tmp_path/"q.sqlite")
    meter.publish("agy",{"limits":{"5h":{"remainingPercent":9,"resetsAt":time.time()+100}}})
    meter.publish("agy",real)
    q = meter.stats("agy",{})
    assert q["weekly"]["remaining"] == pytest.approx(89.231598)
    assert q["weekly"]["source"] == "native"
    assert q["5h"]["remaining"] is None and q["5h"]["reset"] is None
    assert q["weekly"]["calls"] == 0
    meter.forget("agy")
    assert not meter.stats("agy",{})["synced"]


def test_real_model_variants_and_migration(tmp_path):
    catalog = agy_models("Fetching available models...\n" + "\n".join(
        "gemini-4-hydrogen-"+x+"\tGemini 4 Hydrogen ("+x.title()+")" for x in ("high","xhigh","medium","low")))
    cfg = Settings(tmp_path).config
    update_catalog("agy",cfg["agy"],catalog,"gemini-4-hydrogen")
    assert levels("agy",cfg["agy"]) == ["low","medium","high","xhigh"]
    assert "persistent" in levels("codex",cfg["codex"])
    cfg["codex"]["model"]="gpt-6-luna"
    assert "ultra" not in levels("codex",cfg["codex"])
    cfg["codex"]["effort"]="persistent"
    with pytest.raises(ValueError):
        checked(cfg)
    cfg["codex"]["effort"]="light"
    assert checked(cfg)["codex"]["effort"] == "low"
    cfg["codex"]["effort"]="max"
    cfg["agy"]["effort"]="xhigh"
    cfg=checked(cfg)
    args,_ = Antigravity(tmp_path,None).build(cfg["agy"], "demo")
    assert args[args.index("--effort")+1] == "xhigh"
    assert args[args.index("--model")+1] == "gemini-4-hydrogen"
    assert "model_reasoning_effort=max" in Codex(tmp_path,None).build(cfg["codex"], "demo")[0]
    for name, adapter in [("codex",Codex),("agy",Antigravity)]:
        cfg[name]["effort"]=""
        args,_ = adapter(tmp_path,None).build(cfg[name],"demo")
        assert not any("effort" in arg for arg in args)


def test_manual_sync_without_project_then_select_and_reopen(tmp_path,monkeypatch):
    data = tmp_path/"app/data"
    data.mkdir(parents=True)
    target = tmp_path/"project"
    target.mkdir()
    calls = []
    def fake(name, exe, root, data, model, cancel, catalog):
        calls.append((name,root))
        return {"limits":{"weekly":{"remainingPercent":72,"resetsAt":time.time()+500}},
                "models":{},"default":""}
    monkeypatch.setattr("orchestrator.state_machine.fetch",fake)
    m = Machine(data)
    assert not m.state()["root"] and not calls
    assert m.sync_quota()
    m.sync_thread.join(3)
    assert calls == [("codex",data),("agy",data)]
    assert m.state()["root"] == ""
    assert m.state()["quota"]["agy"]["weekly"]["remaining"] == 72
    with pytest.raises(ValueError, match="选择目标项目目录"):
        m.start("测试")
    calls.clear()
    m.select(str(target))
    m.sync_thread.join(3)
    assert calls == [("codex",target),("agy",target)]
    m.close()
    new = Machine(data)
    assert new.state()["quota"]["agy"]["weekly"]["remaining"] == 72
    assert len(calls)==2
    new.close()
