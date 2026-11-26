"""Run the task suite through a coding agent against an OpenAI-compatible endpoint.

Each task is copied to a fresh git workspace, the agent gets the task prompt,
and a hidden pytest file (never visible to the agent) grades the result.

    python bench/run.py --label base --base-url http://127.0.0.1:8080/v1 --model qwen
    python bench/run.py --label fixed --base-url http://127.0.0.1:4747/v1 --model qwen

Harnesses: OpenCode (`opencode run`), Hermes (`hermes chat -q`), Aider (`aider --message`), Qwen Code (`qwen --yolo`), Cline (`cline -y`), Codex CLI (`codex exec`) and Claude Code
(`claude -p`, Anthropic Messages API; --base-url is the server root). Each run
gets its own config and data dirs, so your own setup is never touched.
Hermes needs a server context of at least 64K (its own minimum).
"""
from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).parent


def keep_awake() -> None:
    """Ask the OS not to sleep while this process runs (Windows: also keep the screen
    on, which on Modern Standby laptops is the same thing; macOS: caffeinate)."""
    if os.name == "nt":
        import ctypes
        ES_CONTINUOUS, ES_SYSTEM_REQUIRED, ES_DISPLAY_REQUIRED = 0x80000000, 0x1, 0x2
        ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED)
    elif sys.platform == "darwin":
        # macOS: caffeinate keeps the Mac awake until this process (-w pid) exits
        subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())])


def git(ws: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=ws, capture_output=True, text=True).stdout


def opencode_env(home: Path, base_url: str, model: str, ctx: int) -> dict:
    home.mkdir(parents=True, exist_ok=True)
    cfg = home / "opencode.json"
    cfg.write_text(json.dumps({
        "$schema": "https://opencode.ai/config.json",
        "autoupdate": False,
        "share": "disabled",
        "provider": {"local": {
            "npm": "@ai-sdk/openai-compatible",
            "name": "local",
            "options": {"baseURL": base_url},
            "models": {model: {"name": model, "tool_call": True, "limit": {"context": ctx, "output": 4096}}},
        }},
        "model": f"local/{model}",
    }, indent=2))
    env = dict(os.environ)
    for k in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME"):
        env[k] = str(home / k.lower())
    env["OPENCODE_CONFIG"] = str(cfg)
    # 2.x also reads ~/.claude/skills and ~/AGENTS.md; keep the user's home out of the prompt.
    for k in ("HOME", "USERPROFILE"):
        env[k] = str(home / "userhome")
    (home / "userhome").mkdir(exist_ok=True)
    return env


def hermes_env(home: Path, base_url: str, model: str, ctx: int) -> dict:
    hh = home / "hermes_home"
    hh.mkdir(parents=True, exist_ok=True)
    (hh / "config.yaml").write_text(
        "_config_version: 53\n"  # current Hermes schema; an older/missing version triggers a refused migration
        f"model:\n  provider: custom\n  base_url: {base_url}\n  default: {model}\n  context_length: {ctx}\n"
        "terminal:\n  cwd: .\n", encoding="utf-8")
    env = dict(os.environ)
    env["HERMES_HOME"] = str(hh)
    env.setdefault("OPENAI_API_KEY", "local")
    # Hermes on Windows also writes under these; keep them inside the run dir.
    for k in ("LOCALAPPDATA", "APPDATA"):
        env[k] = str(home / k.lower())
        Path(env[k]).mkdir(parents=True, exist_ok=True)
    return env


def clear(path: Path) -> None:
    """Delete a previous run's workspace. Git marks its object files read-only, which
    Windows refuses to delete, so make them writable first."""
    import stat

    def retry(fn, p, _exc):
        os.chmod(p, stat.S_IWRITE)
        fn(p)
    # The \\?\ form also deletes files with reserved Windows names, e.g. a `nul` an agent
    # created with `> nul` in a Unix shell.
    target = "\\\\?\\" + str(path.resolve()) if os.name == "nt" else path
    try:
        shutil.rmtree(target, onerror=retry)
    except OSError:
        pass


def alive(url: str) -> bool:
    import urllib.request
    try:
        with urllib.request.urlopen(url, timeout=30) as r:
            return r.status == 200
    except OSError:
        return False


def stop_hermes_gateway() -> None:
    """`hermes chat` hands the task to a background gateway. When a task times out, only the
    front process is killed and the gateway keeps working on that task, so it would share the
    model server with every later task. Stop it (and its code kernels) after each task."""
    if os.name == "nt":
        ps = ("Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | ? { $_.CommandLine -like "
              "'*hermes_cli.main*gateway run*' -or $_.CommandLine -like '*hermes_kernel_runner.py*' } | "
              "% { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }")
        subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True)
    else:
        subprocess.run(["pkill", "-f", "hermes_cli.main.*gateway run|hermes_kernel_runner.py"], capture_output=True)
    time.sleep(2)


def aider_env(home: Path, base_url: str) -> dict:
    """Aider through an OpenAI-compatible server, with its own home dir (it keeps
    caches and settings there)."""
    (home / "userhome").mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env.update({"OPENAI_API_BASE": base_url, "OPENAI_API_KEY": "local",
                "HOME": str(home / "userhome"), "USERPROFILE": str(home / "userhome"),
                "PYTHONIOENCODING": "utf-8"})
    return env


def qwen_env(home: Path) -> dict:
    """Qwen Code with its own home dir (settings, sessions), usage statistics off."""
    user = home / "userhome"
    (user / ".qwen").mkdir(parents=True, exist_ok=True)
    (user / ".qwen" / "settings.json").write_text(json.dumps({"privacy": {"usageStatisticsEnabled": False},
                                                              "usageStatisticsEnabled": False}))
    env = dict(os.environ)
    env.update({"HOME": str(user), "USERPROFILE": str(user)})
    return env


def cline_env(home: Path, cline: list, base_url: str, model: str) -> tuple[dict, list]:
    """Cline CLI with its own config and data dirs, pointed at base_url as an
    OpenAI-compatible provider, telemetry off. Returns (env, extra args for each run)."""
    user, cfg, data = home / "userhome", home / "config", home / "data"
    for d in (user, cfg, data):
        d.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env.update({"HOME": str(user), "USERPROFILE": str(user), "CLINE_TELEMETRY_DISABLED": "1"})
    dirs = ["--config", str(cfg), "--data-dir", str(data)]
    subprocess.run([*cline, "auth", "-p", "openai", "-k", "local", "-m", model, "-b", base_url, *dirs],
                   env=env, capture_output=True, text=True, check=True)
    return env, dirs


def codex_env(home: Path, base_url: str, model: str, ctx: int) -> dict:
    """Codex CLI with its own CODEX_HOME, pointed at base_url (Responses API), analytics and
    update checks off."""
    ch = home / "codex_home"
    ch.mkdir(parents=True, exist_ok=True)
    (ch / "config.toml").write_text("\n".join([
        f'model = "{model}"', 'model_provider = "local"', f"model_context_window = {ctx}",
        "check_for_update_on_startup = false", "", "[analytics]", "enabled = false", "",
        "[model_providers.local]", 'name = "local"', f'base_url = "{base_url}"', 'wire_api = "responses"', ""]),
        encoding="utf-8")
    env = dict(os.environ)
    env.update({"CODEX_HOME": str(ch), "HOME": str(home), "USERPROFILE": str(home)})
    return env


CLAUDE_TOOLS = ["Read", "Edit", "Write", "Glob", "Grep", "Bash(python:*)", "Bash(python -m pytest:*)",
                "Bash(pytest:*)", "Bash(ls:*)", "Bash(cat:*)", "Bash(head:*)", "Bash(grep:*)", "Bash(find:*)"]


def claude_env(home: Path, base_url: str, model: str) -> dict:
    """Claude Code with its own config dir, talking only to base_url (no Anthropic account,
    no telemetry). Shell access is limited to python/pytest and read-only commands."""
    cfg = home / "claude_config"
    cfg.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    root = base_url.rstrip("/")
    env.update({
        "CLAUDE_CONFIG_DIR": str(cfg),
        "ANTHROPIC_BASE_URL": root[:-3] if root.endswith("/v1") else root,
        "ANTHROPIC_AUTH_TOKEN": "local", "ANTHROPIC_API_KEY": "",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "DISABLE_TELEMETRY": "1",
        "DISABLE_AUTOUPDATER": "1", "DISABLE_ERROR_REPORTING": "1", "API_TIMEOUT_MS": "3600000",
    })
    for k in ("ANTHROPIC_MODEL", "ANTHROPIC_DEFAULT_HAIKU_MODEL", "ANTHROPIC_SMALL_FAST_MODEL",
              "ANTHROPIC_DEFAULT_SONNET_MODEL", "ANTHROPIC_DEFAULT_OPUS_MODEL"):
        env[k] = model
    return env


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--label", required=True)
    p.add_argument("--base-url", required=True, help="OpenAI-compatible base URL, e.g. http://127.0.0.1:4747/v1")
    p.add_argument("--model", required=True)
    p.add_argument("--harness", choices=["opencode", "hermes", "claude", "aider", "qwen", "cline", "codex"], default="opencode")
    p.add_argument("--claude", default="claude", help="path to the claude binary")
    p.add_argument("--env", action="append", default=[], help="extra KEY=VALUE for the agent's environment")
    p.add_argument("--claude-arg", action="append", default=[], help="extra argument for claude, e.g. --exclude-dynamic-system-prompt-sections")
    p.add_argument("--opencode", default="opencode", help="path to the opencode binary")
    p.add_argument("--aider", default="aider", help="aider command")
    p.add_argument("--qwen", default="qwen", help="Qwen Code command")
    p.add_argument("--cline", default="cline", help="Cline CLI command")
    p.add_argument("--codex", default="codex", help="Codex CLI command")
    p.add_argument("--aider-commits", action="store_true",
                   help="let Aider commit its edits as it does by default (it then asks the model for commit messages)")
    p.add_argument("--hermes", default="hermes", help="hermes command, e.g. 'python -m hermes_cli.main'")
    p.add_argument("--ctx", type=int, default=20480)
    p.add_argument("--timeout", type=int, default=1800, help="seconds per task")
    p.add_argument("--health", help="model server URL to check before each task, e.g. http://127.0.0.1:8081/health; "
                                    "stop if it is down instead of failing every task")
    p.add_argument("--out", default=str(HERE / "results"))
    p.add_argument("tasks", nargs="*", help="task names (default: all)")
    a = p.parse_args()
    keep_awake()

    out = Path(a.out) / a.label
    out.mkdir(parents=True, exist_ok=True)
    if a.harness == "opencode":
        env = opencode_env(out / "_opencode_home", a.base_url, a.model, a.ctx)
    elif a.harness == "claude":
        env = claude_env(out / "_claude_home", a.base_url, a.model)
    elif a.harness == "aider":
        env = aider_env(out / "_aider_home", a.base_url)
    elif a.harness == "qwen":
        env = qwen_env(out / "_qwen_home")
    elif a.harness == "cline":
        cline = shlex.split(a.cline, posix=os.name != "nt")
        env, cline_dirs = cline_env(out / "_cline_home", cline, a.base_url, a.model)
    elif a.harness == "codex":
        env = codex_env(out / "_codex_home", a.base_url, a.model, a.ctx)
    else:
        env = hermes_env(out / "_hermes_home", a.base_url, a.model, a.ctx)
    env.update(kv.split("=", 1) for kv in a.env)
    oc_major = 1
    if a.harness == "opencode":
        v = subprocess.run([a.opencode, "--version"], env=env, capture_output=True, text=True).stdout
        oc_major = int(v.strip().lstrip("opencode v").split(".")[0] or 1) if v.strip() else 1
    results = []
    for task in sorted((HERE / "tasks").iterdir()):
        if not task.is_dir() or (a.tasks and task.name not in a.tasks):
            continue
        if a.health and not alive(a.health):
            raise SystemExit(f"model server not answering at {a.health}; stopped before {task.name} "
                             "(results so far are above)")
        ws = out / task.name
        clear(ws)
        if ws.exists():
            raise SystemExit(f"can't clear {ws} (a file in it is still open, e.g. by a killed agent); "
                             "close that process or use a new --label")
        shutil.copytree(task / "repo", ws)
        git(ws, "init", "-q")
        git(ws, "add", "-A")
        git(ws, "-c", "user.email=bench@localhost", "-c", "user.name=bench", "commit", "-qm", "base")
        t0 = time.time()
        try:
            prompt = (task / "prompt.txt").read_text()
            if a.harness == "opencode" and oc_major >= 2:
                # 2.x: cwd is the workspace; --standalone avoids the shared background service
                cmd = [a.opencode, "run", "--standalone", "--auto", "--format", "json", "-m", f"local/{a.model}", prompt]
            elif a.harness == "opencode":
                cmd = [a.opencode, "run", "--auto", "--format", "json", "-m", f"local/{a.model}",
                       "--dir", str(ws), prompt]
            elif a.harness == "claude":
                cmd = [a.claude, "-p", prompt, "--output-format", "stream-json", "--verbose", "--max-turns", "40",
                       "--permission-mode", "acceptEdits", *a.claude_arg, "--allowedTools", *CLAUDE_TOOLS]
            elif a.harness == "aider":
                # one message, all prompts answered yes (add files, run suggested commands);
                # no commits (unless --aider-commits), so `git diff` still shows the agent's work
                cmd = [*shlex.split(a.aider, posix=os.name != "nt"), "--model", f"openai/{a.model}",
                       "--message", prompt, "--yes-always", *([] if a.aider_commits else ["--no-auto-commits"]), "--no-analytics",
                       "--no-check-update", "--no-show-model-warnings", "--no-pretty", "--no-fancy-input",
                       "--no-detect-urls", "--no-gitignore"]
            elif a.harness == "qwen":
                cmd = [*shlex.split(a.qwen, posix=os.name != "nt"), prompt, "--yolo", "--auth-type", "openai",
                       "--openai-base-url", a.base_url, "--openai-api-key", "local", "-m", a.model,
                       "--output-format", "stream-json"]
            elif a.harness == "cline":
                cmd = [*cline, "-y", "--json", "-c", str(ws), *cline_dirs,
                       "-P", "openai-compatible", "-m", a.model, prompt]
            elif a.harness == "codex":
                cmd = [*shlex.split(a.codex, posix=os.name != "nt"), "exec", "--json", "--skip-git-repo-check",
                       "--dangerously-bypass-approvals-and-sandbox", "-C", str(ws), prompt]
            else:
                cmd = [*shlex.split(a.hermes, posix=os.name != "nt"), "chat", "-q", prompt, "--yolo", "--format", "stream-json"]
            # Some harnesses (OpenCode 2.x) take the project dir from $PWD, not the process cwd.
            r = subprocess.run(cmd, cwd=ws, env={**env, "PWD": str(ws)}, capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=a.timeout)
            rc, events = r.returncode, r.stdout
        except subprocess.TimeoutExpired:
            rc, events = "timeout", ""
        secs = round(time.time() - t0)
        if a.harness == "hermes":
            stop_hermes_gateway()
        (out / f"{task.name}.events.jsonl").write_text(events or "", encoding="utf-8")
        shutil.copy(task / "check_test.py", ws / "test_check.py")
        # Grade with the Python running this script (it has pytest), whatever "python" means on PATH.
        g = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "test_check.py"],
                           cwd=ws, capture_output=True, text=True)
        res = {"task": task.name, "pass": g.returncode == 0, "rc": rc, "secs": secs,
               "diff": git(ws, "diff", "--stat").strip()}
        results.append(res)
        print(json.dumps(res), flush=True)
    (out / "results.json").write_text(json.dumps(results, indent=2))
    print(f"{a.label}: {sum(r['pass'] for r in results)}/{len(results)} passed, "
          f"{sum(r['secs'] for r in results) / 60:.1f} min total")


if __name__ == "__main__":
    main()
