"""Run the task suite through a coding agent against an OpenAI-compatible endpoint.

Each task is copied to a fresh git workspace, the agent gets the task prompt,
and a hidden pytest file (never visible to the agent) grades the result.

    python bench/run.py --label base --base-url http://127.0.0.1:8080/v1 --model qwen
    python bench/run.py --label fixed --base-url http://127.0.0.1:4141/v1 --model qwen

Currently supports the OpenCode harness (`opencode run`). Its config and data
dirs are isolated per run, so your own OpenCode setup is never touched.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

HERE = Path(__file__).parent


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
    return env


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--label", required=True)
    p.add_argument("--base-url", required=True, help="OpenAI-compatible base URL, e.g. http://127.0.0.1:4141/v1")
    p.add_argument("--model", required=True)
    p.add_argument("--opencode", default="opencode", help="path to the opencode binary")
    p.add_argument("--ctx", type=int, default=20480)
    p.add_argument("--timeout", type=int, default=1800, help="seconds per task")
    p.add_argument("--out", default=str(HERE / "results"))
    p.add_argument("tasks", nargs="*", help="task names (default: all)")
    a = p.parse_args()

    out = Path(a.out) / a.label
    out.mkdir(parents=True, exist_ok=True)
    env = opencode_env(out / "_opencode_home", a.base_url, a.model, a.ctx)
    results = []
    for task in sorted((HERE / "tasks").iterdir()):
        if not task.is_dir() or (a.tasks and task.name not in a.tasks):
            continue
        ws = out / task.name
        shutil.rmtree(ws, ignore_errors=True)
        shutil.copytree(task / "repo", ws)
        git(ws, "init", "-q")
        git(ws, "add", "-A")
        git(ws, "-c", "user.email=bench@localhost", "-c", "user.name=bench", "commit", "-qm", "base")
        t0 = time.time()
        try:
            r = subprocess.run([a.opencode, "run", "--auto", "--format", "json", "-m", f"local/{a.model}",
                                "--dir", str(ws), (task / "prompt.txt").read_text()],
                               env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
                               timeout=a.timeout)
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
