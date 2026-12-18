import json

from adapters.base import Adapter

# agy 1.5.32 accepts the final response schema inline in stream-json mode.
REVIEW_SCHEMA = {
    "type": "object",
    "required": ["verdict", "summary", "issues"],
    "properties": {
        "verdict": {"type": "string", "enum": ["APPROVED", "REVISE"]},
        "summary": {"type": "string"},
        "issues": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["file", "line", "severity", "comment", "suggestion"],
                "properties": {
                    "file": {"type": "string"},
                    "line": {"type": "string"},
                    "severity": {"type": "string", "enum": ["high", "medium", "low"]},
                    "comment": {"type": "string"},
                    "suggestion": {"type": "string"},
                },
            },
        },
    },
}


class Antigravity(Adapter):
    provider = "agy"
    flags = (
        "--mode",
        "--disable-slash-commands",
        "--effort",
        "--model",
        "--input-format",
        "--output-format",
        "stream-json",
        "usage",
        "--status",
        "--json",
    )

    def arguments(self, cfg, prompt):
        # The CLI explicitly ignores --mode plan with slash expansion disabled.
        # The outer sandbox is read-only in both collaborative stages.
        args = ["--mode", "accept-edits"] if cfg.get("_solo") else []
        args += [
            "--disable-slash-commands",
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
        ]
        if cfg.get("_stage") == "AG_REVIEWING" and not cfg.get("_solo") and self.supports_schema:
            args.extend(["--json-schema", json.dumps(REVIEW_SCHEMA, separators=(",", ":"))])
        if cfg["effort"]:
            args.extend(["--effort", cfg["effort"]])
        if cfg["model"]:
            args += ["--model", cfg["model"]]
        record = {"event": "user", "message": {"content": prompt}}
        return args, (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8")
