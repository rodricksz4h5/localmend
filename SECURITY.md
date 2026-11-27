# Security

## Reporting a vulnerability

Please report security problems privately through GitHub: the repository's **Security** tab →
**Report a vulnerability**. Don't open a public issue for them. You'll get an answer as soon as
possible, and credit in the fix if you'd like it.

## What localmend protects against

localmend is a local proxy. It has no login, so it relies on only being reachable from your own
machine:

- **It listens on `127.0.0.1` only** by default. `--host 0.0.0.0` makes it reachable from your
  network **without any password**: anyone there could use your model through it, and reach
  everything else your model server offers, e.g. Ollama's `/api/pull` and `/api/delete`. Only do
  that on a network you trust.
- **DNS rebinding:** on a loopback address (`127.0.0.1`, `localhost`, `::1`) it only answers
  requests addressed to `localhost`, `127.0.0.1` or `[::1]`, so a web page can't reach it by
  pointing its own domain name at your machine.
- **Requests from web pages:** it refuses requests that web pages on other sites send to it (any
  `Origin` that isn't `localhost`, `*.localhost` or `127.0.0.1`). Coding agents send no `Origin`;
  web apps you run on `localhost`, browser extensions, VS Code webviews and Tauri apps still work.
  A page opened from a file (`Origin: null`) does not. With `--host`, pages served from a private
  address (e.g. a web UI on `192.168.x.x`) are accepted too; pages from the internet never are.
- **Size limits:** request bodies over 64 MB are refused, and the parts that analyse prompts run
  in linear time with caps, so a crafted request can't stall the proxy.
- **Untrusted data:** malformed requests, odd answers from the model server and crafted trace
  files are handled without crashing, and `doctor`/`report` clean the names and labels they
  print from a trace, so a crafted trace can't send control codes to your terminal.

## Your data

- localmend only talks to the `--upstream` server you give it. It sends nothing anywhere else and
  has no telemetry.
- **Traces contain your full prompts, code and the model's answers.** They are only written when
  you ask (`--observe` or `--trace`), go to your user data folder (not your project), and on Linux
  and macOS are readable only by you. Read one before sharing it.
