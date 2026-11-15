"""Run the task suite through a coding agent against an OpenAI-compatible endpoint.

Each task is copied to a fresh git workspace, the agent gets the task prompt,
and a hidden pytest file (never visible to the agent) grades the result.

    python bench/run.py --label base --base-url http://127.0.0.1:8080/v1 --model qwen
    python bench/run.py --label fixed --base-url http://127.0.0.1:4141/v1 --model qwen

Harnesses: OpenCode (`opencode run`) and Hermes (`hermes chat -q`). Each run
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
import time
from pathlib import Path

HERE = Path(__file__).parent


def keep_awake() -> None:
    """Ask Windows not to sleep (or turn the screen off, which on Modern Standby
    laptops is the same thing) while this process runs. Ends when it exits."""
    if os.name == "nt":
        import ctypes
        ES_CONTINUOUS, ES_SYSTEM_REQUIRED, ES_DISPLAY_REQUIRED = 0x80000000, 0x1, 0x2
        ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED)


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


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--label", required=True)
    p.add_argument("--base-url", required=True, help="OpenAI-compatible base URL, e.g. http://127.0.0.1:4141/v1")
    p.add_argument("--model", required=True)
    p.add_argument("--harness", choices=["opencode", "hermes"], default="opencode")
    p.add_argument("--opencode", default="opencode", help="path to the opencode binary")
    p.add_argument("--hermes", default="hermes", help="hermes command, e.g. 'python -m hermes_cli.main'")
    p.add_argument("--ctx", type=int, default=20480)
    p.add_argument("--timeout", type=int, default=1800, help="seconds per task")
    p.add_argument("--out", default=str(HERE / "results"))
    p.add_argument("tasks", nargs="*", help="task names (default: all)")
    a = p.parse_args()
    keep_awake()

    out = Path(a.out) / a.label
    out.mkdir(parents=True, exist_ok=True)
    if a.harness == "opencode":
        env = opencode_env(out / "_opencode_home", a.base_url, a.model, a.ctx)
    else:
        env = hermes_env(out / "_hermes_home", a.base_url, a.model, a.ctx)
    oc_major = 1
    if a.harness == "opencode":
        v = subprocess.run([a.opencode, "--version"], env=env, capture_output=True, text=True).stdout
        oc_major = int(v.strip().lstrip("opencode v").split(".")[0] or 1) if v.strip() else 1
    results = []
    for task in sorted((HERE / "tasks").iterdir()):
        if not task.is_dir() or (a.tasks and task.name not in a.tasks):
            continue
        ws = out / task.name
        shutil.rmtree(ws, ignore_errors=True)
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
            else:
                cmd = [*shlex.split(a.hermes, posix=os.name != "nt"), "chat", "-q", prompt, "--yolo", "--format", "stream-json"]
            # Some harnesses (OpenCode 2.x) take the project dir from $PWD, not the process cwd.
            r = subprocess.run(cmd, cwd=ws, env={**env, "PWD": str(ws)}, capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=a.timeout)
            rc, events = r.returncode, r.stdout
        except subprocess.TimeoutExpired:
            rc, events = "timeout", ""
        secs = round(time.time() - t0)
        (out / f"{task.name}.events.jsonl").write_text(events or "", encoding="utf-8")
        shutil.copy(task / "check_test.py", ws / "test_check.py")
        g = subprocess.run(["python", "-m", "pytest", "-q", "-p", "no:cacheprovider", "test_check.py"],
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
