import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from quota import tracker


NOW = 1_800_000_000
FIVE = 5 * 3600
WEEK = 7 * 86400


@pytest.fixture
def meter(tmp_path, monkeypatch):
    monkeypatch.setattr(tracker.time, "time", lambda: NOW)
    return tracker.Tracker(tmp_path / "usage.sqlite3")


def test_rolling_boundaries_and_caps(meter):
    for offset, tokens in ((WEEK, 500), (WEEK - 5, 50), (FIVE, 40), (15, 15), (2, 10)):
        meter.record("codex", tokens, NOW - offset)
    cfg = {"5h": {"calls": 2}, "weekly": {"tokens": 100}}
    info = meter.stats("codex", cfg)
    assert info["5h"] == dict(calls=2, tokens=25, remaining=0, reset=NOW + FIVE - 15, source="local")
    assert info["weekly"] == dict(calls=4, tokens=115, remaining=0, reset=NOW + 5, source="local")
    assert info["blocked_until"] == NOW + FIVE - 15
    later = meter.stats("codex", cfg, NOW + FIVE - 15)
    assert later["blocked_until"] == 0
    assert later["5h"]["remaining"] == 50
    assert later["weekly"]["remaining"] == 35
    assert meter.stats("agy", {})["5h"]["remaining"] is None
    assert meter.stats("agy", {})["5h"]["calls"] == 0


def test_multiple_calls_must_expire_and_restart(meter):
    for n in (5, 4, 2):
        meter.record("agy", 50, NOW - n)
    reopened = tracker.Tracker(meter.path)
    stats = reopened.stats("agy", {"5h": {"tokens": 100}})
    assert stats["blocked_until"] == NOW + FIVE - 4
    assert stats["5h"]["tokens"] == 150
    assert reopened.stats("agy", {}, NOW + WEEK)["weekly"]["calls"] == 0


def test_manual_calibration_and_expiry(meter):
    meter.record("agy", 27, NOW - 600)
    cfg = {"5h": {"calls": 10, "tokens": 100, "remaining": 39, "at": NOW - 120}}
    assert meter.stats("agy", cfg)["5h"]["remaining"] == 39
    meter.record("agy", 15)
    assert meter.stats("agy", cfg)["5h"]["remaining"] == 24
    meter.record("agy", 26)
    info = meter.stats("agy", cfg)
    assert info["5h"]["source"] == "manual"
    assert info["blocked_until"] == NOW - 120 + FIVE
    later = meter.stats("agy", cfg, NOW - 120 + FIVE)
    assert later["5h"]["source"] == "local"
    assert later["blocked_until"] == 0
    assert later["5h"]["remaining"] == 59


def test_codex_telemetry_and_native_reset(meter):
    event = {"type": "event_msg", "payload": {"type": "token_count", "rate_limits": {
        "primary": {"window_minutes": 300, "used_percent": 100, "resets_at": NOW + 30},
        "secondary": {"window_minutes": 10080, "used_percent": 69.5, "resets_at": NOW + 88888},
    }}}
    assert not meter.observe("codex", json.dumps(event))
    assert not meter.observe("codex", json.dumps({"type": "turn.completed", "usage": {
        "input_tokens": 500, "output_tokens": 50, "cached_input_tokens": 300, "reasoning_output_tokens": 25,
    }}))
    meter.record("codex", 2)
    cfg = {"5h": {"remaining": 88, "at": NOW - 60}}
    stats = meter.stats("codex", cfg)
    assert stats["5h"]["source"] == "native"
    assert stats["weekly"]["remaining"] == 30.5
    assert stats["5h"]["tokens"] == 550
    assert stats["blocked_until"] == NOW + 30
    assert meter.stats("codex", {}, NOW + 30)["blocked_until"] == 0
    assert meter.observe("codex", '{"type":"error","message":"You’ve hit your usage limit."}')
    assert meter.stats("codex", {})["blocked_until"] == NOW + 30
    meter.clear("codex")
    assert meter.stats("codex", {})["blocked_until"] == NOW + 30


def test_agy_native_result_and_usage_cleared_between_calls(meter):
    event = {"event": "result", "result": {
        "status": "SUCCESS", "response": "Review quota exceeded handling.", "error": "",
        "usage": {"input_tokens": 30384, "output_tokens": 4, "thinking_tokens": 0,
                  "cache_read_tokens": 0, "total_tokens": 30388}
    }}
    assert not meter.observe("agy", json.dumps(event))
    meter.record("agy", 1)
    meter.record("agy", 25)
    assert meter.stats("agy", {})["5h"]["tokens"] == 30388 + 25
    event["result"] = {"status": "ERROR", "error": "RESOURCE_EXHAUSTED. Retry in 20s."}
    assert meter.observe("agy", json.dumps(event))
    assert meter.stats("agy", {})["blocked_until"] == NOW + 20


@pytest.mark.parametrize("line,delay", [
    ('{"type":"turn.failed","error":{"message":"Rate limit exceeded","retry_after":27}}', 27),
    ('{"type":"error","code":429,"message":"Too Many Requests"}', 300),
    ("ERROR: quota exceeded. Retry-After: 125", 125),
    ("Rate-limit exceeded, try again in 3 minutes", 180),
    ("You have exceeded your quota, try again in 1h20m45s", 4845),
    ('{"type":"rate_limit_error","retry_after":77}', 77),
    ("[ERROR] 429 RESOURCE_EXHAUSTED: retry in 450ms", 0.45),
    ("额度已耗尽，请在15分钟后重试", 900),
])
def test_reactive_wait_is_persistent_provider_specific_and_clearable(meter, line, delay):
    assert meter.observe("agy", line)
    other = tracker.Tracker(meter.path)
    assert other.stats("agy", {})["blocked_until"] == pytest.approx(NOW + delay, abs=0.001)
    assert other.stats("codex", {})["blocked_until"] == 0
    assert other.stats("agy", {}, NOW + delay)["blocked_until"] == 0
    other.clear("agy")
    assert meter.stats("agy", {})["blocked_until"] == 0


def test_quoted_content_never_stops_task(meter):
    for line in (
        '{"type":"item.completed","item":{"text":"HTTP 429 quota exceeded","error":"rate limit"}}',
        '{"type":"message","content":"Rate limit exceeded"}',
        '{"type":"turn.failed","error":{"message":"bad credentials"}}',
        '{"verdict":"REVISE","summary":"quota exceeded"}',
        '{"type":"error","message":"quota exceeded"',
        "建议：请补充 quota exceeded 和 rate limit 测试。",
        "rate limit handling is covered",
        "Error: syntax failed",
    ):
        assert meter.observe("agy", line) == ""
    assert meter.stats("agy", {})["blocked_until"] == 0


def test_thread_safe_calls(meter):
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda n: meter.record("codex", n), range(20)))
    assert meter.stats("codex", {})["5h"]["tokens"] == sum(range(20))
