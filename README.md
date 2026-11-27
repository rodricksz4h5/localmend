# localmend

**Find out why your coding agent is slow or wrong on a local model, and fix it.**

Coding agents (Claude Code, OpenCode, Aider, Hermes, Qwen Code, Cline, …) are built for big cloud
models. Point them at a 4B–9B model on your own machine and they often waste minutes per task,
or say "done" without checking. localmend sits between your agent and your model server
(llama.cpp or Ollama), shows you what is going wrong, and fixes what a proxy can fix, without
changing the agent or the model.

```
your agent  ──►  localmend :4747  ──►  llama.cpp / Ollama
```

- `localmend check`: is your model server set up for agents? (about a minute)
- `localmend doctor`: what does *your* agent waste time on? (reads a recorded session)
- `localmend serve`: the proxy, with fixes for the problems doctor finds

![localmend doctor on a recorded Claude Code session, and the measured time for 15 tasks](docs/demo.svg)

<sub>Real output for the run without the cache fix; bars from the Claude Code table below.
Redraw with `python docs/make_demo.py TRACE.jsonl`.</sub>

## Per app

Measured on one laptop without a GPU (i7-1260P, Intel Iris Xe, 16 GB), Qwen3.5-4B unless noted.
Details and the honest caveats are under [Results](#results).

| App | What `doctor` found | What localmend changes |
|---|---|---|
| **OpenCode** 2.3 / 1.19 | Changing prompt, slow title requests, finishes without testing | 3 wrong answers → 0 (2.3); 1.6x faster (1.19); 2.2x on Ollama |
| **Claude Code** | Fails outright on Qwen3.5 + llama.cpp (late system message); billing line breaks the cache | Works at all; 84 → 52 min for 15 tasks |
| **Hermes Agent** | Workspace info in the prompt: full re-read per task | 31% faster, same results (15/15) |
| **Aider** | Commit message request thinks for 10+ min, then retried | Commit messages in 7–12 s; 3/3 tasks done |
| **Qwen Code** | Memory folder path in the prompt: full re-read per task | Re-reads 16 → 4, but total time about even |
| **Cline CLI** | Healthy: small prompt, tests its own work | Nothing needed |
| **Codex CLI** | Fails outright on Qwen3.5 + llama.cpp (developer message after its instructions) | Works at all (sysmerge); see the note below |
| **Free Claude Code** (Claude Code via FCC, llama.cpp) | Every new task re-reads the whole prompt; FCC gives up after 120 s and resends | 16.4 → 10.1 min for 3 tasks, no more timeouts |
| **Odysseus** (chat) | `think: false` ignored by Ollama | 2.7x less waiting |
| Gemma 4 E4B (OpenCode / Claude Code, Ollama) | Same problems, model-specific cache limits | 14/15 vs 13/15 with OpenCode; no help with Claude Code |

Not every app needs it, and `doctor` says so. Run it on your own sessions before deciding.

## Connect your app

Start the proxy in front of your model server, then point the app at `http://127.0.0.1:4747/v1`
(any API key works, e.g. `local`; with llama.cpp any model name works, with Ollama use its name,
e.g. `qwen3.5:4b`):

```bash
localmend serve --upstream http://127.0.0.1:8080      # llama.cpp; Ollama: http://127.0.0.1:11434
```

**OpenCode**: a provider in `opencode.json`:

```json
{
  "provider": {"local": {
    "npm": "@ai-sdk/openai-compatible",
    "options": {"baseURL": "http://127.0.0.1:4747/v1"},
    "models": {"qwen": {"tool_call": true, "limit": {"context": 32768, "output": 4096}}}
  }},
  "model": "local/qwen"
}
```

**Claude Code**: see [the Claude Code settings](#claude-code-settings) below
(`ANTHROPIC_BASE_URL=http://127.0.0.1:4747`, no `/v1`).

**Hermes Agent**: in `config.yaml` (64k context or more, Hermes' own minimum):

```yaml
model:
  provider: custom
  base_url: http://127.0.0.1:4747/v1
  default: qwen
  context_length: 65536
```

**Aider**:

```bash
OPENAI_API_BASE=http://127.0.0.1:4747/v1 OPENAI_API_KEY=local aider --model openai/qwen
```

**Qwen Code**:

```bash
qwen --auth-type openai --openai-base-url http://127.0.0.1:4747/v1 --openai-api-key local -m qwen
```

**Cline CLI**:

```bash
cline auth -p openai -k local -m qwen -b http://127.0.0.1:4747/v1
```

**Codex CLI**: in `~/.codex/config.toml`:

```toml
model = "qwen"
model_provider = "local"
model_context_window = 32768

[model_providers.local]
name = "local"
base_url = "http://127.0.0.1:4747/v1"
wire_api = "responses"
```

**Free Claude Code (FCC)**: in `~/.fcc/.env`, point its local provider at localmend instead of the
model server, and start localmend with `--upstream` set to the model server:

```bash
MODEL="llamacpp/qwen"
LLAMACPP_BASE_URL="http://127.0.0.1:4747/v1"
```

(Measured with llama.cpp. FCC's LM Studio and Ollama providers speak the same API, so
`LM_STUDIO_BASE_URL` / `OLLAMA_BASE_URL` pointed at localmend should work the same way; not measured yet.)

**Anything else** with an "OpenAI-compatible" provider setting (Continue, Kilo, Goose, Open WebUI, …):
base URL `http://127.0.0.1:4747/v1`. These are not measured yet; run `doctor` on a session to see
whether localmend helps.

## Why

Coding agents are built for big cloud models. Run them against a 4B–9B model on a
laptop and three things go wrong that a proxy can fix without touching the agent or the model:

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
| **check** | `localmend check` tests your model server the way an agent will use it, in about a minute: context size, prompt reading speed, cache reuse, chat template, thinking switch, GPU. Each problem comes with what to do. | — |
| **doctor** | `localmend doctor trace.jsonl` reads a recorded session and tells you which of these problems your agent has, where in the prompt the cache breaks, and how much time each one cost. | — |
| **prefix** fix | Moves the changing parts of the system prompt (date, cwd, env block) into the first user message, so the prefix is byte-identical across sessions. Known patterns plus automatic learning of the volatile region. | new session's first request: 167 s → 6.6 s |
| **verify** fix | If the model edited files, ran nothing since, and is about to give its final answer, the answer is held and the model is asked once to run one quick check. A few turns later it is asked to wrap up. The agent never sees any of this, and the server's prompt cache stays valid throughout. | failures 3 → 0 on OpenCode 2.3 |
| **sidecalls** fix | Recognised side requests (title generation, memory extraction) get thinking off; titles also get a short output cap. Agent turns are never touched. | title: 100–800 s → ~10 s |
| **think-flag** fix | If the app asks for no thinking with `think: false`, which Ollama's OpenAI-style endpoint silently ignores, the server's own switch is sent instead. Only acts on an explicit `false`. | Odysseus chat: 2.7x less waiting |
| **sysmerge** fix | Many chat templates (Qwen3.x and others) accept one system message, first, and fail the request otherwise ("System message must be at the beginning"). Claude Code and some other apps send more later on. When the server rejects a request for this, the later system messages are moved into the conversation at the same spot and the request is retried; from then on this is done up front for that model. | Claude Code + Qwen3.5: every request fails → works |

Every fix is on by default and can be switched off (`--no-prefix`, `--no-verify`, `--no-sidecalls`, `--no-think-flag`,
`--no-sysmerge`). `--observe` turns them all off except sysmerge, which only acts on requests the server
would otherwise refuse.

## Results

15 coding tasks (bug fixes, multi-file features, refactors), each graded by a hidden
test file the agent never sees. Qwen3.5-4B Q4_K_M on llama.cpp (Vulkan), 20k context,
on a laptop (i7-1260P, Iris Xe iGPU, 16 GB RAM, **no discrete GPU**).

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

**Hermes Agent** (the same 15 tasks, 64k context). Hermes already checks its own edits and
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

**Aider** (3 tasks, its default settings, 32k context). Aider's own prompt is small and stable,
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

**Qwen Code** (the same 15 tasks, `--yolo`, 32k context). Qwen Code puts the project's memory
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

**Cline CLI** (3 tasks, `-y`, 32k context). Cline needs no help here: its prompt is small
(~4.5k characters of system prompt) and only a short tail of it changes per task, and it runs the
tests itself before finishing. 3/3 in 7.0 min without localmend, 3/3 in 8.4 min with it, which is
within run-to-run noise. `doctor` reports it as healthy apart from that small cache change.

**Codex CLI** (0.144, a smoke test, not the suite). Codex uses the Responses API and sends a
"developer" message right after its instructions. Qwen3.5's template refuses a second system
message, so on llama.cpp every request fails (HTTP 500) and Codex gives up. localmend folds
that message into the instructions (sysmerge) and Codex works. What it can't fix: for a model
Codex doesn't know, its instructions say to edit files with an `apply_patch` tool that it then
doesn't offer. On Windows the 4B model kept printing the file with a PowerShell command instead
of writing it, 40 turns without progress. A bigger model may cope; we haven't measured one yet.

**Free Claude Code** (FCC, a router that lets Claude Code and other agents use many model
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

**Ollama** (OpenCode 2.3, the same model as Ollama's `qwen3.5:4b`, Ollama 0.40, iGPU on, 20k context)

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

**Gemma 4 E4B on Ollama** (OpenCode 2.3, `gemma4:e4b`, same settings)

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

**Odysseus** (chat workspace, not a coding agent; Qwen3.5-4B on Ollama). 3 chats,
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

**Claude Code** (2.1.330, Qwen3.5-4B on llama.cpp Vulkan, 32k context). Claude Code talks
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
  With Gemma 4 it didn't help either, see below.

**Gemma 4 E4B with Claude Code on Ollama** (`gemma4:e4b`, the same 15 tasks, one run each):

| Claude Code → localmend → Ollama | passed | time |
|---|---|---|
| fixes off (`--no-prefix --no-verify`) | 12/15 | 83 min |
| all fixes (default at the time) | 10/15 | 91 min |
| all fixes, with the switch-off below (default now) | 13/15 | 114 min |

- **localmend didn't help here; the first run with fixes even scored lower.** Every new task re-read
  all ~12k tokens (~150 s) in every run. Gemma uses sliding-window attention, and the
  server can only restore its cache at a few saved points. With OpenCode's prompt one of them
  fell inside the shared part (see above); with Claude Code's none did. So the prefix fix gained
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

<a id="claude-code-settings"></a>
To run Claude Code this way:

```bash
export ANTHROPIC_BASE_URL=http://127.0.0.1:4747     # just the address, no /v1
export ANTHROPIC_AUTH_TOKEN=local
export ANTHROPIC_MODEL=qwen ANTHROPIC_DEFAULT_HAIKU_MODEL=qwen   # llama-server takes any name; Ollama: e.g. qwen3.5:4b
export CLAUDE_CODE_MAX_CONTEXT_TOKENS=32768         # your server's context; else Claude Code assumes 1M and overflows it
export CLAUDE_CODE_MAX_OUTPUT_TOKENS=4096           # needed with the line above: Claude Code keeps room for a 32k
                                                    # reply, so a 32k window looks full and it compacts every turn
export API_TIMEOUT_MS=3600000                       # a session's first request can take minutes on a laptop
claude
```

PowerShell:

```powershell
$env:ANTHROPIC_BASE_URL="http://127.0.0.1:4747"; $env:ANTHROPIC_AUTH_TOKEN="local"; $env:ANTHROPIC_MODEL="qwen"
$env:ANTHROPIC_DEFAULT_HAIKU_MODEL="qwen"; $env:CLAUDE_CODE_MAX_CONTEXT_TOKENS="32768"; $env:CLAUDE_CODE_MAX_OUTPUT_TOKENS="4096"
$env:API_TIMEOUT_MS="3600000"
claude
```

On Ollama, its default settings cost more than any of the problems above. localmend warns about both when it sees them:

- **Context 4096**: longer prompts are cut silently from the front. An agent's 10k
  system prompt arrives as 2k, so the model never sees its instructions or tools.
  Set `OLLAMA_CONTEXT_LENGTH=32768` (or at least 20k).
- **No iGPU**: on Intel iGPUs Ollama runs on the CPU unless `OLLAMA_IGPU_ENABLE=1`.
  On this laptop that took prompt reading from 54 to 88 tokens/s.

## Quick start

```bash
# 1. a local model server, e.g. llama.cpp
llama-server -m Qwen3.5-4B-Q4_K_M.gguf --jinja -ngl 99 -c 32768 --port 8080   # agents need 20k+

#    or Ollama: OLLAMA_CONTEXT_LENGTH=32768 OLLAMA_IGPU_ENABLE=1 ollama serve   (upstream :11434)

# 2. the proxy (uv brings its own Python if yours is older than 3.10)
uv tool install git+https://github.com/rodricksz4h5/localmend      # or: pipx install git+...
localmend check --upstream http://127.0.0.1:8080     # a minute: is the server set up for agents?
localmend serve --upstream http://127.0.0.1:8080

# 3. point your agent at http://127.0.0.1:4747/v1, see "Connect your app" above
```

**On a Mac** the same steps work; the server side is:

```bash
brew install llama.cpp                 # Metal (Apple GPU) support is built in
llama-server -m Qwen3.5-4B-Q4_K_M.gguf --jinja -c 32768 --port 8080

# or the Ollama app: raise its context length in Settings, or
launchctl setenv OLLAMA_CONTEXT_LENGTH 32768    # then quit and reopen Ollama
```

No `OLLAMA_IGPU_ENABLE` there: on Apple Silicon Ollama uses the GPU by itself. LM Studio and
`mlx_lm.server` also speak the OpenAI API, so localmend can sit in front of them too
(`--upstream http://127.0.0.1:1234` for LM Studio). On LM Studio 0.4.29 (Windows, tested with `check`
and single requests, no agent run yet): it accepts a late system message, ignores the usual
no-thinking switch but honours `reasoning_effort: "none"`, which localmend sends to it; `check`
reads its loaded context size.

Each request prints one line: time, prompt tokens read vs reused, thinking length, and
which fixes fired (`--quiet` turns this off).

### Diagnose your own setup

First the server on its own, about a minute, no agent needed:

```bash
localmend check --upstream http://127.0.0.1:11434      # Ollama; llama.cpp is the default :8080
```

```
ok server: ollama at http://127.0.0.1:11434, model qwen3.5:4b
PROBLEM context: 4,096 tokens. Coding agents send 10-22k tokens per request before any work, ...
  do: set OLLAMA_CONTEXT_LENGTH=32768 and restart Ollama (or raise it in the app's Settings)
ok speed: reads 39 prompt tokens/s, so an agent's ~14k-token prompt takes ~355 s to read whenever the cache misses.
ok cache: a second prompt with the same start skipped the shared part (reused 1,325 of 1,837 tokens, ...
PROBLEM gpu: Ollama runs this model on the CPU only, which is several times slower.
  do: On Intel/AMD integrated GPUs Ollama skips the GPU unless you set OLLAMA_IGPU_ENABLE=1 and restart it ...
ok chat template: accepts a system message after the start.
PROBLEM thinking: the app's `think: false` is ignored, so the model thinks anyway (19 s for a one-number answer). ...
  do: run your app through `localmend serve`, which sends the server's own no-thinking switch.
```

(Real output on the test laptop, with Ollama left at its defaults; reading speed varies from run to run.) Then what your agent
actually does with it:

```bash
localmend serve --observe --upstream http://127.0.0.1:11434   # all fixes off, records a trace
# ... use your agent normally for a few tasks, then stop with Ctrl+C: the report prints ...
localmend doctor                                               # the same report again, any time (newest trace)
```

A trace holds your full prompts, code and the model's answers, so `--observe` saves it in
your own user folder, never in the project you're working in (where it could be committed by
accident): `%LOCALAPPDATA%\localmend\traces` on Windows, `~/Library/Application Support/localmend/traces`
on macOS, `~/.local/share/localmend/traces` on Linux. One file per run; on Linux and macOS
only you can read them. `--trace FILE` lets you choose the file.

```
151 requests, 12 sessions, 92.1 min of model time
Re-reading prompts: 28.5 min (31% of model time).
PROBLEM cache: the system prompt changed 14 time(s) between requests. First change at
  char 21,754 of 22,328 (97% in) ...
  do: run your app through `localmend serve` ...: its prefix fix moves the changing part out ...
PROBLEM side calls: 16 title request(s) took 6.2 min ...
  do: ... its sidecalls fix turns thinking off and caps the answer for these short requests.
PROBLEM unverified finish: 14 time(s) the model edited files and tried to finish
  without running anything since.
  do: ... its verify fix asks once to run a check before finishing.
```

`localmend report` (newest trace, or `report FILE`) lists every request: time, tokens re-read vs cached,
and which fixes fired.

**Traces contain your full prompts and the model's answers** (code, file contents,
anything you typed). They stay on your machine; read one before sharing it.

### Notes

- `--upstream` takes the server address with or without `/v1`.
- The proxy listens on `127.0.0.1` only. `--host 0.0.0.0` makes it reachable from your
  network **without any password**: anyone there could use your model through it, and reach
  everything else your model server offers, e.g. Ollama's `/api/pull` and `/api/delete`.
- If the model server isn't running (or llama.cpp is still loading the model), requests
  get a clear `502` and localmend recognises the server as soon as it is ready.
- On a loopback address (`127.0.0.1`, `localhost`, `::1`) the proxy only answers requests addressed to `localhost`/`127.0.0.1`/`[::1]`, so a
  web page can't reach it through DNS rebinding, and it refuses requests sent by web pages
  from other sites (any `Origin` that isn't `localhost`, `*.localhost` or `127.0.0.1`). Coding
  agents send no `Origin`; web apps you run on `localhost`, browser extensions, VS Code webviews
  and Tauri apps still work. A page opened from a file (`Origin: null`) does not. With `--host`,
  pages served from a private address (e.g. a web UI on `192.168.x.x`) are accepted too; pages
  from the internet never are. Request bodies over 64 MB are refused.
- When `prefix` learns a changing part of an agent's system prompt, it prints that part
  once. Learning only happens for agents (requests with tools), never for plain chat apps,
  where the changing part is usually a real instruction.

### Known limits

- `/v1/chat/completions` gets every fix; `/v1/messages` (Claude Code) gets prefix, sysmerge and verify;
  `/v1/responses` (Codex CLI) gets sysmerge only, and `doctor` reads it. Everything else (Ollama's
  native `/api/chat`, embeddings) passes through untouched.
- After an edit with no check yet, verify reads each answer in full before passing it on,
  so the app sees no streaming output for those turns. Apps with a short first-byte
  timeout may give up first. `--no-verify` turns this off.
- The wrap-up budget is per task: a new message from you in the same chat resets it.
- Ollama ignores `tool_choice`, so there the wrap-up is a request, not a rule. On llama.cpp's
  `/v1/messages` it is only partly kept: in the Claude Code benchmark the model still called a
  tool in 7 of 12 wrap-ups (the next wrap-up then asks again).

## FAQ

**Why not llama.cpp's `--cache-reuse`?** It can reuse chunks of a prompt after a change, but
not on hybrid models like Qwen3.5, and Ollama has nothing like it. Moving the changing text
out of the system prompt works on every server. If your llama-server runs several slots
(`-np`), a new session may also land in a slot that holds a different prompt.

**Why not just tell the agent "run the tests before you finish" (e.g. in AGENTS.md)?** Try
it: if it works for your model, use `--no-verify`. We haven't measured it against verify
yet. Verify only steps in when the model edited code and ran nothing since, and only once
per task.

**Does it send anything anywhere?** No. It only talks to the `--upstream` you give it. Traces
are written only if you ask for one.

## Related tools

| | finds the cause | fixes it | verify | side calls / thinking |
|---|---|---|---|---|
| [cachekeeper](https://github.com/Monem-Benjeddou/cachekeeper) | cache misses, live | no (observe only) | no | no |
| [local-llm-kv-cache](https://github.com/the-code-foundry/local-llm-kv-cache) | no | saves llama.cpp's cache to disk | no | no |
| [ollama-nothink-proxy](https://github.com/FreeWizardWu/ollama-nothink-proxy) | no | no | no | thinking off for every request |
| [Free Claude Code](https://github.com/Alishahryar1/free-claude-code) | no (`fcc-doctor` collects settings for bug reports) | routes 12 agents to 61 providers, free cloud tiers first | no | per-model thinking settings |
| localmend | cache, side calls, thinking, unverified finish, timeouts (`doctor`) | yes | yes | only for side calls and an explicit `think: false` |

Free Claude Code solves a different problem (which provider, for free) and works with localmend:
put localmend between FCC and your local server (see [Connect your app](#connect-your-app)).
cachekeeper's live per-request view of cache misses is more detailed than ours; use it
alongside if that's what you need (it defaults to port 4141, ours to 4747).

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

## Status

Early. Works with any OpenAI-compatible chat completions server (streaming and
non-streaming), and with Anthropic Messages servers for Claude Code (tested on llama.cpp and Ollama). Measured with Qwen3.5-4B (OpenCode 1.19 and 2.3, Hermes Agent, Aider, Qwen Code, Cline CLI, Codex CLI;
llama.cpp and Ollama), Gemma 4 E4B (OpenCode 2.3, Ollama), Odysseus (Qwen3.5-4B, Ollama) and Claude Code
(Qwen3.5-4B, llama.cpp, directly and via Free Claude Code; Gemma 4 E4B, Ollama).
All measurements so far are from one Windows laptop (Intel iGPU); the tests also pass on
Linux. macOS is not tested on a real Mac yet. More models, apps and machines (Apple Silicon first) are next.

## Development

```bash
pip install -e . pytest
python -m pytest -q       # no model server needed
```
