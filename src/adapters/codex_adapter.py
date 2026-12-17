from adapters.base import Adapter


class Codex(Adapter):
    name = "codex"
    help_args = ["exec", "--help"]
    required = ["--skip-git-repo-check", "--sandbox", "--json", "--ephemeral",
                "--ignore-user-config", "--model", "--config",
                "model_reasoning_effort"]

    def build(self, cfg, prompt):
        args = ["exec", "--skip-git-repo-check", "--sandbox", "workspace-write",
                "--json", "--ephemeral", "--ignore-user-config"]
        if cfg["effort"]:
            args += ["-c", "model_reasoning_effort=" + cfg["effort_map"][cfg["effort"]]]
        if cfg["model"]:
            args += ["--model", cfg["model"]]
        return args + ["-"], prompt + "\n"

    @staticmethod
    def extract(e):
        item = e.get("item") or {}
        if e.get("type") == "item.completed" and item.get("type") == "agent_message":
            return item.get("text"), ""
        if e.get("type") == "turn.failed":
            return "", e.get("error") or "Codex 执行失败"
        return "", ""
