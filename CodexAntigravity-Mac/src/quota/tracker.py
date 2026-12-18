"""Quota telemetry and local rolling windows. No prompt text is stored here."""

from __future__ import annotations

import math
import re
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

WINDOWS = {"5h": 5 * 3600, "weekly": 7 * 86400}
DEFAULT_RETRY = 300
_RATE_ERROR = re.compile(
    r"\b(?:rate[ _-]?limit(?:ed|ing|s)?(?:[ _-]?(?:exceeded|reached))?"
    r"|(?:usage|credit)[ _-]?limit[ _-]?(?:reached|exceeded)"
    r"|(?:insufficient[ _-]?quota|quota[ _-]?(?:exceeded|exhausted))"
    r"|(?:hit|reached|exceeded) (?:your |the )?(?:usage limit|quota)"
    r"|exhausted your capacity|quota[ _-]?error|resource[ _-]?exhausted|too many requests"
    r"|(?:http(?:/\d(?:\.\d)?)?|status(?: code)?|error|code)[:= ]+429)\b|^\s*429\b"
    r"|超出配额|(?:配额|额度)(?:已)?(?:耗尽|用完)",
    re.IGNORECASE,
)


def _number(value):
    try:
        n = float(value)
        return n if math.isfinite(n) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _epoch(value):
    n = _number(value)
    if n is not None:
        return n / 1000 if n > 10**11 else n
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except (ValueError, OverflowError, OSError):
            pass


def _dict(value):
    return value if isinstance(value, dict) else {}


def _retry(event, now):
    # Model prose, shell command output and code snippets are not provider errors.
    if isinstance(event, str):
        text = event[:4096]
        error = {}
    else:
        kind = str(event.get("type") or event.get("event") or "").lower()
        payload = _dict(event.get("payload"))
        raw = event.get("error") or payload.get("error")
        error = _dict(raw)
        status = event.get("status") or event.get("code")
        if not (
            raw
            or "error" in kind
            or "failed" in kind
            or str(status) == "429"
            or _RATE_ERROR.search(str(status))
            or event.get("is_error")
        ):
            return None
        code = error.get("code") or error.get("status") or status
        text = " ".join(
            str(v)[:4096]
            for v in (
                f"code {code}",
                raw,
                event.get("message"),
                event.get("result"),
                payload.get("message"),
                kind,
            )
        )
        error = {**event, **error}
    if not _RATE_ERROR.search(text):
        return None
    for key in ("resets_at", "reset_at", "retry_at", "resetTime"):
        when = _epoch(error.get(key))
        if when and when > now:
            return when
    for key in ("retry_after_seconds", "retry_after", "retryAfter", "resets_in_seconds"):
        delay = _number(error.get(key))
        if delay and delay > 0:
            return now + delay
    hint = re.search(
        r"(?:retry[-_ ]?after|try again in|retry in|retryDelay|reset(?:s)? in)"
        r"""[\s'":=]+([\d.]+(?:\s*(?:ms|hours?|minutes?|seconds?|[dhms])\s*(?:[\d.]+)?)*)""",
        text,
        re.IGNORECASE,
    )
    if hint:
        amount = hint.group(1).lower()
        units = {"ms": 0.001, "s": 1, "m": 60, "h": 3600, "d": 86400}
        pairs = re.findall(r"(\d+(?:\.\d+)?)\s*(ms|[dhms])", amount)
        seconds = sum(float(n) * units[u] for n, u in pairs) if pairs else _number(amount)
        if seconds and math.isfinite(seconds) and seconds > 0:
            return now + seconds
    return now + DEFAULT_RETRY


def _rates(event, now):
    for obj in (event, _dict(event.get("payload")), _dict(event.get("msg"))):
        data = _dict(obj.get("rate_limits") or obj.get("rateLimits") or obj)
        for name, span in (
            ("primary", "5h"),
            ("secondary", "weekly"),
            ("5h", "5h"),
            ("weekly", "weekly"),
        ):
            row = _dict(data.get(name))
            minutes = _number(row.get("window_minutes", row.get("windowDurationMins")))
            if minutes is not None:
                span = {300: "5h", 10080: "weekly"}.get(minutes)
            if not span:
                continue
            used = _number(row.get("used_percent", row.get("usedPercent")))
            remaining = _number(row.get("remaining_percent", row.get("remainingPercent")))
            if used is None and remaining is not None:
                used = 100 - remaining
            if used is None or not 0 <= used <= 100:
                continue
            reset = _epoch(row.get("resets_at") or row.get("resetsAt") or row.get("reset_at"))
            if reset is None:
                reset = now + WINDOWS[span]
            if reset > now:
                yield span, used, reset


def _usage(event):
    """Return (step index or None for call total, observed tokens, estimated output bytes)."""
    step = _dict(event.get("step_update"))
    payload = _dict(event.get("payload") or event.get("msg"))
    info = _dict(payload.get("info") or event.get("info"))
    usage = _dict(event.get("usage") or info.get("total_token_usage") or step.get("usage"))
    key = str(step["step_index"]) if step.get("usage") and "step_index" in step else None
    tokens = _number(usage.get("total_tokens"))
    if tokens is None:
        tokens = sum(_number(usage.get(k)) or 0 for k in ("input_tokens", "output_tokens"))
    text = step.get("text_delta")
    item = _dict(event.get("item"))
    if event.get("type") == "item.completed" and item.get("type") == "agent_message":
        text = item.get("text")
    size = len(text.encode("utf-8", "replace")) if isinstance(text, str) else 0
    return key, int(tokens) if 0 < tokens < 10**15 else None, size


class Tracker:
    def __init__(self, db_path: Path, clock=time.time):
        self.path = Path(db_path)
        self.clock = clock
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._db() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS calls(
                    id INTEGER PRIMARY KEY AUTOINCREMENT, provider TEXT, ts REAL, bytes INTEGER, actual INTEGER);
                CREATE INDEX IF NOT EXISTS recent ON calls(provider, ts);
                CREATE TABLE IF NOT EXISTS steps(
                    id INTEGER REFERENCES calls(id) ON DELETE CASCADE, step TEXT, tokens INTEGER,
                    PRIMARY KEY(id, step));
                CREATE TABLE IF NOT EXISTS native_rates(
                    provider TEXT, span TEXT, observed REAL, used REAL, reset REAL, PRIMARY KEY(provider, span));
                CREATE TABLE IF NOT EXISTS calibration(
                    provider TEXT, span TEXT, observed REAL, remaining REAL, cursor INTEGER, PRIMARY KEY(provider, span));
                CREATE TABLE IF NOT EXISTS cooldown(provider TEXT PRIMARY KEY, retry REAL);
            """)

    @contextmanager
    def _db(self):
        db = sqlite3.connect(self.path)
        try:
            db.execute("PRAGMA foreign_keys=ON")
            with db:
                yield db
        finally:
            db.close()

    def begin(self, provider: str, input_text: str) -> int:
        now = self.clock()
        with self._db() as db:
            db.execute("DELETE FROM calls WHERE ts<=?", (now - WINDOWS["weekly"],))
            return db.execute(
                "INSERT INTO calls(provider,ts,bytes) VALUES(?,?,?)",
                (provider, now, len(input_text.encode("utf-8", "replace"))),
            ).lastrowid

    def native(self, provider: str, event: dict) -> bool:
        now = self.clock()
        rates = list(_rates(_dict(event), now))
        if not rates:
            return False
        with self._db() as db:
            self._record(db, provider, rates, now)
        return True

    @staticmethod
    def _record(db, provider, rates, now):
        db.executemany(
            "INSERT OR REPLACE INTO native_rates VALUES(?,?,?,?,?)",
            [(provider, span, now, used, reset) for span, used, reset in rates],
        )

    def feed(self, call_id: int, event: dict | str) -> float | None:
        now = self.clock()
        retry = _retry(event, now)
        rates = list(_rates(_dict(event), now))
        key, tokens, size = _usage(_dict(event))
        if not (retry or rates or tokens or size):
            return None
        with self._db() as db:
            row = db.execute("SELECT provider FROM calls WHERE id=?", (call_id,)).fetchone()
            if not row:
                return retry
            provider = row[0]
            if key is not None and tokens:
                db.execute("INSERT OR REPLACE INTO steps VALUES(?,?,?)", (call_id, key, tokens))
                tokens = db.execute(
                    "SELECT sum(tokens) FROM steps WHERE id=?", (call_id,)
                ).fetchone()[0]
            if size or tokens:
                db.execute(
                    "UPDATE calls SET bytes=bytes+?, actual=coalesce(?,actual) WHERE id=?",
                    (size, tokens, call_id),
                )
            self._record(db, provider, rates, now)
            if retry:
                retry = max([retry] + [r for _, u, r in rates if u >= 100])
                db.execute(
                    "INSERT INTO cooldown VALUES(?,?) ON CONFLICT(provider) "
                    "DO UPDATE SET retry=max(retry,excluded.retry)",
                    (provider, retry),
                )
            return retry

    def calibrate(self, provider: str, limits: dict):
        now = self.clock()
        with self._db() as db:
            cursor = db.execute("SELECT coalesce(max(id),0) FROM calls").fetchone()[0]
            for span in WINDOWS:
                remaining = limits.get(span, {}).get("remaining")
                db.execute(
                    """INSERT INTO calibration VALUES(?,?,?,?,?) ON CONFLICT(provider,span)
                    DO UPDATE SET observed=excluded.observed, remaining=excluded.remaining, cursor=excluded.cursor
                    WHERE calibration.remaining IS NOT excluded.remaining""",
                    (provider, span, now, remaining, cursor),
                )

    @staticmethod
    def _percent(cfg, calls, tokens):
        fractions = [
            used / cap
            for used, cap in ((calls, cfg.get("calls")), (tokens, cfg.get("tokens")))
            if cap and cap > 0
        ]
        return max(fractions) * 100 if fractions else None

    def status(self, provider: str, limits: dict) -> dict:
        now = self.clock()
        result = {}
        with self._db() as db:
            for span, duration in WINDOWS.items():
                cfg = limits.get(span, {})
                q = (
                    "SELECT count(*),coalesce(sum(coalesce(actual,(bytes+3)/4)),0),min(ts) "
                    "FROM calls WHERE provider=? AND ts>? AND id>?"
                )
                calls, tokens, first = db.execute(q, (provider, now - duration, 0)).fetchone()
                used = self._percent(cfg, calls, tokens)
                source = "本地估算" if used is not None else "待校准"
                reset = first + duration if first is not None else None
                native = db.execute(
                    "SELECT observed,used,reset FROM native_rates WHERE provider=? AND span=?",
                    (provider, span),
                ).fetchone()
                manual = db.execute(
                    "SELECT observed,remaining,cursor FROM calibration "
                    "WHERE provider=? AND span=? AND observed>? AND remaining IS NOT NULL",
                    (provider, span, now - duration),
                ).fetchone()
                if native and (not manual or native[0] >= manual[0]):
                    # Expired telemetry returns to local estimates. Don't revive
                    # an even older, possibly exhausted manual reading.
                    if native[2] > now:
                        _, used, reset = native
                        source = "CLI"
                elif manual:
                    stamp, remaining, cursor = manual
                    n, t, _ = db.execute(q, (provider, now - duration, cursor)).fetchone()
                    used = 100 - remaining + (self._percent(cfg, n, t) or 0)
                    reset = stamp + duration
                    source = "手动校准"
                result[span] = {
                    "calls": calls,
                    "tokens": tokens,
                    "source": source,
                    "reset": reset,
                    "used": min(100, max(0, used)) if used is not None else None,
                }
        return result

    def blocked_until(self, provider: str, limits: dict) -> float | None:
        now = self.clock()
        with self._db() as db:
            row = db.execute(
                "SELECT retry FROM cooldown WHERE provider=? AND retry>?", (provider, now)
            ).fetchone()
        blocked = [row[0]] if row else []
        for view in self.status(provider, limits).values():
            if view["used"] == 100 and view["reset"] and view["reset"] > now:
                blocked.append(view["reset"])
        return max(blocked, default=None)
