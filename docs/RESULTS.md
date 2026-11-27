# localmend results

Everything we measured, with the caveats. The summary is in the [README](../README.md#per-app).

## Setup

15 coding tasks (bug fixes, multi-file features, refactors), each graded by a hidden
test file the agent never sees. Qwen3.5-4B Q4_K_M on llama.cpp (Vulkan), 20k context,
on a laptop (i7-1260P, Iris Xe iGPU, 16 GB RAM, **no discrete GPU**).

## OpenCode

**OpenCode 2.3**

| | passed | median per task | total |
|---|---|---|---|
| OpenCode → llama.cpp | 12/15 | 1.9 min | 34 min |
| OpenCode → localmend, `--no-verify` | 13/15 | **1.6 min** | **30 min** |
| OpenCode → localmend (default) | **15/15** | 3.1 min | 50 min |

**OpenCode 1.19**

| | passed | median per task | total |
|---|---|---|---|
| OpenCode → llama.cpp | 13/15 | 5.0 min | 82 min |
| OpenCode → localmend (default) | 14/15 | **2.9 min** | **52 min** |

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

## Hermes Agent

The same 15 tasks, 64k context. Hermes already checks its own edits and
keeps its prompt stable *within* a session, so `doctor` mainly flags the cache: each new
session puts the workspace (path, git status) into the system prompt, and the server re-reads
the whole ~11.6k-token prompt, 2.5–4 min every time. With the prefix fix:

| | passed | median per task | total | spent re-reading the prompt |
|---|---|---|---|---|
| Hermes → llama.cpp | 15/15 | 7.0 min | 140 min | 47 min (15 full re-reads) |
| Hermes → localmend (default) | 15/15 | **5.8 min** | **96 min** | **4 min** (1, the very first) |

31% less time, same results. Verify asked for a check twice; every task passed either way.
One run per configuration; the llama.cpp run was split over two sessions (a laptop crash in
between), and single tasks vary a lot (one took 6 min in one run and 23 in the other).

## Aider

3 tasks, its default settings, 32k context. Aider's own prompt is small and stable,
so there is nothing to cache. The trouble is a side request: after every edit Aider asks the model
for a one-line commit message. A thinking model thought about that line for over 10 minutes,
Aider timed out and asked again, and the abandoned request kept the model busy for nobody:

| | passed | commit messages | total |
|---|---|---|---|
| Aider → llama.cpp | stopped after 2 tasks: both fixes correct, but each hit the 20 min limit | 10+ min, then retried | (stopped) |
| Aider → localmend (default) | **3/3** | **7–12 s** each, e.g. `fix: correct paginate() to use 1-based page indexing` | **5.2 min** |

localmend turns thinking off for that request and caps its length, and stops the model when an
app gives up on a request. A 3-task check, not the full suite; `doctor` also shows that about half
of Aider's time is the model thinking before it answers, which is the model's choice, not a fault.

## Qwen Code

The same 15 tasks, `--yolo`, 32k context. Qwen Code puts the project's memory
folder path into its system prompt, so every new task re-reads the whole ~11.8k-token prompt
(about 3 min each). The prefix fix removes most of those re-reads, but here the result is a draw:

| | passed | median per task | total | full prompt re-reads |
|---|---|---|---|---|
| Qwen Code → llama.cpp | 14/15 | 6.9 min | **96 min** | 16 (47 min) |
| Qwen Code → localmend (default) | 14/15 | **5.8 min** | 100 min | **4 (12 min)** |

Why the saved ~35 min did not show up in the total:

- One task (h02) took a long wrong path with localmend on: 19 min and failed, against 7.5 min
  and a pass in the other run. Without that task the totals are 88 vs 81 min. Re-run 3 more
  times each way, h02 passed all 6 times in 8–11 min, so the long failure was a one-off.
- Verify asked for a check 8 times, each adding a few model turns.
- Each run failed a different task (h02 vs t09).
- After each task Qwen Code runs its own memory-extraction helper (1–3 min). localmend leaves it
  alone.
- Qwen3.5 is a hybrid model and llama.cpp only reuses its cache from saved checkpoints, so even with
  a stable prompt some re-reading remains.

One run per configuration; single tasks vary a lot.

## Cline CLI

3 tasks, `-y`, 32k context. Cline needs no help here: its prompt is small
(~4.5k characters of system prompt) and only a short tail of it changes per task, and it runs the
tests itself before finishing. 3/3 in 7.0 min without localmend, 3/3 in 8.4 min with it, which is
within run-to-run noise. `doctor` reports it as healthy apart from that small cache change.

## Codex CLI

Codex 0.144, a smoke test, not the suite. Codex uses the Responses API and sends a
"developer" message right after its instructions. Qwen3.5's template refuses a second system
message, so on llama.cpp every request fails (HTTP 500) and Codex gives up. localmend folds
that message into the instructions (sysmerge) and Codex works. What it can't fix: for a model
Codex doesn't know, its instructions say to edit files with an `apply_patch` tool that it then
doesn't offer. On Windows the 4B model kept printing the file with a PowerShell command instead
of writing it, 40 turns without progress. A bigger model may cope; we haven't measured one yet.

## Free Claude Code

Free Claude Code (FCC, a router that lets Claude Code and other agents use many model
providers, here llama.cpp; Claude Code via `fcc-claude`, 3 tasks, Qwen3.5-4B). FCC turns Claude
Code's requests into chat completions and already moves its changing environment block out of the
system prompt, but two changing lines survive: Claude Code's billing line and the project's memory
folder. So every new task re-read the whole ~13k-token prompt, ~3.5 min. On top of that, FCC waits
at most 120 s for the model's first event (`HTTP_READ_TIMEOUT`, keep-alives don't count), then
hangs up and sends the request again:

| Claude Code → FCC → … → llama.cpp | passed | total | FCC timeouts |
|---|---|---|---|
| localmend recording only (`--observe`) | 3/3 | 16.4 min | 3 |
| localmend (`--no-verify`) | 3/3 | **10.1 min** | **0** |

- With the prefix fix a new task's first request took 68–75 s instead of ~210 s, under FCC's limit,
  so nothing timed out. The first request after starting the model server still reads everything
  (~190 s) and hits the limit once; in the run above the server was already warm. Allowing for
  that it is about 1.4x faster.
- On llama.cpp the timeouts themselves cost little: the server keeps what it had read and the retry
  carries on (raising FCC's timeout to 900 s alone: 17.2 min). LM Studio 0.4.29 keeps it too, in
  2k-token steps, but on this laptop it read long prompts at only 42–59 tokens/s: an 18k-token prompt
  took 338 s, so FCC hangs up and retries several times before the first word, and on a slower machine
  its 5 attempts can run out. That fits what FCC users report with LM Studio
  ([FCC #735](https://github.com/Alishahryar1/free-claude-code/issues/735)); the full FCC run on LM
  Studio is not measured yet. `doctor` now reports such timeouts, with the setting to raise.
- verify on (the default) took 19.8 min here: its checks cost time on three easy tasks that passed
  anyway. One run per configuration; the recording-only, 900 s and verify runs used a 64k context, the
  10.1-min run a 32k one (less memory, same prompts).

## OpenCode on Ollama

OpenCode 2.3, the same model as Ollama's `qwen3.5:4b`, Ollama 0.40, iGPU on, 20k context.

| | passed | median per task | total |
|---|---|---|---|
| OpenCode → Ollama | 14/15 | 11.1 min | 166 min |
| OpenCode → localmend → Ollama | 13/15 | **3.3 min** | **75 min** |

- **2.2x faster, almost all from the title fix.** Each title took ~7 min of thinking
  (5–9k tokens). Meanwhile OpenCode's real request waited, timed out after 5 min, and was
  sent again. With localmend a title takes ~8 s.
- **The prefix fix does nothing on Ollama with this model.** Ollama can't reuse part of
  a prompt for hybrid models like Qwen3.5: any difference means a full re-read (~10–20 s
  here), even when only the first user message changed. It doesn't hurt either.
- **The two failures with localmend:** in t02 the model "checked" by writing a test file
  with its own copy of the function and never ran it, then said the tests passed. In t07
  the wrap-up asked the model to stop while it was fixing a bug its check had found. The
  wrap-up now waits (up to 3 more turns) while the model is still editing.
- Ollama ignores `tool_choice`, so on Ollama the wrap-up is a request, not a rule.

## Gemma 4 E4B on Ollama

OpenCode 2.3, `gemma4:e4b`, same settings.

| | passed | median per task | total |
|---|---|---|---|
| OpenCode → Ollama | 13/15 | 4.0 min | 72 min |
| OpenCode → localmend → Ollama | **14/15** | **3.6 min** | 70 min |

- **The prefix fix works here.** Gemma is not a hybrid model, so Ollama can reuse the
  shared part of the prompt. A new session's first request went from **~80 s to ~8 s**, in
  14 of 14 sessions.
- **Titles were already cheap** (Gemma thinks briefly), so the sidecalls fix saved little.
- The total barely moved: the time saved on the cache was spent on the checks that verify
  asked for, and on one task (h02) where the model kept going for 12 min and still failed.
  Without localmend it gave up on h02 after announcing "I will start by listing the
  files…" and never calling a tool.

## Odysseus

A chat workspace, not a coding agent; Qwen3.5-4B on Ollama. 3 chats,
7 messages, sent through Odysseus' own chat API:

| | total wait | memory side requests |
|---|---|---|
| Odysseus → Ollama | 10.1 min | 2 requests, 3.2 min, both cut off unfinished |
| Odysseus → localmend → Ollama | **3.8 min** | 2 requests, 13 s |

- Odysseus sends `think: false` on every request (its default), but Ollama's
  OpenAI-style endpoint ignores `think`, so every answer reasoned anyway, up to 840
  tokens for a two-sentence reply. `doctor` reports this as `PROBLEM thinking`.
- After each exchange Odysseus asks the model to extract facts about the user. With
  thinking on, these took 51–140 s and never finished.
- Not fixed: Odysseus adds rule sections to its system prompt depending on the
  message, so ~30% of model time is still re-reading. The prompt is short (~1–2k tokens),
  so this costs seconds, not minutes.
- Some replies in both runs were Odysseus asking for approval to run a tool, which the
  test script doesn't answer. Both runs send the same messages.

## Claude Code

Claude Code 2.1.330, Qwen3.5-4B on llama.cpp Vulkan, 32k context. Claude Code talks
Anthropic's Messages API, which llama.cpp and Ollama now serve directly, so localmend handles
`/v1/messages` too (sysmerge, prefix and verify; sidecalls is OpenAI-only for now).

| | works? | first request of a new session |
|---|---|---|
| Claude Code → llama.cpp | **no**: every request fails with HTTP 500 | — |
| Claude Code → localmend → llama.cpp | yes, both tasks of a 2-task check done | **211 s → 64 s** |

- Claude Code sends its environment block (cwd, OS) as a system message after your first
  message. Qwen3.5's template refuses that, so nothing works. This is reported for many apps
  and servers ([llama.cpp #27107](https://github.com/ggml-org/llama.cpp/issues/27107),
  [#27367](https://github.com/ggml-org/llama.cpp/issues/27367), Kilo Code, Cherry Studio, vLLM…).
  llama.cpp closed [#20733](https://github.com/ggml-org/llama.cpp/issues/20733) and #27367 as
  "not planned", so the usual workaround is a hand-patched template file
  ([one collection of them](https://huggingface.co/froggeric/Qwen-Fixed-Chat-Templates) has ~1.9k likes).
- Its system prompt starts with a billing line for Anthropic's servers whose value changes every
  session, so each new session re-read all ~13k tokens. localmend drops that line (Claude
  Code's own switch for it is `CLAUDE_CODE_ATTRIBUTION_HEADER=0`). Within a session, Claude Code
  already keeps its prompt stable.
- Further down, the system prompt names the project's memory folder, so every project gets its
  own prompt and switching projects re-reads it too. localmend moves that line into the first
  message, like the cwd lines of other agents.

The same 15 tasks as above, run by Claude Code (every task in its own folder; the last two
setups were run twice):

| Claude Code → localmend → llama.cpp | passed | time per run | full prompt re-reads |
|---|---|---|---|
| sysmerge only (`--no-prefix --no-verify`) | 15/15 | 84 min | 15 |
| + prefix (`--no-verify`) | 13/15, 14/15 | **52, 53 min** | 1 |
| + prefix + verify (default) | 14/15, 15/15 | 77, 79 min | 1 |
| *without localmend:* Claude Code's own switches (next point) | 13/15 | 62 min | 1 |

- **Claude Code can do part of this on its own.** Set a Claude model name
  (`ANTHROPIC_MODEL=claude-sonnet-4-5`) and it doesn't send the late system message, so it works
  straight against llama.cpp. Add `CLAUDE_CODE_ATTRIBUTION_HEADER=0` and
  `claude --exclude-dynamic-system-prompt-sections`, and new tasks reuse the cache like with the prefix fix
  (1 full re-read in both). The cost: with a Claude model name, Claude Code sends a bigger prompt,
  ~22k tokens per request instead of ~14k. Re-reading took 38 instead of 25–28 min, so the
  run took 62 min against 52–53 min through localmend without verify, and the largest
  prompt was 25k of the 32k context. The multi-file task failed in all three runs without verify (this one and
  both `--no-verify` runs). One run.

- prefix: each task used to start by re-reading ~13k tokens (~3.5 min); now only the first
  task of the run does. That is most of the 84 → 52 min.
- verify: 29/30 passed with it, 27/30 without. One task (a field added in three files) failed
  in both runs without it, because the model updated two files and said "done", and passed in
  both runs with it. Once it cost a task: after the nudge the model kept "improving" working
  code and broke it. It adds about 25 min per 15 tasks (~1.7 min per task). If you'd rather
  have speed, use `--no-verify`.
- **On Ollama, localmend doesn't help Claude Code with this model.** Ollama accepts the late
  system message, so Claude Code works without us, and in these runs Ollama reused nothing of
  Claude Code's prompt from one session to the next with this hybrid model, so a new session
  re-read everything either way (~210 s in both runs). (Ollama 0.40 can reuse part of a prompt
  for Qwen3.5, as `localmend check` shows on a short one, but only back to a few saved points.)
  With Gemma 4 it didn't help either, see [below](#gemma-4-e4b-with-claude-code-on-ollama).

## Gemma 4 E4B with Claude Code on Ollama

`gemma4:e4b`, the same 15 tasks, one run each:

| Claude Code → localmend → Ollama | passed | time |
|---|---|---|
| fixes off (`--no-prefix --no-verify`) | 12/15 | 83 min |
| all fixes (default at the time) | 10/15 | 91 min |
| all fixes, with the switch-off below (default now) | 13/15 | 114 min |

- **localmend didn't help here; the first run with fixes even scored lower.** Every new task re-read
  all ~12k tokens (~150 s) in every run. Gemma uses sliding-window attention, and the
  server can only restore its cache at a few saved points. With OpenCode's prompt one of them
  fell inside the shared part ([OpenCode on Gemma](#gemma-4-e4b-on-ollama)); with Claude Code's none did. So the prefix fix gained
  nothing, and the note it moved was one more block in front of the task: in 3 tasks Gemma
  answered that note ("I have received the system reminders… ready to assist") and stopped.
  The run without fixes had none of these.
- localmend now notices this case: when two new sessions in a row start with a prompt it has
  sent before and the server still reuses nothing, it stops moving parts for new sessions (it
  still drops the billing line) and says so once. In the re-run it switched off after the 3rd
  task; the only "ready to help" stop was in task 2, before that. On both Qwen runs above it
  never triggers.
- The re-run was slower because the model took more steps (100 requests vs 80; one task alone
  took 17 min), not from re-reading, which was about the same in all three runs (35–39 min).
  verify's checks cost ~27 min in both runs with it. With one run each, 12 vs 13 passed is noise.
- For Claude Code with Gemma on Ollama, connecting Claude Code to Ollama directly works and
  is what we'd suggest for now.

## Reproduce the benchmark

```bash
python bench/run.py --label base  --base-url http://127.0.0.1:8080/v1 --model qwen --opencode /path/to/opencode
python bench/run.py --label fixed --base-url http://127.0.0.1:4747/v1 --model qwen --opencode /path/to/opencode
python bench/compare.py bench/results/base bench/results/fixed
```

Each run uses its own isolated agent config and home dir, so your own setup is never
touched. `--harness aider`, `qwen`, `cline` and `codex` run those apps;
`--harness hermes` runs Hermes Agent (needs ≥64k server context);
`--harness claude --base-url http://127.0.0.1:4747` runs Claude Code (non-interactive; file edits and a
short list of commands such as python, pytest, ls and grep are pre-approved, see `CLAUDE_TOOLS`).

The chart at the top of the README is drawn from a trace with `python docs/make_demo.py TRACE.jsonl`.
