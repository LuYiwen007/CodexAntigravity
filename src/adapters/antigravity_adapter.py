import json
from adapters.base import Adapter, environment


class Antigravity(Adapter):
    name = "agy"
    help_args = ["--help"]
    required = ["--input-format", "--output-format", "stream-json", "--mode", "--effort",
                "--model", "--sandbox", "--settings", "--disable-slash-commands", "--log-file"]

    def _log(self):
        logs = self.data / "logs"
        logs.mkdir(exist_ok=True)
        return ["--log-file", str(logs / "agy.log")]

    def build(self, cfg, prompt):
        # A file keeps literal JSON out of .cmd quoting. This is a per-invocation override.
        settings = self.data / "agy-session.json"
        settings.write_text(json.dumps({
            "allowNonWorkspaceAccess": False, "toolPermission": "strict",
            "permissions": {"deny": ["command(*)", "write_file(*)", "read_file(*)",
                                     "read_url(*)", "execute_url(*)", "mcp(*)"]}}), encoding="utf-8", errors="replace")
        args = ["--input-format", "stream-json", "--output-format", "stream-json",
                "--mode", "plan", "--sandbox", "--disable-slash-commands",
                "--settings", str(settings), *self._log()]
        if cfg["effort"]:
            args += ["--effort", cfg["effort_map"][cfg["effort"]]]
        if cfg["model"]:
            args += ["--model", cfg["model"]]
        return args, json.dumps({"event": "user", "message": {"content": prompt}},
                                ensure_ascii=False) + "\n"

    @staticmethod
    def extract(e):
        if e.get("event") == "result":
            r = e.get("result") or {}
            if r.get("status") == "ERROR" or r.get("error"):
                return "", r.get("error") or r.get("response") or "Antigravity 执行失败"
            return r.get("response"), ""
        return "", ""

    def utility(self, exe, root, args, cancel, timeout):
        env = environment(self.data, self.name)
        self.verify(exe, root, env, cancel)
        lines = {"out": [], "err": []}
        def emit(stream, line):
            if len(lines[stream]) < 200:
                lines[stream].append(line)
        rc = self.process.run([exe, *self._log(), *args], root, env, "", emit, cancel, timeout)
        return rc, "".join(lines["out"] + (lines["err"] if rc else []))
