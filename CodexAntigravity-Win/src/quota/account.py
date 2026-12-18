"""Native, read-only provider queries. Do not parse auth files or issue AI prompts."""
import json
import re
import time

from adapters.antigravity_adapter import Antigravity
from adapters.process import Process
from quota.codex import read_account
from quota.tracker import _timestamp, _num


# Adapter.verify keys successful help checks by executable path and file mtime.
# Share only these keys. Each quota query has its own cancellable process.
_verified = set()


def agy_models(text):
    models = {}
    for line in text.splitlines():
        model_id, sep, label = line.strip().partition("\t")
        if not sep or not re.fullmatch(r"[\w./:-]+", model_id):
            continue
        suffix = re.search(r"-(none|low|medium|high|xhigh|max)$", model_id, re.I)
        if suffix and label.strip().lower().endswith("(" + suffix[1].lower() + ")"):
            base = model_id[:suffix.start()]
            models.setdefault(base, []).append(suffix[1].lower())
        else:
            models.setdefault(model_id, [])
    return models


def _id(text):
    return re.sub("[^a-z0-9]", "", text.lower())


def agy_usage(text, model):
    """agy 1.5.32 returns command.data.groups[].buckets[], not Codex rateLimits."""
    parsed = json.loads(text)
    if parsed.get("status") != "SUCCESS":
        raise RuntimeError("Antigravity 用量查询失败")
    groups = parsed.get("command", {}).get("data", {}).get("groups", [])
    if not groups:
        raise RuntimeError("Antigravity 未返回分组额度")
    matches = [g for g in groups if model and _id(model) in _id(g.get("description", ""))]
    if len(groups) == 1:
        group = groups[0]
    elif len(matches) == 1:
        group = matches[0]
    else:
        raise RuntimeError("需选择有明确额度分组的 Antigravity 模型")
    limits = {}
    for bucket in group.get("buckets", []):
        raw = _id(str(bucket.get("window", "")))
        window = {"weekly":"weekly", "week":"weekly", "7d":"weekly",
                  "5h":"5h", "fivehour":"5h", "fivehours":"5h",
                  "5hour":"5h", "5hours":"5h", "fivehourly":"5h"}.get(raw)
        if not window and re.search(r"\b5[ -]*(?:h|hours?)\b", bucket.get("name",""), re.I):
            window = "5h"
        fraction = _num(bucket.get("remaining_fraction"))
        reset = _timestamp(bucket.get("reset_time"))
        if window and fraction is not None and fraction <= 1:
            limits[window] = {"remainingPercent": fraction * 100, "resetsAt": reset}
    return {"limits":limits, "group":group.get("name", ""), "models":{}, "default":""}


def fetch(provider, exe, cwd, data, model, cancel, catalog=True):
    if not exe:
        raise RuntimeError("未找到 CLI")
    if provider == "codex":
        result = read_account(Process(), exe, cwd, data, cancel, catalog)
        if result.get("error"):
            raise RuntimeError(result["error"])
        return result
    client = Antigravity(data, None)
    client.checked = _verified
    rc, text = client.utility(exe, cwd, ["usage", "--json"], cancel, 25)
    if rc:
        if re.search(r"sign in|not signed in|login", text, re.I):
            raise RuntimeError("Antigravity 需要登录")
        raise RuntimeError("Antigravity 额度查询失败")
    result = agy_usage(text, model)
    if catalog:
        try:
            rc, text = client.utility(exe, cwd, ["models"], cancel, 20)
            if not rc:
                result["models"] = agy_models(text)
                if len(result["models"]) == 1:
                    result["default"] = next(iter(result["models"]))
        except InterruptedError:
            raise
        except OSError:
            pass
    return result
