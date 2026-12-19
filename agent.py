"""Production Down Hai Incident Agent.

A small agent that debugs a sample CrashLoopBackOff pod with three tools:
pod events, pod logs, and a runbook search.

Two versions of the log tool show the bottleneck clearly:
  v1  get_pod_logs returns the full ~5,000-line log on every call.
  v2  get_pod_logs returns error/warning lines + the last 50 lines,
      and repeat calls in the same run come from a cache.

Runs with no API key by default (deterministic mock model). Set
GROQ_API_KEY to use a real model through Groq's OpenAI-compatible API.
Set SENTRY_DSN to send agent traces to Sentry. Keys come from the
environment only; nothing is hardcoded.

Usage:
    python3 agent.py --mode compare
    python3 agent.py --mode v1
    python3 agent.py --mode v2
    GROQ_API_KEY=... SENTRY_DSN=... python3 agent.py --mode compare --model groq
"""

from __future__ import annotations

import argparse
import math
import os
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from tools import IncidentTools
from tracing import Tracer


def load_env_file(path: str | Path = ".env") -> None:
    """Load KEY=VALUE lines from a local .env file, if present.

    Values already set in the real environment win. This uses only the
    standard library, so creating .env next to agent.py is enough --
    no extra package and no export commands needed.
    """
    env_path = Path(path)
    if not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value

SYSTEM_PROMPT = (
    "You are an SRE incident agent. Debug the CrashLoopBackOff pod using the "
    "tools. Check events first, then logs, then the runbook. Finish with the "
    "root cause and the fix, in Basics, Bottleneck, Solution format."
)
USER_PROMPT = "Pod payments-api in namespace production is in CrashLoopBackOff. Find the root cause and the fix."


def estimate_tokens(text: str) -> int:
    """Rough token estimate (~4 chars per token) used for the mock model.

    With a real model the provider's reported usage is used instead.
    """
    return math.ceil(len(text) / 4)


@dataclass
class RunResult:
    mode: str
    model: str
    tool_calls: list[str] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    latency_seconds: float = 0.0
    diagnosis: str = ""

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens


# --------------------------------------------------------------------------
# Mock model: deterministic, no API key, no network.
# It follows the same investigation an SRE would: events -> logs -> logs
# again to verify -> runbook -> diagnosis. The repeat log call is deliberate:
# in v1 it re-reads the full file, in v2 the cache answers.
# --------------------------------------------------------------------------

MOCK_PLAN = ["get_pod_events", "get_pod_logs", "get_pod_logs", "search_runbook"]


def run_mock(mode: str, tracer: Tracer) -> RunResult:
    tools = IncidentTools(mode=mode)
    result = RunResult(mode=mode, model="mock (offline, deterministic)")
    conversation_id = uuid.uuid4().hex[:12]
    context = SYSTEM_PROMPT + "\n" + USER_PROMPT
    tool_outputs: dict[str, str] = {}

    start = time.perf_counter()
    with tracer.span(
        "gen_ai.invoke_agent",
        "invoke_agent production-down-hai-incident-agent",
        **{"gen_ai.conversation.id": conversation_id, "agent.mode": mode},
    ):
        for tool_name in MOCK_PLAN:
            # Model turn: the whole context so far is the input.
            with tracer.span("gen_ai.chat", "chat mock-model") as chat_span:
                result.input_tokens += estimate_tokens(context)
                decision = f"I will call {tool_name} next."
                result.output_tokens += estimate_tokens(decision)
                Tracer.set_data(chat_span, "gen_ai.usage.input_tokens", estimate_tokens(context))
                Tracer.set_data(chat_span, "gen_ai.usage.output_tokens", estimate_tokens(decision))
            context += "\n" + decision

            with tracer.span(
                "gen_ai.execute_tool",
                f"execute_tool {tool_name}",
                **{"gen_ai.tool.name": tool_name},
            ) as tool_span:
                output = getattr(tools, tool_name)()
                Tracer.set_data(tool_span, "tool.result_chars", len(output))
                Tracer.set_data(tool_span, "tool.result_tokens_est", estimate_tokens(output))
            result.tool_calls.append(tool_name)
            tool_outputs[tool_name] = output
            context += f"\n[{tool_name} result]\n" + output

        with tracer.span("gen_ai.chat", "chat mock-model") as chat_span:
            result.input_tokens += estimate_tokens(context)
            result.diagnosis = diagnose(tool_outputs)
            result.output_tokens += estimate_tokens(result.diagnosis)
            Tracer.set_data(chat_span, "gen_ai.usage.input_tokens", estimate_tokens(context))
            Tracer.set_data(chat_span, "gen_ai.usage.output_tokens", estimate_tokens(result.diagnosis))

    result.latency_seconds = time.perf_counter() - start
    return result


def diagnose(tool_outputs: dict[str, str]) -> str:
    evidence = "\n".join(tool_outputs.values())
    if "OOMKilled" in evidence and "137" in evidence:
        return (
            "Basics: the payments-api pod keeps restarting (CrashLoopBackOff, restart count 6).\n"
            "Find the Bottleneck: last termination reason is OOMKilled with exit code 137. "
            "The log shows OutOfMemoryError and heap usage above 85% of the 256Mi memory limit "
            "before the kernel killed the container.\n"
            "Solution: raise the memory limit if the node has capacity, check JVM -Xmx plus "
            "native memory fits inside the limit, hunt the heap growth, and alert at 80% of limit."
        )
    return "Could not confirm the root cause from the sample evidence."


# --------------------------------------------------------------------------
# Real model via Groq (OpenAI-compatible). Only used when explicitly
# requested and GROQ_API_KEY is present in the environment.
# --------------------------------------------------------------------------

TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "get_pod_events",
            "description": "Get Kubernetes events for the crashing pod.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_pod_logs",
            "description": "Get logs for the crashing pod.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_runbook",
            "description": "Search the incident runbook.",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
            },
        },
    },
]


def run_groq(mode: str, tracer: Tracer) -> RunResult:
    api_key = os.environ.get("GROQ_API_KEY", "").strip()
    if not api_key:
        raise SystemExit("GROQ_API_KEY is not set. Export it first, or use --model mock.")
    try:
        from openai import OpenAI
    except ImportError:
        raise SystemExit("openai package not installed. Run: pip install -r requirements.txt")

    model_name = os.environ.get("GROQ_MODEL", "openai/gpt-oss-20b")
    client = OpenAI(api_key=api_key, base_url="https://api.groq.com/openai/v1")
    # Groq's free tier allows about 8,000 tokens/minute for this model. The
    # full 5,000-line sample is ~135k tokens, so a real-model run uses the
    # same incident scaled to 180 lines. The offline mock still uses 5,000.
    tools = IncidentTools(mode=mode, log_lines=180)
    print("Groq free-tier sample: 180 log lines (offline mock uses 5,000).")
    result = RunResult(mode=mode, model=f"groq:{model_name}")
    conversation_id = uuid.uuid4().hex[:12]
    messages = [
        {
            "role": "system",
            "content": SYSTEM_PROMPT
            + " Call each tool exactly once, in this order: get_pod_events, "
            "get_pod_logs, search_runbook. Then give the final diagnosis.",
        },
        {"role": "user", "content": USER_PROMPT},
    ]
    completed_tools: set[str] = set()

    start = time.perf_counter()
    with tracer.span(
        "gen_ai.invoke_agent",
        "invoke_agent production-down-hai-incident-agent",
        **{"gen_ai.conversation.id": conversation_id, "agent.mode": mode},
    ):
        for _ in range(8):
            with tracer.span("gen_ai.chat", f"chat {model_name}") as chat_span:
                for attempt in range(3):
                    try:
                        response = client.chat.completions.create(
                            model=model_name,
                            messages=messages,
                            tools=TOOL_SCHEMAS,
                            temperature=0,
                            max_tokens=700,
                        )
                        break
                    except Exception as exc:
                        if getattr(exc, "status_code", None) != 429 or attempt == 2:
                            raise
                        print("Groq free-tier limit reached; waiting 65 seconds, then retrying...", flush=True)
                        time.sleep(65)
                if response.usage:
                    result.input_tokens += response.usage.prompt_tokens
                    result.output_tokens += response.usage.completion_tokens
                    Tracer.set_data(chat_span, "gen_ai.usage.input_tokens", response.usage.prompt_tokens)
                    Tracer.set_data(chat_span, "gen_ai.usage.output_tokens", response.usage.completion_tokens)
            message = response.choices[0].message
            messages.append(message.model_dump(exclude_none=True))
            if not message.tool_calls:
                result.diagnosis = message.content or ""
                break
            for call in message.tool_calls:
                tool_name = call.function.name
                with tracer.span(
                    "gen_ai.execute_tool",
                    f"execute_tool {tool_name}",
                    **{"gen_ai.tool.name": tool_name},
                ) as tool_span:
                    if tool_name in completed_tools:
                        output = "[already fetched in this run; use the earlier result]"
                    else:
                        output = getattr(tools, tool_name)()
                        completed_tools.add(tool_name)
                    Tracer.set_data(tool_span, "tool.result_chars", len(output))
                    Tracer.set_data(tool_span, "tool.result_tokens_est", estimate_tokens(output))
                result.tool_calls.append(tool_name)
                messages.append(
                    {"role": "tool", "tool_call_id": call.id, "content": output}
                )
    result.latency_seconds = time.perf_counter() - start
    return result


def print_result(result: RunResult) -> None:
    print(f"--- mode={result.mode}  model={result.model} ---")
    print(f"tool calls      : {len(result.tool_calls)} ({', '.join(result.tool_calls)})")
    print(f"input tokens    : {result.input_tokens:,}")
    print(f"output tokens   : {result.output_tokens:,}")
    print(f"total tokens    : {result.total_tokens:,}")
    print(f"latency         : {result.latency_seconds:.3f}s")
    print("diagnosis:")
    print(result.diagnosis)
    print()


def main() -> None:
    parser = argparse.ArgumentParser(description="Production Down Hai Incident Agent")
    parser.add_argument("--mode", choices=["v1", "v2", "compare"], default="compare")
    parser.add_argument("--model", choices=["mock", "groq"], default="mock")
    args = parser.parse_args()

    load_env_file(Path(__file__).with_name(".env"))
    tracer = Tracer()
    print(f"Sentry tracing: {'ON (traces will be sent)' if tracer.enabled else 'OFF (set SENTRY_DSN to enable)'}")
    print()

    runner = run_groq if args.model == "groq" else run_mock
    modes = ["v1", "v2"] if args.mode == "compare" else [args.mode]
    results = []
    for mode in modes:
        result = runner(mode, tracer)
        results.append(result)
        print_result(result)

    if len(results) == 2:
        v1, v2 = results
        saved = v1.total_tokens - v2.total_tokens
        pct = (saved / v1.total_tokens * 100) if v1.total_tokens else 0.0
        print("=== Before / after ===")
        print(f"v1 total tokens : {v1.total_tokens:,}")
        print(f"v2 total tokens : {v2.total_tokens:,}")
        print(f"tokens saved    : {saved:,} ({pct:.1f}% fewer)")
        print(f"v1 latency      : {v1.latency_seconds:.3f}s")
        print(f"v2 latency      : {v2.latency_seconds:.3f}s")
        if args.model == "mock":
            print("(mock model: token counts are estimates from real context size, ~4 chars/token)")

    tracer.flush()


if __name__ == "__main__":
    main()
