import json
import sqlite3
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from adapters.antigravity_adapter import Antigravity
from adapters.base import QuotaError
from main import Bridge
from orchestrator.routing import resolve
from orchestrator.state_machine import Machine
from storage.db import DB
from test_flow import m, settled, GOOD


@pytest.mark.parametrize("command,mode",[
    ("只让 Codex 做，不要调用 Antigravity", "codex"),
    ("这次仅使用 Antigravity 执行", "agy"),
    ("不用 Codex，改文件", "agy"),
    ("让 Codex 单独进行操作", "codex"),
    ("只要 agy 进行回复", "agy"),
    ("@Codex 帮我分析问题", "codex"),
    ("请只交给 AG 执行", "agy"),
    ("Codex 不要参与，由 Antigravity 处理", "agy"),
    ("Use only Codex for this job", "codex"),
    ("Antigravity only", "agy"),
    ("不要轮回对话，给 Codex", "codex"),
    ("请协作分析 Codex 和 Antigravity 的设置", "auto"),
    ("把下面代码作为示例\n\x60\x60\x60\n只用 Codex\n\x60\x60\x60", "auto"),
])
def test_resolve(command,mode):
    assert resolve(command)==mode


def test_clashing_instructions_never_launch(m):
    with pytest.raises(ValueError):
        m.start("只让 Codex 做，只让 Antigravity 做")
    assert not m.adapters["agy"].calls


@pytest.mark.parametrize("who,other", [("codex","agy"),("agy","codex")])
def test_one_agent_once(m,who,other):
    m.paths[other]=""
    m.tracker.publish(other,{"limits":{"weekly":{"remainingPercent":0}}})
    m.start("只让 "+who+" 处理本任务",other)
    assert settled(m)=="DONE",m.error
    assert [c[0] for c in m.adapters[who].calls]==[who]
    assert not m.history.list()
    assert "额度已用完" in m.state()["alerts"][0]
    assert ("Codex" if other=="codex" else "Antigravity") in m.state()["alerts"][0]
    assert m.db.changes(m.task_id)[0]["round"]==1


def test_followup_only_in_same_project_and_reopen(m,tmp_path):
    a=m.root
    b=tmp_path/"second"
    b.mkdir()
    m.start("项目一的内容","codex")
    assert settled(m)=="DONE"
    first=m.task_id
    m.select(b)
    assert not m.task_id
    m.start("其他项目","agy")
    assert settled(m)=="DONE"
    second=m.task_id
    m.select(a)
    assert m.task_id==first
    m.append("只用 Codex 作答","auto")
    assert settled(m)=="DONE"
    latest=m.task_id
    context=m.adapters["codex"].calls[-1][1]
    assert "项目一的内容" in context and "其他项目" not in context
    assert len(m.db.chats()["items"])==2
    assert len(m.db.timeline(latest,thread=True)["items"])==4
    assert len(m.db.timeline(latest)["items"])==2
    m.new_chat()
    assert not m.task_id and m.root==a
    n=Machine(m.data,m.adapters)
    n.open_chat(second)
    assert not n.root and n.task_id==second
    with pytest.raises(ValueError):
        n.append("不可执行")
    n.select(b)
    assert n.task_id==second and n.root==b
    n.select(a)
    assert n.task_id==latest and n.mode=="codex"
    n.close()


def test_paused_reroute(m):
    ag=m.adapters["agy"]
    ag.wait.clear()
    m.start("设计")
    assert ag.enter.wait(5)
    m.pause()
    ag.wait.set()
    assert settled(m)=="PAUSED"
    m.append("从现在只允许 Codex 操作，停止轮回")
    assert settled(m)=="DONE"
    assert [c[0] for c in ag.calls]==["agy","codex"]
    assert len(m.db.chats()["items"])==1


def test_named_quota_pause_and_override(m):
    m.tracker.publish("agy",{"limits":{"weekly":{"remainingPercent":0}}})
    m.start("开始任务")
    assert settled(m)=="QUOTA_WAIT"
    msg=m.db.timeline(m.task_id)["items"][-1]
    assert msg["role"]=="system" and "Antigravity" in msg["body"] and "额度已用完" in msg["body"]
    m.append("只让 Codex 处理")
    assert settled(m)=="DONE"
    assert [c[0] for c in m.adapters["codex"].calls]==["codex"]


def test_reactive_quota(m):
    m.adapters["codex"].replies=[QuotaError("429")]
    m.start("只用 Codex")
    assert settled(m)=="QUOTA_WAIT"
    assert "Codex 的额度已用完" in m.db.timeline(m.task_id)["items"][-1]["body"]


def test_legacy_schema_without_snapshot(tmp_path):
    data=tmp_path/"app/data"
    data.mkdir(parents=True)
    tid="a"*32
    folder=data/"tasks"/tid
    folder.mkdir(parents=True)
    root=tmp_path/"test"
    root.mkdir()
    with sqlite3.connect(data/"tasks.sqlite") as db:
        db.executescript("""CREATE TABLE tasks(id TEXT PRIMARY KEY);
        CREATE TABLE messages(id INTEGER PRIMARY KEY AUTOINCREMENT,task_id TEXT,role TEXT,
        phase TEXT,round INTEGER,body TEXT,time TEXT,raw TEXT);""")
        db.execute("INSERT INTO tasks VALUES (?)",(tid,))
        for role,body,raw in [("user","历史内容",""),("agy","记录","test.log")]:
            db.execute("INSERT INTO messages(task_id,role,body,time,raw) VALUES (?,?,?,?,?)",
                       (tid,role,body,datetime.now().isoformat(),raw))
    (folder/"test.log").write_text("[out] "+json.dumps(dict(event="init",init=dict(cwd=str(root)))),encoding="utf-8")
    n=Machine(data,{})
    assert not n.root
    assert n.db.chats()["items"][0]["root"]==str(root)
    assert n.db.timeline(tid,thread=True)["items"][0]["body"]=="历史内容"
    n.close()


def test_expiry_and_snapshot_independence(m):
    m.start("历史任务","codex")
    assert settled(m)=="DONE"
    tid=m.task_id
    m.snapshot("存档")
    assert settled(m)=="DONE"
    copy=m.history.list()[0]["task_id"]
    assert len(m.db.chats()["items"])==1
    m.new_chat()
    with m.db.connect() as db:
        db.execute("UPDATE tasks SET updated=?",((datetime.now()-timedelta(days=31)).isoformat(),))
    m._prune()
    assert not m.db.chats()["items"]
    assert not m.db.folder(tid).exists()
    assert m.db.timeline(copy)["items"]


def test_record_locations_copy_and_restore(m,tmp_path):
    m.start("保留历史","codex")
    assert settled(m)=="DONE"
    m.snapshot("记录")
    assert settled(m)=="DONE"
    (m.data/"logs"/"app.log").write_text("app",encoding="utf-8")
    m.tracker.record("codex",12)
    old=m.storage()["paths"]
    paths={k:str(tmp_path/k) for k in old}
    for p in paths.values():
        Path(p).mkdir()
    m.save_storage(paths)
    assert Path(paths["logs"],"app.log").read_text(encoding="utf-8")=="app"
    assert Path(old["chats"],"tasks.sqlite").is_file()
    assert m.db.folder(m.task_id).parent.parent==Path(paths["chats"])
    n=Machine(m.data,m.adapters)
    assert n.storage()["paths"]==paths
    assert n.db.chats()["items"][0]["title"]=="保留历史"
    assert len(n.history.list())==1
    assert n.state()["quota"]["codex"]["5h"]["tokens"]==12
    assert n.db.raw(n.db.timeline(m.task_id)["items"][1]["id"])["text"].startswith("中文")
    with pytest.raises(ValueError):
        n.select(paths["history"])
    n.close()
    Path(paths["logs"]).rename(tmp_path/"oldLog")
    assert "运行日志" in m.state()["storage_error"]
    n=Machine(m.data,m.adapters)
    assert not Path(paths["logs"]).exists()
    assert "运行日志" in Bridge(n).call("state")["data"]["storage_error"]
    target=tmp_path/"newLog"
    target.mkdir()
    n.save_storage({**paths,"logs":str(target)})
    assert not n.storage()["error"] and n.db.chats()["items"]
    n.close()


@pytest.mark.parametrize("bad",["", "relative", "missing", "file","project","occupied"])
def test_reject_invalid_location(m,bad,tmp_path):
    f=tmp_path/"file"
    f.touch()
    p=tmp_path/"nonempty"
    p.mkdir()
    (p/"original").touch()
    value={"missing":str(tmp_path/"missing"),"file":str(f),"project":str(m.root),"occupied":str(p)}.get(bad,bad)
    original=m.storage()["paths"]
    result=Bridge(m).call("save_storage",{"paths":{**original,"chats":value}})
    assert not result["ok"] and "聊天记录" in result["error"]
    assert m.storage()["paths"]==original and (p/"original").exists()


def test_solo_command_is_scoped(m):
    cli=Antigravity(m.data,None)
    cfg=m.settings.config["agy"]
    args,_=cli.build({**cfg,"_solo":True},"demo")
    assert "accept-edits" in args and "--sandbox" in args
    rules=json.loads(Path(args[args.index("--settings")+1]).read_text(encoding="utf-8"))
    assert not rules["allowNonWorkspaceAccess"]
    assert "command(*)" in rules["permissions"]["deny"]
    assert "write_file(*)" not in rules["permissions"]["deny"]
    assert "plan" in cli.build(cfg,"demo")[0]


def test_tick_is_lightweight_and_does_not_repeat(m,monkeypatch):
    calls=[]
    def fetch(name,exe,root,data,model,cancel,catalog):
        calls.append((name,catalog))
        return {"limits":{},"models":{},"default":""}
    monkeypatch.setattr("orchestrator.state_machine.fetch",fetch)
    m.live=True
    m.state(tick=True)
    for t in m.pollers.values():
        t.join(4)
    m.state(tick=True)
    assert sorted(calls)==[("agy",False),("codex",False)]
    m.last_attempt=time.time()-5
    m.state(tick=True)
    for t in m.pollers.values():
        t.join(4)
    assert len(calls)==4


def test_slow_query_does_not_hold_other_provider(m,monkeypatch):
    import threading
    waiting=threading.Event()
    release=threading.Event()
    calls=[]
    def fetch(name,*args):
        calls.append(name)
        if name=="agy":
            waiting.set()
            release.wait(6)
        return {"limits":{},"models":{},"default":""}
    monkeypatch.setattr("orchestrator.state_machine.fetch", fetch)
    m.live=True
    try:
        m.state(tick=True)
        assert waiting.wait(4)
        m.pollers["codex"].join(4)
        m.last_attempt=time.time()-5
        status=m.state(tick=True)
        assert status["syncing"] and not status["catalog_sync"]
        m.pollers["codex"].join(4)
        assert calls.count("codex")==2 and calls.count("agy")==1
        assert m.refresh_due == {"agy"}
    finally:
        release.set()
    m.pollers["agy"].join(7)
    assert calls.count("agy")==2 and not m.refresh_due


def test_alert_on_missing_storage_at_startup(m):
    folder=m.data/"history"
    folder.rename(m.data/"missing_history")
    n=Machine(m.data,m.adapters)
    try:
        assert "项目快照" in n.state()["storage_error"]
        assert not folder.exists()
        (m.data/"missing_history").rename(folder)
        n.save_storage(n.storage()["paths"])
        assert not n.state().get("storage_error")
    finally:
        n.close()
