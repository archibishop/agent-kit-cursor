"""Run a role (planner, architect, coder, verifier) locally via a CLI or in the cloud."""
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass

import git_author
from cloud import CloudClient, CloudError

CLI_PRESETS = {
    "grok": lambda prompt, model: (
        ["grok", "--no-auto-update", "-p", prompt, "--always-approve",
         "--output-format", "plain", "--no-alt-screen"] + (["-m", model] if model else [])
    ),
    "cursor-agent": lambda prompt, model: (
        ["cursor-agent", "-p", prompt, "--force", "--output-format", "text"]
        + (["--model", model] if model else [])
    ),
}
CLI_ALIASES = {"agent": "cursor-agent"}


@dataclass
class AgentResult:
    ok: bool
    output: str
    duration_s: float
    tokens: int = 0
    tokens_estimated: bool = False
    error: str = ""
    branch: str = None
    agent_id: str = None
    pr_url: str = None


def detect_cli():
    for name in ("grok", "cursor-agent", "agent"):
        if shutil.which(name):
            return CLI_ALIASES.get(name, name)
    return None


def build_argv(cfg_agent, prompt, model):
    command = cfg_agent.get("command")
    if command:
        return [part.replace("{prompt}", prompt) for part in command]
    cli = cfg_agent.get("cli", "auto")
    cli = detect_cli() if cli == "auto" else CLI_ALIASES.get(cli, cli)
    if cli not in CLI_PRESETS:
        raise RuntimeError(
            "no agent CLI found: install grok or cursor-agent, or set agent.command in agent-kit.json"
        )
    return CLI_PRESETS[cli](prompt, model)


def git_remote_https(project):
    url = subprocess.run(
        ["git", "remote", "get-url", "origin"], cwd=project, capture_output=True, text=True
    ).stdout.strip()
    m = re.match(r"git@([^:]+):(.+?)(?:\.git)?$", url)
    if m:
        return f"https://{m.group(1)}/{m.group(2)}"
    return re.sub(r"\.git$", "", url)


class Runner:
    def __init__(self, cfg, project, cloud=None, proc=subprocess.run, clock=time.monotonic, env=None):
        self.cfg = cfg
        self.project = project
        self._cloud = cloud
        self.proc = proc
        self.clock = clock
        self.env = env if env is not None else os.environ

    def mode(self, role):
        return self.cfg["modes"][role]

    @property
    def cloud(self):
        if self._cloud is None:
            c = self.cfg["cloud"]
            self._cloud = CloudClient(self.env.get(c["api_key_env"]), c["api_base"])
        return self._cloud

    def run(self, role, prompt, cwd, base_ref, agent_id=None, name=None):
        if self.mode(role) == "cloud":
            return self._run_cloud(role, prompt, base_ref, agent_id, name)
        return self._run_local(role, prompt, cwd)

    def _run_local(self, role, prompt, cwd):
        cfg = self.cfg["agent"]
        start = self.clock()
        try:
            argv = build_argv(cfg, prompt, cfg["models"].get(role))
            result = self.proc(
                argv, cwd=cwd, capture_output=True, text=True, timeout=cfg["timeout_s"],
                env=git_author.commit_env(self.cfg, base=self.env),
            )
        except (RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
            return AgentResult(False, "", self.clock() - start, error=str(exc))
        output = (result.stdout or "").strip()
        ok = result.returncode == 0
        error = "" if ok else (result.stderr or output)[-500:]
        return AgentResult(
            ok, output, self.clock() - start,
            tokens=(len(prompt) + len(output)) // 4, tokens_estimated=True, error=error,
        )

    def _run_cloud(self, role, prompt, base_ref, agent_id, name):
        c = self.cfg["cloud"]
        start = self.clock()
        try:
            if agent_id:
                run_id = self.cloud.follow_up(agent_id, prompt)
            else:
                repo = c.get("repo_url") or git_remote_https(self.project)
                ref = base_ref.split("origin/", 1)[-1]
                agent_id, run_id = self.cloud.create_agent(
                    prompt, repo, ref, model=c["models"].get(role), name=name
                )
            run = self.cloud.wait(agent_id, run_id, c["poll_s"], c["timeout_s"])
            try:
                tokens = self.cloud.usage_tokens(agent_id, run_id)
            except CloudError:
                tokens = 0
        except CloudError as exc:
            return AgentResult(False, "", self.clock() - start, error=str(exc), agent_id=agent_id)
        branches = (run.get("git") or {}).get("branches") or []
        branch = next((b["branch"] for b in branches if b.get("branch")), None)
        ok = run.get("status") == "FINISHED"
        return AgentResult(
            ok, run.get("result") or "", self.clock() - start, tokens=tokens,
            error="" if ok else f"run ended {run.get('status')}", branch=branch, agent_id=agent_id,
        )
