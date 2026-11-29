"""Run a fresh local Codex session with Groundtruth's MCP tools."""
import json
import os
import shutil
import signal
import subprocess
import tempfile
import time
from pathlib import Path


def executable():
    command = os.environ.get("GT_CODEX") or "codex"
    found = shutil.which(command)
    if not found:
        raise ValueError(f"Could not find Codex ({command}). Install the Codex CLI or set GT_CODEX, then run codex login.")
    return str(Path(found).absolute())


def verifier_home():
    given = os.environ.get("GT_CODEX_HOME") or os.environ.get("CODEX_HOME")
    home = Path(given or Path.home() / ".codex").expanduser().resolve()
    if not home.is_dir():
        raise ValueError(f"Codex home {home} does not exist. Run codex login first. If you chose a custom home, create it before signing in.")
    # --ignore-user-config still loads the global AGENTS.md files.
    for name in ("AGENTS.md", "AGENTS.override.md"):
        path = home / name
        if path.exists() or path.is_symlink():
            raise ValueError(f"Codex would load {path} into the verifier. Create a separate home with "
                             'mkdir -p "$HOME/.groundtruth/codex", sign in with '
                             'CODEX_HOME="$HOME/.groundtruth/codex" codex login, then set '
                             'GT_CODEX_HOME="$HOME/.groundtruth/codex" when starting Groundtruth.')
    return home


def configuration(system, mcp):
    # A normal read-only sandbox still lets Codex read the app's repo. Give its
    # built-in tools a restricted filesystem and connect only our vetted proxy.
    settings = [
        'default_permissions="groundtruth"',
        'permissions.groundtruth.filesystem={":root"="deny",":workspace_roots"={"."="read"}}',
        'permissions.groundtruth.network.enabled=false',
        'approval_policy="never"',
        'web_search="disabled"',
        'project_doc_max_bytes=0',
        'skills.bundled.enabled=false',
        'agents.enabled=false',
        'features.skip_host_skill_discovery=true',
        'developer_instructions=' + json.dumps(system, ensure_ascii=False),
    ]
    for feature in ("shell_tool", "view_image", "plugins", "apps", "hooks", "memories", "goals",
                    "multi_agent", "multi_agent_v2", "browser_use", "computer_use"):
        settings.append(f"features.{feature}=false")
    if mcp:
        command, args = json.dumps(mcp["command"], ensure_ascii=False), json.dumps(mcp["args"], ensure_ascii=False)
        tools = json.dumps([*json.loads(mcp["env"]["GT_TOOLS"]), mcp["finish"]])
        variables = json.dumps(list(mcp["env"]))
        settings.append(f"mcp_servers={{gt={{command={command},args={args},env_vars={variables},enabled_tools={tools},"
                        'required=true,tool_timeout_sec=600,default_tools_approval_mode="approve"}}')
    else:
        settings.append("mcp_servers={}")
    return settings


def decode_result(output, stderr, returncode):
    result, error, usage = "", "", None
    for line in output.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        kind = event.get("type")
        if kind == "item.completed":
            item = event["item"]
            if item.get("type") == "agent_message":
                result = item.get("text", "")
        elif kind == "turn.completed":
            usage = event.get("usage")
        elif kind == "error":
            error = event.get("message") or error
        elif kind == "turn.failed":
            error = (event.get("error") or {}).get("message") or error
    if returncode:
        detail = (error or stderr.strip() or f"exit {returncode}").splitlines()[0]
        return {"error": f"Codex: {detail}"}
    return {"result": result, "usage": usage}


def run(prompt, system, model, timeout, aborted, mcp=None):
    try:
        home = verifier_home()
        command = [executable(), "exec", "--ignore-user-config", "--ignore-rules", "--strict-config",
                   "--skip-git-repo-check", "--ephemeral", "--json", "--color", "never"]
    except ValueError as e:
        return {"error": str(e)}
    if model:
        command.extend(["--model", model])
    for setting in configuration(system, mcp):
        command.extend(["-c", setting])
    env = os.environ.copy()
    env["CODEX_HOME"] = str(home)
    if mcp:
        env.update(mcp["env"])
    # Codex must not inherit a Git worktree from the invoking agent.
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR"):
        env.pop(name, None)
    try:
        with tempfile.TemporaryDirectory(prefix="gt-codex-") as cwd, tempfile.TemporaryFile(mode="w+t", encoding="utf-8") as stdin:
            stdin.write(prompt)
            stdin.seek(0)
            with subprocess.Popen([*command, "-"], cwd=cwd, env=env, stdin=stdin, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True, start_new_session=True) as proc:
                deadline = time.monotonic() + timeout
                while not aborted() and time.monotonic() < deadline:
                    try:
                        stdout, stderr = proc.communicate(timeout=min(1, max(0, deadline - time.monotonic())))
                        return decode_result(stdout, stderr, proc.returncode)
                    except subprocess.TimeoutExpired:
                        pass
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                return {"error": "the run was aborted" if aborted() else "Codex timed out"}
    except OSError as e:
        return {"error": f"Could not run Codex: {e}"}
