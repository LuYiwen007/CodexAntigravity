"""Bounded CLI telemetry parsing and persistent rolling usage windows.

The orchestrator runs at most one invocation per provider. Stream unprefixed
lines to observe(), then record() exactly once, also on failure/cancellation.
No active polling, network request, or direct reading of CLI profiles.
"""

import json
import math
import re
import sqlite3
import threading
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path


WINDOWS = {"5h": 5 * 3600, "weekly": 7 * 86400}
_LIMIT = re.compile(
    r"\brate[ _-]?limit(?:ed|s|[ _-](?:reached|exceeded))?\b"
    r"|\b(?:quota|usage[ _-]limit|request[ _-]limit)[ _-](?:has been )?(?:exhausted|exceeded|reached|depleted)\b"
    r"|\b(?:exceeded|reached|hit|out of) (?:your |the )?(?:current )?(?:usage limit|quota|rate limit)\b"
    r"|\b(?:too many requests|resource_exhausted|insufficient_quota|usage_limit_reached|rate_limit_error|429)\b"
    r"|(?:配额|额度|限额|用量)(?:已)?(?:耗尽|用尽|用完|不足|超限|超出|达到上限)|请求过于频繁", re.I)
_DIAGNOSTIC = re.compile(
    r"^(?:\d{4}-\d\d-\d\d\S*\s+)?(?:(?:\[[^\]]{1,40}\]\s*)?\[?(?:error|warn|failed|fatal|http|api error|rpc error|错误)"
    r"|(?:you|you've|you’ve) (?:have )?(?:hit|exceeded|reached)|(?:unexpected )?status 429"
    r"|429\b|too many requests|resource_exhausted|insufficient_quota|quota[ _-]|rate[ _-]?limit(?:ed|[ _-](?:reached|exceeded)|:|$)"
    r"|usage[ _-]limit|(?:配额|额度|限额|用量|请求过于频繁))", re.I)
_RETRY = re.compile(
    r"(?:retry[ _-]?after|retry(?: again)? in|try again in|resets? in|retrydelay|请在)"
    r"""["'\s:=]*""", re.I)
_INTERVAL = re.compile(
    r"\s*(\d{1,8}(?:\.\d+)?)\s*(ms|days?|d|hours?|h|minutes?|mins?|m|seconds?|s|小时|分钟|秒)?", re.I)
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def _num(value):
    try:
        n = float(value)
        if math.isfinite(n) and 0 <= n <= 10**14:
            return n
    except (ValueError, TypeError, OverflowError):
        pass
    return None


def _timestamp(value):
    n = _num(value)
    if n is not None:
        return n / 1000 if n > 10**11 else n
    try:
        return datetime.fromisoformat(str(value)).timestamp()
    except (ValueError, OverflowError, OSError):
        return 0


def _delay(text):
    match = _RETRY.search(text)
    if not match:
        return 0
    seconds = 0
    for _ in range(4):  # e.g. "1d 2h30m20s"
        match = _INTERVAL.match(text, match.end())
        if not match:
            break
        amount, unit = float(match[1]), (match[2] or "").lower()
        factor = 0.001 if unit == "ms" else {
            "d": 86400, "h": 3600, "小": 3600, "m": 60, "分": 60
        }.get(unit[:1], 1)
        seconds += amount * factor
        if not unit:
            break
    return min(seconds, 30 * 86400)


def _dict(value):
    return value if isinstance(value, dict) else {}


def _usage(event):
    # Cached input and reasoning output are subsets of their respective totals.
    info = _dict(event.get("info"))
    usage = _dict(info.get("total_token_usage") or event.get("usage")
                  or event.get("usageMetadata") or event.get("stats"))
    if not usage and event.get("type") in ("usage", "token_count"):
        usage = event
    total = _num(usage.get("total_tokens", usage.get("totalTokenCount")))
    if total is not None:
        return int(total)
    for incoming, outgoing in (("input_tokens", "output_tokens"),
                               ("prompt_tokens", "completion_tokens"),
                               ("promptTokenCount", "candidatesTokenCount"),
                               ("input", "output")):
        if incoming in usage or outgoing in usage:
            n = (_num(usage.get(incoming)) or 0) + (_num(usage.get(outgoing)) or 0)
            if n:
                return int(n)
    return None


def _limits(event, now):
    limits = _dict(event.get("rate_limits") or event.get("rateLimits") or event.get("limits"))
    if not limits and (event.get("type") == "rate_limits" or "5h" in event or "weekly" in event):
        limits = event
    for key, item in limits.items():
        item = _dict(item)
        minutes = _num(item.get("window_minutes", item.get("windowDurationMins")))
        window = {300: "5h", 10080: "weekly"}.get(minutes) if minutes is not None else {
            "5h": "5h", "weekly": "weekly", "primary": "5h", "secondary": "weekly"
        }.get(key)
        if not window:
            continue
        remaining = _num(item.get("remaining_percent", item.get("remainingPercent")))
        used = _num(item.get("used_percent", item.get("usedPercent")))
        if remaining is None and used is not None:
            remaining = max(0, 100 - used)
        if remaining is None or remaining > 100:
            continue
        reset = _timestamp(item.get("resets_at") or item.get("reset_at") or item.get("resetsAt"))
        if not reset:
            reset = now + (_num(item.get("reset_after_seconds")) or WINDOWS[window])
        if reset > now:
            yield window, remaining, reset


def _error(event):
    # Never inspect tool output, quoted prompts or review comments as errors.
    kind = str(event.get("type") or event.get("event") or "").lower()
    if kind in ("agent_message", "message", "item.completed", "item.started", "tool_result"):
        return ""
    err = event.get("error")
    failed = str(event.get("status", "")).lower() in ("error", "failed", "429")
    if not (err or event.get("is_error") or failed
            or kind in ("error", "turn.failed", "response.failed", "rate_limit_error")
            or event.get("code") in (429, "429")):
        return ""
    parts = [kind, event.get("code", ""), event.get("status", ""), event.get("message", ""), err or ""]
    if event.get("is_error"):
        parts.append(event.get("result", ""))
    if failed and not err:
        parts.append(event.get("response", ""))
    return " ".join(str(p) for p in parts if p != "")[:4096]


class Tracker:
    def __init__(self, db_path: Path):
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._tokens = {}
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS quota_calls(provider TEXT, ts REAL, tokens INTEGER);
                CREATE INDEX IF NOT EXISTS quota_idx ON quota_calls(provider, ts);
                CREATE TABLE IF NOT EXISTS quota_wait(provider TEXT PRIMARY KEY, until REAL);
                CREATE TABLE IF NOT EXISTS quota_native(provider TEXT, window TEXT,
                    remaining REAL, reset REAL, ts REAL, PRIMARY KEY(provider, window));
                CREATE TABLE IF NOT EXISTS quota_poll(provider TEXT PRIMARY KEY, ts REAL, label TEXT);
            """)

    def publish(self, provider, result):
        """Replace the entire set atomically. Metadata requests are never billable calls."""
        now = time.time()
        rows = list(_limits({"limits": result["limits"]}, now))
        with self._lock, closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DELETE FROM quota_native WHERE provider=?", (provider,))
            db.executemany("INSERT INTO quota_native VALUES(?,?,?,?,?)",
                           [(provider, *r, now) for r in rows])
            db.execute("INSERT OR REPLACE INTO quota_poll VALUES(?,?,?)",
                       (provider, now, result.get("group","")))
        return len(rows)

    def forget(self, provider):
        with self._lock, closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DELETE FROM quota_native WHERE provider=?", (provider,))
            db.execute("DELETE FROM quota_poll WHERE provider=?", (provider,))

    def observe(self, provider, line: str) -> str:
        """Return a pause reason only for a quota failure, never for ordinary prose."""
        line = _ANSI.sub("", line[:131072]).strip()
        if not line:
            return ""
        now = time.time()
        event = {}
        if line.startswith(("{", "[")) and not _DIAGNOSTIC.match(line):
            try:
                event = _dict(json.loads(line))
            except (ValueError, RecursionError):
                return ""
            if event.get("type") == "event_msg":
                event = _dict(event.get("payload"))
            elif event.get("event") == "result" and isinstance(event.get("result"), dict):
                event = event["result"]
            usage = _usage(event)
            if usage is not None:
                with self._lock:
                    self._tokens[provider] = usage
            limits = list(_limits(event, now))
            if limits:
                with self._lock, closing(sqlite3.connect(self.path)) as db, db:
                    db.executemany("INSERT OR REPLACE INTO quota_native VALUES (?,?,?,?,?)",
                                   [(provider, *limit, now) for limit in limits])
            diagnostic = _error(event)
        else:
            diagnostic = line[:4096] if _DIAGNOSTIC.match(line) else ""
        if not diagnostic or not _LIMIT.search(diagnostic):
            return ""
        err = _dict(event.get("error"))
        until = _timestamp(err.get("resets_at") or event.get("resets_at")
                           or err.get("reset_at") or event.get("reset_at"))
        delay = (_num(err.get("retry_after")) or _num(event.get("retry_after"))
                 or _num(err.get("retry_after_seconds")) or _num(event.get("retry_after_seconds"))
                 or _delay(diagnostic))
        if delay:
            until = now + min(delay, 30 * 86400)
        suffix = ""
        with self._lock, closing(sqlite3.connect(self.path)) as db, db:
            if until <= now:
                native = db.execute("SELECT MAX(reset) FROM quota_native WHERE provider=? "
                                    "AND remaining<=0 AND reset>?", (provider, now)).fetchone()[0]
                until = native or now + 300
                if not native:
                    suffix = "（未提供重置时间，暂估 5 分钟后可重试）"
            db.execute("INSERT OR REPLACE INTO quota_wait VALUES (?,?)", (provider, until))
        return f"已触发限额{suffix} · {diagnostic[:300]}"

    def record(self, provider, tokens, now=None):
        now = time.time() if now is None else now
        with self._lock, closing(sqlite3.connect(self.path)) as db, db:
            actual = self._tokens.pop(provider, None)
            amount = actual if actual is not None else int(_num(tokens) or 0)
            db.execute("INSERT INTO quota_calls VALUES (?,?,?)", (provider, now, amount))
            db.execute("DELETE FROM quota_calls WHERE ts<=?", (now - WINDOWS["weekly"],))
            db.execute("DELETE FROM quota_native WHERE reset<=?", (now,))
            db.execute("DELETE FROM quota_wait WHERE until<=?", (now,))

    def clear(self, provider):
        """Explicit retry clears only a reactive wait, preserving usage and caps."""
        with self._lock, closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DELETE FROM quota_wait WHERE provider=?", (provider,))

    def stats(self, provider, config: dict, now=None):
        now = time.time() if now is None else now
        with self._lock, closing(sqlite3.connect(self.path)) as db:
            row = db.execute("SELECT until FROM quota_wait WHERE provider=? AND until>?",
                             (provider, now)).fetchone()
            result = {"blocked_until": row[0] if row else 0}
            poll = db.execute("SELECT ts,label FROM quota_poll WHERE provider=?", (provider,)).fetchone()
            result.update(synced=poll[0] if poll else 0, group=poll[1] if poll else "")
            for name, seconds in WINDOWS.items():
                item, blocked = self._window(db, provider, name, seconds, config.get(name, {}), now)
                result[name] = item
                result["blocked_until"] = max(result["blocked_until"], blocked)
        return result

    @staticmethod
    def _window(db, provider, name, seconds, cfg, now):
        args = provider, now - seconds, now
        where = " FROM quota_calls WHERE provider=? AND ts>? AND ts<=?"
        calls, tokens, first = db.execute(
            "SELECT COUNT(*), COALESCE(SUM(tokens),0), MIN(ts)" + where, args).fetchone()
        reset = first + seconds if first is not None else None
        cap_calls, cap_tokens = _num(cfg.get("calls")), _num(cfg.get("tokens"))

        def used(count, total):
            ratios = []
            if cap_calls:
                ratios.append(100 * count / cap_calls)
            if cap_tokens:
                ratios.append(100 * total / cap_tokens)
            return max(ratios, default=0)

        fraction = used(calls, tokens)
        remaining = max(0, 100 - fraction) if cap_calls or cap_tokens else None
        source, blocked = "local", 0
        if fraction >= 100:
            # Find the first *usable* instant if several calls must expire.
            count, total = calls, tokens
            for ts, n in db.execute("SELECT ts, tokens" + where + " ORDER BY ts", args):
                count, total = count - 1, total - n
                if used(count, total) < 100:
                    blocked = reset = ts + seconds
                    break

        native = db.execute("SELECT remaining,reset,ts FROM quota_native WHERE provider=? "
                            "AND window=? AND reset>?", (provider, name, now)).fetchone()
        at, manual = _timestamp(cfg.get("at")), _num(cfg.get("remaining"))
        calibrated = manual is not None and now - seconds < at <= now
        if native and (not calibrated or native[2] >= at):
            remaining, reset, source = native[0], native[1], "native"
        elif calibrated:
            delta = db.execute("SELECT COUNT(*), COALESCE(SUM(tokens),0)" + where,
                               (provider, at, now)).fetchone()
            remaining = max(0, min(100, manual) - used(*delta))
            reset, source = at + seconds, "manual"
        if remaining == 0:
            blocked = max(blocked, reset or 0)
        return dict(calls=calls, tokens=tokens, remaining=remaining, reset=reset, source=source), blocked
