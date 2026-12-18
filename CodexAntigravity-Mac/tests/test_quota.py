import pytest

from quota.tracker import WINDOWS, Tracker


@pytest.fixture
def quota(tmp_path):
    now = [1_800_000_000.0]
    return Tracker(tmp_path / "quota.db", lambda: now[0]), now


def test_rolling_windows_and_estimates(quota):
    tracker, now = quota
    tracker.begin("codex", "12345")
    tracker.begin("agy", "other")
    now[0] += 10
    call = tracker.begin("codex", "12345678")
    tracker.feed(
        call, {"type": "item.completed", "item": {"type": "agent_message", "text": "text"}}
    )
    caps = {"5h": {"calls": 2}, "weekly": {"tokens": 20}}
    view = tracker.status("codex", caps)
    assert view["5h"]["calls"] == 2
    assert view["weekly"]["tokens"] == 5
    assert view["weekly"]["used"] == 25
    assert tracker.blocked_until("codex", caps) == now[0] - 10 + WINDOWS["5h"]
    now[0] += WINDOWS["5h"] - 10
    assert tracker.blocked_until("codex", caps) is None
    view = tracker.status("codex", caps)
    assert view["5h"]["calls"] == 1 and view["weekly"]["calls"] == 2
    now[0] += WINDOWS["weekly"] - WINDOWS["5h"]
    assert tracker.status("codex", caps)["weekly"]["calls"] == 1
    now[0] += 10
    assert tracker.status("codex", caps)["weekly"]["tokens"] == 0
    assert tracker.status("agy", {})["weekly"]["used"] is None


def test_provider_usage_and_step_deduplication(quota):
    tracker, _ = quota
    call = tracker.begin("codex", "example")
    tracker.feed(
        call,
        {
            "type": "turn.completed",
            "usage": {"input_tokens": 1000, "output_tokens": 123, "cached_input_tokens": 50},
        },
    )
    assert tracker.status("codex", {})["weekly"]["tokens"] == 1123
    call = tracker.begin("agy", "example")
    for index, total in [(1, 8), (1, 11), (1, 11), (2, 100)]:
        tracker.feed(
            call,
            {
                "event": "step_update",
                "step_update": {
                    "step_index": index,
                    "state": "DONE",
                    "step_type": "agent_response",
                    "usage": {"total_tokens": total},
                },
            },
        )
    assert tracker.status("agy", {})["weekly"]["tokens"] == 111


def test_calibration_counts_only_calls_since_the_change(quota):
    tracker, now = quota
    tracker.begin("codex", "prior")
    caps = {"5h": {"calls": 10, "remaining": 30}, "weekly": {"remaining": 83}}
    tracker.calibrate("codex", caps)
    tracker.begin("codex", "new")
    assert tracker.status("codex", caps)["5h"]["used"] == 80
    now[0] += 10
    caps["weekly"]["remaining"] = 80
    tracker.calibrate("codex", caps)
    view = Tracker(tracker.path, tracker.clock).status("codex", caps)
    assert view["5h"]["used"] == 80 and view["weekly"]["used"] == 20
    now[0] += WINDOWS["5h"]
    assert tracker.status("codex", caps)["5h"]["used"] == 0
    caps["weekly"]["remaining"] = 0
    tracker.calibrate("codex", caps)
    assert tracker.blocked_until("codex", caps) == now[0] + WINDOWS["weekly"]


def test_native_windows_and_expiration(quota):
    tracker, now = quota
    call = tracker.begin("codex", "example")
    native = {
        "payload": {
            "rate_limits": {
                "primary": {"window_minutes": 300, "used_percent": 100, "resets_at": now[0] + 20},
                "secondary": {
                    "window_minutes": 10080,
                    "used_percent": 34,
                    "resets_at": now[0] + 100,
                },
            }
        }
    }
    tracker.feed(call, native)
    assert tracker.status("codex", {})["weekly"]["used"] == 34
    assert tracker.blocked_until("codex", {}) == now[0] + 20
    now[0] += 21
    assert tracker.blocked_until("codex", {}) is None
    assert tracker.status("codex", {})["5h"]["used"] is None
    assert tracker.native("agy", {"weekly": {"remainingPercent": 19}})
    assert tracker.status("agy", {})["weekly"]["used"] == 81
    assert not tracker.native("agy", {"primary": {"window_minutes": 1, "used_percent": 100}})
    assert not tracker.native("agy", {"opaque": {"remaining": 0}})


@pytest.mark.parametrize(
    "event,seconds",
    [
        ({"type": "turn.failed", "error": {"code": "rate_limit_exceeded", "retry_after": 12}}, 12),
        ({"event": "error", "error": "RESOURCE_EXHAUSTED"}, 300),
        ({"type": "error", "error": {"code": 429, "retry_after_seconds": 30}}, 30),
        ({"type": "error", "message": "You've hit your usage limit."}, 300),
        ("HTTP 429 Too Many Requests, Retry-After: 19", 19),
        ("Quota exceeded; try again in 4m 3s", 243),
        ("Usage limit reached. Retry in 3.5 seconds", 3.5),
    ],
)
def test_rate_error_cooldown_is_durable_and_per_provider(quota, event, seconds):
    tracker, now = quota
    call = tracker.begin("agy", "example")
    assert tracker.feed(call, event) == now[0] + seconds
    tracker = Tracker(tracker.path, tracker.clock)
    assert tracker.blocked_until("agy", {}) == now[0] + seconds
    assert tracker.blocked_until("codex", {}) is None
    now[0] += seconds
    assert tracker.blocked_until("agy", {}) is None


def test_ignore_mentions_in_normal_stream(quota):
    tracker, _ = quota
    call = tracker.begin("codex", "example")
    for message in [
        "Completed review of line 429",
        {
            "type": "item.completed",
            "item": {"type": "agent_message", "text": "Test 429 quota exceeded."},
        },
        {"event": "step_update", "step_update": {"text_delta": "rate limit"}},
        {"type": "turn.completed", "usage": {"input_tokens": 429}},
        {"type": "error", "message": "Invalid credentials"},
    ]:
        assert tracker.feed(call, message) is None
    assert not tracker.blocked_until("codex", {})


def test_expired_native_telemetry_does_not_revive_older_calibration(quota):
    tracker, now = quota
    caps = {"5h": {"remaining": 0}}
    tracker.calibrate("codex", caps)
    now[0] += 1
    tracker.native("codex", {"5h": {"used_percent": 90, "resets_at": now[0] + 5}})
    assert tracker.status("codex", caps)["5h"]["used"] == 90
    now[0] += 6
    assert tracker.blocked_until("codex", caps) is None
