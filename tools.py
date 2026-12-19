"""Tools for the Production Down Hai Incident Agent.

All data is synthetic sample data. No real cluster, client, or employer
information is used anywhere in this project.
"""

from __future__ import annotations

import re
from pathlib import Path

DATA_DIR = Path(__file__).parent / "data"

ERROR_PATTERN = re.compile(r"\b(ERROR|WARN|WARNING|FATAL|OOMKilled|CrashLoopBackOff|exit code 137)\b", re.IGNORECASE)


def generate_log_lines(count: int) -> list[str]:
    """Generate the same synthetic incident at any sample size.

    The offline mock uses 5,000 lines to show the full bottleneck. A real
    free-tier model run uses a smaller sample (see agent.py) because the
    full file is ~135k tokens and cannot fit that model's per-minute limit.
    The error/warning pattern and the v1-vs-v2 contrast stay the same.
    """
    if count < 60:
        raise ValueError("log sample must contain at least 60 lines")
    error_at = max(2, round(count * 0.8642))
    warn_at = {max(1, round(count * fraction)) for fraction in (0.24, 0.52, 0.78, 0.94)}
    warn_at.discard(error_at)
    lines: list[str] = []
    for i in range(1, count + 1):
        minute = (i // 60) % 60
        second = i % 60
        ts = f"2026-12-19T10:{minute:02d}:{second:02d}.000Z"
        if i == error_at:
            lines.append(
                f"{ts} ERROR payments-api OutOfMemoryError: Java heap space; "
                "container memory limit 256Mi exceeded; process killed (OOMKilled, exit code 137)"
            )
        elif i in warn_at:
            lines.append(
                f"{ts} WARN  payments-api heap usage above 85% of the 256Mi memory limit; GC pause increasing"
            )
        elif i % 500 == 0:
            lines.append(f"{ts} INFO  payments-api processed batch checkpoint id={i} status=ok")
        else:
            lines.append(
                f"{ts} INFO  payments-api request handled path=/api/v1/payments status=200 duration_ms={20 + (i % 40)}"
            )
    return lines


def ensure_sample_data() -> None:
    """Create the synthetic sample files if they do not exist yet."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)

    events = DATA_DIR / "pod-events.txt"
    if not events.exists():
        events.write_text(
            """NAMESPACE   LAST SEEN   TYPE      REASON             OBJECT              MESSAGE
production  12m         Normal    Scheduled          pod/payments-api-7d9f8c6b5-x2k4p   Successfully assigned production/payments-api-7d9f8c6b5-x2k4p to node-3
production  11m         Normal    Pulled             pod/payments-api-7d9f8c6b5-x2k4p   Container image "payments-api:1.42.0" already present on machine
production  11m         Normal    Created            pod/payments-api-7d9f8c6b5-x2k4p   Created container payments-api
production  11m         Normal    Started            pod/payments-api-7d9f8c6b5-x2k4p   Started container payments-api
production  9m          Warning   OOMKilling         pod/payments-api-7d9f8c6b5-x2k4p   Memory cgroup out of memory: Killed process 1 (java) total-vm:2147483648kB, anon-rss:262144kB
production  9m          Warning   BackOff            pod/payments-api-7d9f8c6b5-x2k4p   Back-off restarting failed container payments-api in pod payments-api-7d9f8c6b5-x2k4p
production  4m          Warning   BackOff            pod/payments-api-7d9f8c6b5-x2k4p   Back-off restarting failed container payments-api in pod payments-api-7d9f8c6b5-x2k4p
production  2m          Warning   CrashLoopBackOff   pod/payments-api-7d9f8c6b5-x2k4p   Pod is in CrashLoopBackOff: last termination reason OOMKilled, exit code 137, restart count 6, memory limit 256Mi
""",
            encoding="utf-8",
        )

    runbook = DATA_DIR / "runbook.md"
    if not runbook.exists():
        runbook.write_text(
            """# Incident Runbook (sample)

## CrashLoopBackOff
1. Check pod events first: `kubectl describe pod <pod> -n <namespace>`
2. Read previous container logs: `kubectl logs <pod> -n <namespace> --previous`
3. Check the last termination reason and exit code before changing anything.

## OOMKilled / Exit Code 137
- Exit code 137 means the container was killed, usually by the kernel OOM killer
  when it crossed its memory limit.
- Compare memory requests/limits with actual usage and heap settings.
- For JVM services, check that -Xmx plus native memory fits inside the limit.
- Short-term fix: raise the memory limit if the node has capacity.
- Long-term fix: find the leak or oversized cache; add memory alerts at 80% of limit.

## ImagePullBackOff
- Verify image name/tag, registry credentials, and node network access.

## Pending Pod
- Check node capacity, taints/tolerations, and PVC binding.
""",
            encoding="utf-8",
        )

    logs = DATA_DIR / "pod-logs.txt"
    if not logs.exists():
        logs.write_text("\n".join(generate_log_lines(5000)) + "\n", encoding="utf-8")


class IncidentTools:
    """The agent's three tools.

    mode="v1": get_pod_logs returns the full log file, every time. This is
               the bottleneck version: one error line buried in ~5,000 lines.
    mode="v2": get_pod_logs returns error/warning lines + the last 50 lines,
               and repeat calls in the same run are served from a cache.
    """

    def __init__(self, mode: str = "v1", log_lines: int = 5000) -> None:
        if mode not in ("v1", "v2"):
            raise ValueError("mode must be 'v1' or 'v2'")
        self.mode = mode
        self.log_lines = log_lines
        self._cache: dict[str, str] = {}
        ensure_sample_data()

    def get_pod_events(self, pod: str = "payments-api") -> str:
        return (DATA_DIR / "pod-events.txt").read_text(encoding="utf-8")

    def get_pod_logs(self, pod: str = "payments-api") -> str:
        if self.mode == "v2" and pod in self._cache:
            return (
                "[cached result: pod logs already fetched in this run; "
                "returning the filtered summary from cache instead of re-reading the file]\n"
                + self._cache[pod]
            )

        if self.log_lines == 5000:
            raw = (DATA_DIR / "pod-logs.txt").read_text(encoding="utf-8")
            lines = raw.splitlines()
        else:
            lines = generate_log_lines(self.log_lines)
            raw = "\n".join(lines) + "\n"
        if self.mode == "v1":
            return raw

        interesting = [line for line in lines if ERROR_PATTERN.search(line)]
        tail_size = min(50, max(10, self.log_lines // 6))
        tail = lines[-tail_size:]
        # Keep order, drop duplicates between the two sets.
        seen: set[str] = set()
        kept: list[str] = []
        for line in interesting + tail:
            if line not in seen:
                seen.add(line)
                kept.append(line)
        result = (
            f"[filtered log view: {len(kept)} of {len(lines)} lines kept "
            f"(error/warning lines + last {tail_size} lines)]\n" + "\n".join(kept) + "\n"
        )
        self._cache[pod] = result
        return result

    def search_runbook(self, query: str = "OOMKilled") -> str:
        text = (DATA_DIR / "runbook.md").read_text(encoding="utf-8")
        sections = re.split(r"(?=^## )", text, flags=re.MULTILINE)
        query_words = [w.lower() for w in re.findall(r"[A-Za-z0-9]+", query)]
        matches = [
            section.strip()
            for section in sections
            if section.strip() and any(word in section.lower() for word in query_words)
        ]
        return "\n\n".join(matches) if matches else text
