"""Offline adapter tests. Test processes are finite, local Python fixtures only."""
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import subprocess
import sys
import threading

import pytest

from adapters.antigravity_adapter import Antigravity
from adapters.base import QuotaError, environment
from adapters.codex_adapter import Codex
from adapters.process import Process, _command
from quota.tracker import Tracker


WINDOWS = pytest.mark.skipif(os.name != 'nt', reason='Windows Job Objects and CMD')
PROMPT = '请核对中文与符号 × 😃\n含有 "引号" & | %NAME% ! < > ^\n'


@pytest.fixture
def work(tmp_path):
    data, root = tmp_path / 'app' / '测试数据', tmp_path / '目标 目录'
    data.mkdir(parents=True)
    root.mkdir()
    return data, root


def settings(effort='medium', model=''):
    return dict(model=model, effort=effort, effort_map={
        'light': 'low', 'medium': 'medium', 'high': 'high'})


@pytest.mark.parametrize('effort,expected', [('light', 'low'), ('medium', 'medium'), ('high', 'high')])
@pytest.mark.parametrize('model', ['', 'test-model'])
def test_parameter_mapping_and_stdin(work, effort, expected, model):
    data, _ = work
    cfg = settings(effort, model)
    codex_args, codex_input = Codex(data, None).build(cfg, PROMPT)
    assert codex_args[0] == 'exec' and codex_args[-1] == '-'
    assert {'--skip-git-repo-check', '--json', '--ephemeral', '--ignore-user-config',
            '--sandbox'} <= set(codex_args)
    assert codex_args[codex_args.index('--sandbox') + 1] == 'workspace-write'
    assert codex_args[codex_args.index('-c') + 1] == f'model_reasoning_effort={expected}'
    assert codex_input.rstrip('\n') == PROMPT.rstrip('\n')
    agy_args, agy_input = Antigravity(data, None).build(cfg, PROMPT)
    assert agy_args[agy_args.index('--effort') + 1] == expected
    for flag in ('--input-format', '--output-format'):
        assert agy_args[agy_args.index(flag) + 1] == 'stream-json'
    assert agy_args[agy_args.index('--mode') + 1] == 'plan'
    assert {'--sandbox', '--disable-slash-commands'} <= set(agy_args)
    profile = Path(agy_args[agy_args.index('--settings') + 1])
    assert profile.parent == data
    policy = json.loads(profile.read_text(encoding='utf-8', errors='replace'))
    assert policy['allowNonWorkspaceAccess'] is False
    assert 'write_file(*)' in policy['permissions']['deny']
    assert json.loads(agy_input) == {'event': 'user', 'message': {'content': PROMPT}}
    assert len(agy_input.splitlines()) == 1
    for args in (agy_args, codex_args):
        assert not any('请核对' in arg for arg in args)
        if model:
            assert args[args.index('--model') + 1] == model
        else:
            assert '--model' not in args


@pytest.mark.parametrize('provider,events,tokens', [
    (Codex, [
        {'type': 'thread.started', 'thread_id': 'fake'},
        {'type': 'item.completed', 'item': {'type': 'command_execution', 'text': 'ignore'}},
        {'type': 'item.completed', 'item': {'id': 'item_3', 'type': 'agent_message', 'text': '最终回复'}},
        {'type': 'turn.completed', 'usage': {'input_tokens': 25, 'cached_input_tokens': 12, 'output_tokens': 5}},
    ], 30),
    (Antigravity, [
        {'event': 'user', 'message': {'content': PROMPT}},
        {'event': 'result', 'result': {'status': 'SUCCESS', 'response': '最终回复', 'error': '',
                                        'usage': {'total_tokens': 111, 'input_tokens': 100, 'output_tokens': 11}}},
    ], 111),
])
def test_jsonl_and_help_cache(work, monkeypatch, provider, events, tokens):
    data, root = work
    meter = Tracker(data / 'usage.sqlite')
    adapter = provider(data, meter)
    log = data / 'raw.log'
    exe = str(data / 'mock.exe')
    Path(exe).touch()
    calls = []

    def fixture(args, cwd, env, payload, emit, cancel, timeout=None):
        calls.append(args)
        assert cwd == root
        assert env['PYTHONUTF8'] == '1'
        if args[1:] == adapter.help_args:
            emit('out', ' '.join(adapter.required) + '\n')
        else:
            assert '请核对' in payload
            emit('err', '非致命信息\n')
            emit('out', '{malformed\n')
            emit('out', '[]\n')
            for event in events:
                emit('out', json.dumps(event, ensure_ascii=False) + '\n')
        return 0

    monkeypatch.setattr(adapter.process, 'run', fixture)
    for _ in range(2):
        assert adapter.run(exe, root, settings(), PROMPT, log, threading.Event()) == '最终回复'
    assert len(calls) == 3 and calls[0] == [exe, *adapter.help_args]
    assert '[err] 非致命信息' in log.read_text(encoding='utf-8', errors='replace')
    usage = meter.stats(adapter.name, {})['5h']
    assert usage['calls'] == 2 and usage['tokens'] == 2 * tokens


@pytest.mark.parametrize('provider', [Codex, Antigravity])
def test_missing_flags_fail_before_prompt(work, monkeypatch, provider):
    data, root = work
    adapter = provider(data, None)
    invoked = []

    def help_only(args, cwd, env, payload, emit, cancel, timeout):
        invoked.append(payload)
        emit('out', '--model\n')
        return 0

    monkeypatch.setattr(adapter.process, 'run', help_only)
    with pytest.raises(RuntimeError, match='--sandbox'):
        adapter.run(sys.executable, root, settings(), PROMPT, data / 'raw', threading.Event())
    assert invoked == ['']


@pytest.mark.parametrize('provider,event,exc', [
    (Codex, {'type': 'turn.failed', 'error': {'message': '失败'}}, RuntimeError),
    (Antigravity, {'event': 'result', 'result': {'status': 'ERROR', 'error': '失败'}}, RuntimeError),
    (Antigravity, {'event': 'result', 'result': {'status': 'ERROR', 'error': 'RESOURCE_EXHAUSTED'}}, QuotaError),
])
def test_error_and_quota_events(work, monkeypatch, provider, event, exc):
    data, root = work
    meter = Tracker(data / 'usage.sqlite')
    adapter = provider(data, meter)
    monkeypatch.setattr(adapter, 'verify', lambda *args: None)

    def fixture(args, cwd, env, payload, emit, cancel):
        emit('out', json.dumps(event, ensure_ascii=False) + '\n')
        return 0

    monkeypatch.setattr(adapter.process, 'run', fixture)
    with pytest.raises(exc, match='失败|RESOURCE_EXHAUSTED'):
        adapter.run(sys.executable, root, settings(), PROMPT, data / 'log', threading.Event())
    assert meter.stats(adapter.name, {})['5h']['calls'] == 1


def test_unsafe_batch_arguments():
    for arg in ('trailing"', 'hello\nnext', '%TEMP%', '!ENV!'):
        with pytest.raises(ValueError):
            _command(['fake.cmd', arg], {})


@WINDOWS
@pytest.mark.parametrize('wrapper', ['.exe', '.cmd', '.bat'])
def test_hidden_utf8_process_in_spaced_path(work, monkeypatch, wrapper):
    data, root = work
    script = root / 'echo tool.py'
    script.write_text(
        "import ctypes, json, os, sys\n"
        "data = dict(console=ctypes.windll.kernel32.GetConsoleWindow(), cwd=os.getcwd(), "
        "payload=sys.stdin.read(), args=sys.argv[1:])\n"
        "print(json.dumps(data, ensure_ascii=False))\n"
        "sys.stderr.buffer.write('诊断'.encode('utf-8') + b'\\xff\\n')\n",
        encoding='utf-8', errors='replace')
    env = environment(data, 'codex')
    cmd = [sys.executable, str(script)]
    if wrapper != '.exe':
        shim = root / ('fake tool' + wrapper)
        env['TEST_PYTHON'] = sys.executable
        shim.write_bytes(b'@"%TEST_PYTHON%" "%~dp0echo tool.py" %*\r\n')
        # Some test sandboxes have "#!sandbox" in TEMP; this is deliberately
        # outside the allowed batch argument alphabet. Use the same file in cwd.
        cmd = [shim.name if '!' in str(root) or '%' in str(root) else str(shim)]
    real = subprocess.Popen
    opened = []

    def observe_call(*args, **kwargs):
        opened.append(kwargs)
        return real(*args, **kwargs)

    monkeypatch.setattr(subprocess, 'Popen', observe_call)
    output = {}
    code = Process().run(cmd + ['--model', 'example name'], root, env, PROMPT,
                         lambda stream, line: output.setdefault(stream, line), threading.Event(), timeout=10)
    assert len(opened) == 1
    launch = opened[0]
    assert launch['creationflags'] & subprocess.CREATE_NO_WINDOW
    assert launch['shell'] is False
    assert launch['encoding'] == 'utf-8' and launch['errors'] == 'replace'
    assert code == 0, output
    event = json.loads(output['out'])
    assert event['payload'] == PROMPT
    assert Path(event['cwd']) == root
    assert event['args'] == ['--model', 'example name']
    assert event['console'] == 0
    assert output['err'] == '诊断�\n'


@WINDOWS
@pytest.mark.parametrize('action,exception', [
    ('terminate', InterruptedError), ('quota', QuotaError),
])
def test_terminate_closes_job_including_descendants(work, action, exception):
    data, root = work
    # Wait on real process handles, avoiding PID reuse and timing-dependent sleeps.
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    script = root / 'parent.py'
    script.write_text(
        "import sys, subprocess, time\n"
        "child=subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(15)'], "
        "creationflags=subprocess.CREATE_NO_WINDOW)\n"
        "print(child.pid, flush=True)\n"
        "time.sleep(15)\n", encoding='utf-8', errors='replace')
    process = Process()
    cancel = threading.Event()
    handles = []

    def on_ready(channel, line):
        assert channel == 'out', line
        for pid in (process.pid, int(line)):
            handle = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
            assert handle
            handles.append(handle)
            assert kernel.WaitForSingleObject(handle, 0) == 258  # WAIT_TIMEOUT
        if action == 'quota':
            raise QuotaError('quota exceeded')
        cancel.set()
        process.kill()

    try:
        with pytest.raises(exception):
            process.run([sys.executable, str(script)], root, environment(data, 'codex'), '',
                        on_ready, cancel, timeout=10)
        assert process.pid is None and process.job is None
        assert len(handles) == 2
        assert all(kernel.WaitForSingleObject(h, 3000) == 0 for h in handles)
    finally:
        process.kill()
        for handle in handles:
            kernel.CloseHandle(handle)
