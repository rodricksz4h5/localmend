# localagent

**Make coding agents work on your own hardware: diagnose, fix, measure.**

A local proxy between your coding agent (OpenCode, Hermes, …) and your local model
server (llama.cpp, Ollama, vLLM). It finds and fixes the ways agent harnesses waste a
small model's time on a laptop, without changing the agent or the model.

```
OpenCode / Hermes / …  ──►  localagent :4141  ──►  llama.cpp / Ollama :8080
```

## Why

Coding agents are built for big cloud models. Run them against a 4B–9B model on a
laptop and three things go wrong. None of them are the model being too dumb:

1. **The prompt cache never hits.** Agents put the date, working directory or a file
   list inside their system prompt. On a local server, a changed prefix means
   re-reading ~10–20k tokens of prompt: **~3 minutes** on a laptop iGPU before the
   first word of a new session.
2. **The model says "done" without checking.** Small models edit a file and stop,
   without running anything. The agent believes it.
3. **Housekeeping calls eat the GPU.** Agents ask the model for things like a
   thread title. A thinking model reasons for thousands of tokens about a five-word
   title while the real work waits for the same GPU: **100–800 s per title** in our runs.

## What it does

| | What | Measured effect |
|---|---|---|
| **doctor** | `localagent doctor trace.jsonl` reads a recorded session and tells you which of these problems your agent has, where in the prompt the cache breaks, and how much time each one cost. | — |
| **prefix** fix | Moves the changing parts of the system prompt (date, cwd, env block) into the first user message, so the prefix is byte-identical across sessions. Known patterns plus automatic learning of the volatile region. | new session's first request: 167 s → 6.6 s |
| **verify** fix | If the model edited files, ran nothing since, and is about to give its final answer, the answer is held and the model is asked once to run one quick check. A few turns later it is asked to wrap up. The agent never sees any of this, and the server's prompt cache stays valid throughout. | failures 3 → 0 on OpenCode 2.3 |
| **sidecalls** fix | Recognised side requests (title generation) get thinking off and a short output cap. Agent turns are never touched. | title: 100–800 s → ~10 s |

Every fix is on by default and can be switched off (`--no-prefix`, `--no-verify`, `--no-sidecalls`).

## Results

15 coding tasks (bug fixes, multi-file features, refactors), each graded by a hidden
test file the agent never sees. Qwen3.5-4B Q4_K_M on llama.cpp (Vulkan), 20k context,
on a Lenovo Slim 7 laptop (i7-1260P, Iris Xe iGPU, 16 GB RAM, **no discrete GPU**).

**OpenCode 2.3**

| | passed | median per task | total |
|---|---|---|---|
| OpenCode → llama.cpp | 12/15 | 1.9 min | 34 min |
| OpenCode → localagent, `--no-verify` | 13/15 | **1.6 min** | **30 min** |
| OpenCode → localagent (default) | **15/15** | 3.1 min | 50 min |

**OpenCode 1.19**

| | passed | median per task | total |
|---|---|---|---|
| OpenCode → llama.cpp | 13/15 | 5.0 min | 82 min |
| OpenCode → localagent (default) | 14/15 | **2.9 min** | **52 min** |

What this means:

- **Speed** comes from the cache and title fixes: 1.6x faster on OpenCode 1.19.
  OpenCode 2.3 already fixed part of this itself, and the gain there is ~12%.
- **Correctness** comes from verify. Without it, OpenCode 2.3 typically reads, edits
  and says "done" in three steps, never running the code: 3 of 15 tasks were wrong.
  With it, all 15 passed. Checking costs time (here ~1.5x), so use `--no-verify` if you
  prefer speed over correctness.
- The OpenCode 1.19 run used an earlier, heavier version of verify. The 1.19 failure (t09)
  was an ambiguous prompt ("returns a JSON list") that has since been clarified.

One run per configuration; laptop timings vary from run to run.

**Hermes Agent** (3 tasks, 64k context). Hermes already verifies its own edits and keeps its
prompt stable *within* a session, so `doctor` only flags the cache: each new session puts the
workspace (path, git status) and cwd into the system prompt, and the server re-reads ~11.6k
tokens, ~3.3 min of a 6–7 min task. With the prefix fix:

| | passed | first request of a new session | total |
|---|---|---|---|
| Hermes → llama.cpp | 3/3 | ~200 s | 20 min |
| Hermes → localagent | 3/3 | **~14 s** | **13 min** |

Verify never fired on Hermes. That is the point of `doctor`: measure first, fix only what's broken.

## Quick start

```bash
# 1. a local model server, e.g. llama.cpp
llama-server -m Qwen3.5-4B-Q4_K_M.gguf --jinja -ngl 99 -c 20480 --port 8080

# 2. the proxy
uvx --from git+https://github.com/<owner>/localagent localagent serve --upstream http://127.0.0.1:8080

# 3. point your agent's OpenAI-compatible provider at http://127.0.0.1:4141/v1
```

### Diagnose your own setup

```bash
localagent serve --observe          # all fixes off, records localagent-trace.jsonl
# ... use your agent normally for a few tasks ...
localagent doctor localagent-trace.jsonl
```

```
151 requests, 12 sessions, 92.1 min of model time
Re-reading prompts: 28.5 min (31% of model time).
PROBLEM cache: the system prompt changed 14 time(s) between requests. First change at
  char 21,754 of 22,328 (97% in) ...
  fix: prefix
PROBLEM side calls: 16 title request(s) took 6.2 min ...
  fix: sidecalls
PROBLEM unverified finish: 14 time(s) the model edited files and tried to finish
  without running anything since.
  fix: verify
```

`localagent report trace.jsonl` lists every request: time, tokens re-read vs cached,
and which fixes fired.

## Reproduce the benchmark

```bash
python bench/run.py --label base  --base-url http://127.0.0.1:8080/v1 --model qwen --opencode /path/to/opencode
python bench/run.py --label fixed --base-url http://127.0.0.1:4141/v1 --model qwen --opencode /path/to/opencode
python bench/compare.py bench/results/base bench/results/fixed
```

Each run uses its own isolated agent config and home dir, so your own setup is never
touched. `--harness hermes` runs Hermes Agent instead (needs ≥64k server context).

## Status

Early. Works with any OpenAI-compatible chat completions server (streaming and
non-streaming). Measured with Qwen3.5-4B on OpenCode 1.19 and 2.3, and Hermes Agent.
More models and agents are next.
