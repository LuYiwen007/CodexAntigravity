"""Configuration and Finder-safe executable discovery. Never source user startup scripts."""

import json
import os
import re
import sys
from pathlib import Path

import yaml

from diff.fs_diff import exclusions, safe

DATA = Path.home() / "Library/Application Support/CodexAntigravityOrchestrator"
RESOURCES = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1]))
PROVIDERS = ("codex", "agy")


def init_data(data=DATA):
    if data.is_symlink() or data.resolve() != data:
        raise ValueError("不允许将应用数据目录重定向至其他位置")
    data.mkdir(mode=0o700, parents=True, exist_ok=True)
    data.chmod(0o700)
    for folder in (
        "bin",
        "runs",
        "runtime",
        "runtime/codex",
        "runtime/codex/.codex",
        "runtime/agy",
        "history",
    ):
        safe(data, folder).mkdir(mode=0o700, exist_ok=True)
    return data


def system_path(data=DATA):
    # Finder has a minimal PATH. Ignore relative entries and never evaluate .zprofile.
    paths = [
        str(data / "bin"),
        "/opt/homebrew/bin",
        "/usr/local/bin",
        str(Path.home() / ".local/bin"),
        "/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS",
        "/Applications/Codex.app/Contents/Resources",
        "/usr/bin",
        "/bin",
        "/usr/sbin",
        "/sbin",
    ]
    paths.extend(p for p in os.environ.get("PATH", "").split(":") if p.startswith("/"))
    return ":".join(dict.fromkeys(paths))


def executable(provider, cfg, path):
    if provider not in PROVIDERS:
        raise ValueError("未知服务")
    manual = cfg["path"].strip()
    candidates = (
        [Path(manual).expanduser()] if manual else [Path(x) / provider for x in path.split(":")]
    )
    for p in candidates:
        if ".git" in (part.casefold() for part in p.parts):
            continue
        if p.is_absolute() and p.name == provider and p.is_file() and os.access(p, os.X_OK):
            if p.resolve().name.lower() in ("git", "git-shell"):
                continue
            return str(p)
    return ""


# Verified on this build host. The CLI model catalog can narrow/extend these lists.
CODEX_LEVELS = {
    "gpt-6.3-astra": ["low", "medium", "high", "xhigh", "max", "ultra", "persistent"],
    "gpt-6.2-astra": ["low", "medium", "high", "xhigh", "max", "ultra"],
    "gpt-6.2-sol": ["low", "medium", "high", "xhigh", "max", "ultra"],
    "gpt-6.1-terra": ["low", "medium", "high", "xhigh", "max", "ultra"],
    "gpt-6.1-sol": ["low", "medium", "high", "xhigh", "max", "ultra"],
    "gpt-6-astra": ["low", "medium", "high", "xhigh", "max", "ultra"],
    "gpt-6-sol": ["low", "medium", "high", "xhigh", "max", "ultra"],
    "gpt-6-luna": ["low", "medium", "high", "xhigh", "max"],
    "gpt-5.6-luna": ["low", "medium", "high", "xhigh", "max"],
}
AGY_LEVELS = ["none", "low", "medium", "high", "xhigh", "max"]


def levels(entries):
    return list(
        dict.fromkeys(
            v for v in entries if isinstance(v, str) and re.fullmatch("[a-z0-9_-]{1,32}", v)
        )
    )


def catalog(data):
    result = {"codex": dict(CODEX_LEVELS), "agy": {"": list(AGY_LEVELS)}}
    # The locally probed default is gpt-6.3-astra. An unknown custom model gets no override.
    result["codex"][""] = list(CODEX_LEVELS["gpt-6.3-astra"])
    for provider in PROVIDERS:
        path = safe(data, provider + "-capabilities.json")
        if path.exists():
            try:
                saved = json.loads(path.read_text("utf-8"))
                for name, entries in saved.items():
                    if isinstance(entries, list) and levels(entries):
                        result[provider][name] = levels(entries)
            except (ValueError, AttributeError, OSError):
                pass
    return result


def validate(cfg, capabilities=None):

    if type(cfg["max_rounds"]) is not int or not 1 <= cfg["max_rounds"] <= 100:
        raise ValueError("最大轮次必须为 1–100 的整数")
    if not isinstance(cfg["excludes"], list) or not all(
        isinstance(x, str) for x in cfg["excludes"]
    ):
        raise ValueError("请检查排除列表")
    exclusions(cfg["excludes"])
    for name in PROVIDERS:
        p = cfg[name]
        if p["path"] and (
            not Path(p["path"]).expanduser().is_absolute() or Path(p["path"]).name != name
        ):
            raise ValueError(f"请填写以 /{name} 结尾的可执行文件绝对路径")
        if p.get("effort") == "light":
            p["effort"] = "low"
        p.pop("effort_map", None)
        if p.setdefault("quota_account", "local") not in ("local", "task"):
            raise ValueError("无效的额度来源")
        if not re.fullmatch("[a-z0-9_-]{0,32}", p["effort"]):
            raise ValueError("未知推理档位")
        if not isinstance(p["models"], list) or (
            p["model"]
            and p["model"] not in p["models"]
            and p["model"] not in ((capabilities or {}).get(name, {}))
            and capabilities is not None
        ):
            raise ValueError("所选模型不在列表中")
        if any(
            not isinstance(x, str)
            or not x.strip()
            or x.startswith("-")
            or not x.isprintable()
            or len(x) > 150
            for x in [*p["models"], *([p["model"]] if p["model"] else [])]
        ):
            raise ValueError("请检查模型名称")
        if capabilities:
            options = capabilities[name]
            supported = options.get(p["model"] if name == "codex" else "", [])
            if p["effort"] and p["effort"] not in supported:
                raise ValueError("所选模型没有声明支持该推理档位，请使用默认档位")
        for key in ("5h", "weekly"):
            win = p["limits"][key]
            for k in ("calls", "tokens"):
                if type(win[k]) is not int or not 0 <= win[k] <= 10**15:
                    raise ValueError("限额上限须为非负整数")
            if win["remaining"] is not None and not 0 <= win["remaining"] <= 100:
                raise ValueError("剩余配额应在 0% 到 100% 之间")
    return cfg


def save(data, cfg):
    validate(cfg, catalog(data))
    tmp = safe(data, "providers.yaml.tmp")
    tmp.write_text(yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False), encoding="utf-8")
    tmp.replace(safe(data, "providers.yaml"))


def load(data):
    path = safe(data, "providers.yaml")
    if not path.exists():
        save(data, yaml.safe_load((RESOURCES / "config/providers.default.yaml").read_text("utf-8")))
    return validate(yaml.safe_load(path.read_text("utf-8")))
