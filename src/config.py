"""应用私有配置。选择项目和执行任务均不写入 CLI 全局配置。"""
import copy
import os
import re
import sys
from pathlib import Path

import yaml

# Leave BASE_DIR blank for public distribution.
# Configure your local installation directory (e.g. r"D:\CodexAntigravityOrchestrator")
# or set the CODEX_AGY_BASE environment variable before launching.
BASE_DIR = ""
_raw_base = os.getenv("CODEX_AGY_BASE", "").strip() or BASE_DIR.strip()
BASE = Path(_raw_base) if _raw_base else Path()
DATA = BASE / "data"
BUNDLE = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1]))
PROVIDERS = ("codex", "agy")
EFFORTS = {
    "codex": ("low", "medium", "high", "xhigh", "max", "ultra", "persistent"),
    "agy": ("none", "low", "medium", "high", "xhigh", "max"),
}
MODEL_RE = re.compile(r'[\w][\w ./:()+-]{0,150}')


def levels(name, provider):
    model = provider["model"] or provider.get("default_model", "")
    return provider.get("model_efforts", {}).get(model, [])


def update_catalog(name, provider, models, default_model=""):
    """Refresh advertised levels while retaining manually entered model names."""
    if not models:
        return
    cleaned = {}
    for name_id, supported in models.items():
        if isinstance(name_id, str) and MODEL_RE.fullmatch(name_id):
            cleaned[name_id] = [x for x in EFFORTS[name] if x in supported]
    if not cleaned:
        return
    manual = [x for x in provider["models"] if x not in provider.get("model_efforts", {})]
    provider["models"] = list(dict.fromkeys([*cleaned, *manual]))
    if provider["model"] and provider["model"] not in provider["models"]:
        provider["models"].append(provider["model"])
    provider["model_efforts"] = cleaned
    provider["default_model"] = default_model if default_model in cleaned else ""
    if provider["effort"] not in levels(name, provider):
        provider["effort"] = ""


def locate(name, manual="", base=BASE):
    if name not in PROVIDERS:
        raise ValueError("未知工具")
    def valid(p):
        return p.is_absolute() and p.suffix.lower() in {".exe", ".cmd", ".bat"} and p.is_file()

    if manual:
        p = Path(os.path.expandvars(manual.strip().strip('"')))
        return str(p.resolve()) if valid(p) else ""
    local = Path(os.getenv("LOCALAPPDATA", Path.home() / "AppData/Local"))
    home = Path.home()
    # Exclude the current working directory from executable search.
    paths = [base / "tools", *[Path(s.strip('"')) for s in os.get_exec_path() if s],
             Path(os.getenv("APPDATA", "")) / "npm", home / ".local/bin",
             local / name / "bin", local / "Programs" / name / "bin",
             local / "Programs" / "antigravity/resources/bin", local / "Microsoft/WindowsApps",
             local / "Programs" / name, local / name, local]
    if name == "codex":
        # WindowsApps usually denies enumeration; resolve an installed Store package via AppModel.
        try:
            import winreg
            key = r"Software\Classes\Local Settings\Software\Microsoft\Windows\CurrentVersion\AppModel\Repository\Packages"
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as h:
                for i in range(winreg.QueryInfoKey(h)[0]):
                    pkg = winreg.EnumKey(h, i)
                    if pkg.lower().startswith("openai.codex_"):
                        paths.append(Path(os.getenv("ProgramFiles", r"C:\Program Files")) /
                                     "WindowsApps" / pkg / "app/resources")
        except (ImportError, OSError):
            pass
    for folder in paths:
        if not folder.is_absolute() or str(folder).startswith("\\\\"):
            continue
        for suffix in (".exe", ".cmd", ".bat"):
            p = folder / (name + suffix)
            if valid(p):
                return str(p.resolve())
    return ""


def checked(config):
    c = copy.deepcopy(config)
    c["max_rounds"] = int(c["max_rounds"])
    if not 1 <= c["max_rounds"] <= 100:
        raise ValueError("审查轮数须在 1 到 100 之间")
    if not isinstance(c["excludes"], list) or any(not isinstance(s, str) or not s.strip() for s in c["excludes"]):
        raise ValueError("排除项应为目录名列表")
    c["excludes"] = list(dict.fromkeys([".git", *[s.strip() for s in c["excludes"]]]))
    for name in PROVIDERS:
        p = c[name]
        if not isinstance(p["path"], str) or (p["path"] and not locate(name, p["path"])):
            raise ValueError(name + " 路径无效，请选择已有 .exe、.cmd、.bat 或留空")
        if not isinstance(p["models"], list) or not all(
            isinstance(m, str) and MODEL_RE.fullmatch(m)
            for m in p["models"]):
            raise ValueError("模型名仅支持字母、数字、空格及 . / : ( ) + - _")
        if p["model"] and p["model"] not in p["models"]:
            raise ValueError("请从列表中选择模型")
        p["effort_map"] = {x: x for x in EFFORTS[name]}
        if p["effort"] == "light":
            p["effort"] = "low"
        if p["effort"] and (p["effort"] not in EFFORTS[name] or p["effort"] not in levels(name, p)):
            raise ValueError("当前模型不支持此 Effort，请重新选择或用 CLI 默认值")
        for interval in ("5h", "weekly"):
            lim = p["limits"][interval]
            for k in ("calls", "tokens", "at"):
                lim[k] = int(lim.get(k) or 0)
                if not 0 <= lim[k] <= 10**15:
                    raise ValueError("上限必须是非负整数")
            if lim["remaining"] is not None and not 0 <= float(lim["remaining"]) <= 100:
                raise ValueError("剩余比例须在 0 到 100 之间")
    return c


class Settings:
    def __init__(self, data=DATA):
        self.path = data / "providers.yaml"
        if not self.path.exists():
            self.path.write_bytes((BUNDLE / "config/providers.default.yaml").read_bytes())
        cfg = yaml.safe_load(self.path.read_text(encoding="utf-8", errors="replace"))
        defaults = yaml.safe_load((BUNDLE / "config/providers.default.yaml").read_text(
            encoding="utf-8", errors="replace"))
        for p in PROVIDERS:
            provider = cfg[p]
            if "model_efforts" not in provider:
                provider["model_efforts"] = defaults[p]["model_efforts"]
                provider["default_model"] = defaults[p]["default_model"]
                if provider["model"] and provider["model"] not in provider["model_efforts"]:
                    provider["effort"] = ""
        # Keep the settings dialog accessible if a previous path has disappeared.
        manual = {p: cfg[p].get("path", "") for p in PROVIDERS}
        for p in PROVIDERS:
            cfg[p]["path"] = ""
        self.config = checked(cfg)
        for p in PROVIDERS:
            self.config[p]["path"] = manual[p]

    def save(self, cfg):
        cfg = checked(cfg)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True),
                       encoding="utf-8", errors="replace")
        os.replace(tmp, self.path)
        self.config = cfg
        return cfg
