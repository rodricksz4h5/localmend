# localagent

**Make small local models work inside the coding agents you already use.**

A local proxy that sits between your coding agent (OpenCode, Hermes, Codex, …)
and your local model server (llama.cpp, Ollama, vLLM). It fixes the ways agent
harnesses waste a small model's time on a laptop, without changing the agent or the model.

```
OpenCode / Hermes / Codex  ──►  localagent :4141  ──►  llama.cpp / Ollama :8080
```

## Why

Coding agents are built for big cloud models. Run them against a 4B–9B model on a
laptop and three things go wrong. None of them are the model being too dumb:

1. **The prompt cache never hits.** Agents put the date and working directory in the
   middle of their system prompt. On a local server that means re-reading ~12k tokens of
   prompt on every new session: **~3 minutes** on a laptop iGPU before the first word.
2. **The model says "done" without checking.** Small models edit a file and stop,
   without running anything. The agent believes it.
3. **Housekeeping calls eat the GPU.** Agents ask the model for things like a thread title
   on every session. A thinking model reasons for thousands of tokens about a five-word
   title, while the real work waits for the same GPU: **100–800 s per title** in our runs.

## What it does

| Fix | What | Effect (measured, see below) |
|---|---|---|
| **prefix** | Moves the changing parts of the system prompt (date, cwd, env block) into the first user message so the prompt prefix is byte-identical across sessions. Known patterns plus automatic learning of the volatile region. | first request of a new session: 167 s → 6.6 s (replay) |
| **verify** | If the model edited files, ran nothing since, and is about to give its final answer, the answer is held and the model is asked once to verify by running something. The agent only sees the second answer. | fired on 13 of 15 tasks, failures 2 → 0 |
| **sidecalls** | Recognised side requests (title generation) get thinking off and a short output cap. Agent turns are never touched. | title: 100–800 s → ~14 s |

Every fix is on by default and can be switched off (`--no-prefix`, `--no-verify`, `--no-sidecalls`).

## Results

15 coding tasks (bug fixes, multi-file features, refactors), each graded by a hidden
test file the agent never sees. OpenCode 1.19.5, Qwen3.5-4B Q4_K_M, llama.cpp (Vulkan),
20k context, on a Lenovo Slim 7 (i7-1260P, Iris Xe iGPU, 16 GB RAM, **no discrete GPU**).

| | passed | median per task | total |
|---|---|---|---|
| OpenCode → llama.cpp | 13/15 | 5.0 min | 82 min |
| OpenCode → localagent (prefix + verify) | **15/15** | 5.0 min | 83 min |
| OpenCode → localagent (all fixes) | 14/15 | **2.9 min** | **52 min** |

All fixes together: **1.6x faster in total, 1.7x on the median task**, one failure fewer.
The one failure (t09) is a fair reading of an ambiguous task: the prompt said "returns a JSON list"
and the model returned a Python list, while the hidden test wanted a JSON string. The prompt has
since been clarified; the numbers above are from the original wording.

One run per configuration so far; numbers on a laptop vary run to run.

## Quick start

```bash
# 1. a local model server, e.g. llama.cpp
llama-server -m Qwen3.5-4B-Q4_K_M.gguf --jinja -ngl 99 -c 20480 --port 8080

# 2. the proxy
uvx --from git+https://github.com/<owner>/localagent localagent serve --upstream http://127.0.0.1:8080

# 3. point your agent's OpenAI-compatible provider at http://127.0.0.1:4141/v1
```

`localagent serve --trace trace.jsonl` records every exchange;
`localagent report trace.jsonl` shows per request: time, tokens read vs cached, and which fixes fired.

## Reproduce the benchmark

```bash
python bench/run.py --label base  --base-url http://127.0.0.1:8080/v1 --model qwen --opencode /path/to/opencode
python bench/run.py --label fixed --base-url http://127.0.0.1:4141/v1 --model qwen --opencode /path/to/opencode
python bench/compare.py bench/results/base bench/results/fixed
```

Each run uses its own isolated agent config, so your own setup is never touched.

## Status

Early. Works with OpenAI-compatible chat completions (streaming and non-streaming).
Tested with OpenCode; Hermes runner included (Hermes needs ≥64k server context).
