from adapters.base import Adapter


class Codex(Adapter):
    provider = "codex"
    flags = (
        "--no-daemon",
        "--skip-git-repo-check",
        "--ignore-user-config",
        "--ignore-rules",
        "--json",
        "--model",
        "--ephemeral",
        "--sandbox",
        "danger-full-access",
        "model_reasoning_effort",
    )

    def arguments(self, cfg, prompt):
        # Only appended after /usr/bin/sandbox-exec with the fixed project policy.
        # macOS cannot apply another Seatbelt profile inside this one.
        effort = cfg["effort"]
        args = [
            "--no-daemon",
            "exec",
            "--skip-git-repo-check",
            "--ephemeral",
            "--ignore-user-config",
            "--ignore-rules",
            "--json",
            "--sandbox",
            "danger-full-access",
        ]
        if effort:
            args.extend(["-c", f'model_reasoning_effort="{effort}"'])
        if cfg["model"]:
            args += ["--model", cfg["model"]]
        return args + ["-"], prompt.encode("utf-8")
