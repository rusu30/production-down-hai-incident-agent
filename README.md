# Production Down Hai — Incident Agent

I am Sumedh Lokhande, an SRE / Cloud / Platform Engineer from Hyderabad. I built this small agent to debug a Kubernetes CrashLoopBackOff pod the way I debug production: **Basics → Find the Bottleneck → Solution**.

The agent has three tools — pod events, pod logs, and a runbook search — and one realistic bug: in v1, the log tool returns the full ~5,000-line log file on every call, just to find one error line. I use Sentry Agent Tracing to see exactly where the tokens go, then fix the tool in v2.

All data here is synthetic sample data. No real cluster, client, or employer information is used.

## Basics

An incident agent needs evidence before it can diagnose anything:

1. `get_pod_events` — what Kubernetes saw (restarts, OOMKilling, BackOff).
2. `get_pod_logs` — what the application printed before it died.
3. `search_runbook` — what my own runbook says about the symptom.

The sample incident: `payments-api` in CrashLoopBackOff, restart count 6, last termination OOMKilled with exit code 137, memory limit 256Mi. The actual error line is buried inside a ~5,000-line log.

## Find the Bottleneck

In v1, `get_pod_logs` returns the entire log file. The agent calls it twice during the investigation, so the full log enters the model context again and again. The diagnosis is still correct — but the token bill is not. This is the same mistake a human makes when they dump `kubectl logs` without `grep`: the evidence is there, but you pay to read 4,999 lines of noise.

With `SENTRY_DSN` set, every run sends an agent trace to Sentry: `gen_ai.invoke_agent` → `gen_ai.chat` → `gen_ai.execute_tool`, with token usage on the chat spans and result size on the tool spans. The fat chat span after the log tool call is the bottleneck, visible in one screenshot.

## Solution

Filter at the tool, like an SRE does:

- v2 `get_pod_logs` returns only error/warning lines plus the last 50 lines.
- Repeat calls in the same run are served from a per-run cache instead of re-reading the file.
- The diagnosis stays the same; the context shrinks dramatically.

Run the comparison yourself:

```bash
python3 agent.py --mode compare
```

Example output from my local run (mock model, token counts estimated from real context size at ~4 chars/token):

```text
=== Before / after ===
v1 total tokens : 676,990
v2 total tokens : 9,794
tokens saved    : 667,196 (98.6% fewer)
```

Your exact numbers will print from your own run. With a real model the provider's reported token usage is used instead of the estimate.

## Real run — 19 Dec 2026

I also ran the same comparison against a real model (`openai/gpt-oss-20b` on Groq's free tier) with Sentry Agent Tracing on. The Groq run uses the same incident scaled to 180 log lines, because the free tier allows about 8,000 tokens/minute and the full 5,000-line sample is ~135k tokens.

| Metric | v1 (full log) | v2 (filtered + cache) |
|---|---|---|
| Total tokens | 16,506 | 5,894 |
| Tokens saved | — | **10,612 (64.3% fewer)** |
| Wall-clock latency | 61.805s | 1.739s |
| Sentry agent run | 1.03 min | 1.74s |

Across both runs Sentry recorded 2 agent runs, 8 LLM calls, 6 tool calls and 38 spans, with an estimated total model cost of $0.00187. One honest note: part of the v1 wall-clock time is Groq free-tier rate-limit waiting, triggered precisely because the run burned so many tokens so fast — the token explosion is what pushed it into the rate limit. Same incident, same model, same correct OOMKilled diagnosis in both versions; only the evidence got smaller.

## Run it

No API key needed for the default run — a deterministic mock model follows the same investigation steps offline:

```bash
python3 agent.py --mode compare   # v1 vs v2, before/after numbers
python3 agent.py --mode v1        # only the bottleneck version
python3 agent.py --mode v2        # only the fixed version
```

Optional: real model through Groq's free tier, and Sentry tracing. Put your keys in a `.env` file next to `agent.py` (see `.env.example`) — it is loaded automatically and gitignored, never commit it:

```bash
pip install -r requirements.txt
# create .env with GROQ_API_KEY=... and SENTRY_DSN=...
python3 agent.py --mode compare --model groq
```

See `.env.example` for the variables. `.env` is gitignored. The Groq run
uses the same incident scaled to 180 log lines because Groq's free tier is
about 8,000 tokens/minute and the full 5,000-line sample is ~135k tokens;
the offline mock comparison above uses the full sample.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

## What I learned

- Tool results are the token bill. Whatever a tool returns, the model pays to read — on every later turn too.
- Filter evidence at the tool boundary, the same way I grep logs in production.
- Cache repeat tool calls inside a run; re-reading the same file is pure waste.
- Traces beat guesses: the Sentry waterfall showed the fat span immediately, no log archaeology needed.

More of my work: https://sumedhlokhande.in/open-source/ · https://github.com/rusu30
