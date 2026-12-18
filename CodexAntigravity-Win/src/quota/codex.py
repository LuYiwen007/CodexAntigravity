"""Short-lived Codex stdio session. No conversation or model generation requests."""
import json

from adapters.base import environment


def _message(method, params, request=None):
    obj = {"method": method, "params": params}
    if request is not None:
        obj["id"] = request
    return json.dumps(obj, separators=(",", ":")) + "\n"


def read_account(process, exe, cwd, data, cancel, catalog=True):
    first = _message("initialize", {
        "clientInfo": {"name": "ca_orchestrator", "version": "1.1.0"},
        "capabilities": {"experimentalApi": False}}, 1)
    pending = {2, 3} if catalog else {2}
    answer = {"models": {}, "default": "", "limits": {}}

    def receive(channel, line):
        if channel != "out":
            return
        try:
            msg = json.loads(line)
        except (ValueError, RecursionError):
            return
        if not isinstance(msg, dict):
            return
        key = msg.get("id")
        result = msg.get("result") or {}
        if key == 1:
            if "error" in msg:
                raise RuntimeError("Codex 初始化失败，请核对 CLI 版本")
            return (_message("initialized", {}) +
                    _message("account/rateLimits/read", {"excludeResetCreditDetails": True}, 2) +
                    (_message("model/list", {}, 3) if catalog else ""))
        if key not in pending:
            return
        pending.remove(key)
        if key == 2:
            if "error" in msg:
                error = str(msg["error"]).lower()
                answer["error"] = ("Codex 需要登录" if any(s in error for s in (
                    "login", "authenticate", "unauthorized", "401", "sign in")) else "Codex 额度查询失败")
            else:
                limits = ((result.get("rateLimitsByLimitId") or {}).get("codex")
                          or result.get("rateLimits") or {})
                answer["limits"] = {k: limits[k] for k in ("primary", "secondary") if limits.get(k)}
        if key == 3:
            for row in result.get("data", []):
                name = row.get("model") or row.get("id")
                if not name or row.get("hidden"):
                    continue
                levels = [entry["reasoningEffort"] for entry in row.get("supportedReasoningEfforts", [])
                          if entry.get("reasoningEffort")]
                if levels:
                    answer["models"][name] = levels
                if row.get("isDefault"):
                    answer["default"] = name
        if not pending:
            return ""

    try:
        process.run([exe, "app-server", "--listen", "stdio://"], cwd, environment(data,"codex"),
                    first, receive, cancel, timeout=25, interactive=True)
    except TimeoutError:
        if 2 in pending:
            raise
    if cancel.is_set():
        raise InterruptedError
    if 2 in pending:
        raise RuntimeError("Codex 未返回账户信息")
    return answer
