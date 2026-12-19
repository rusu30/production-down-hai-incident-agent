import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from agent import estimate_tokens, run_mock
from tools import IncidentTools
from tracing import Tracer


class TestTools(unittest.TestCase):
    def test_v1_returns_full_log(self):
        tools = IncidentTools(mode="v1")
        logs = tools.get_pod_logs()
        self.assertGreaterEqual(len(logs.splitlines()), 5000)
        self.assertIn("OOMKilled", logs)

    def test_v2_filters_and_keeps_error(self):
        tools = IncidentTools(mode="v2")
        logs = tools.get_pod_logs()
        self.assertLess(len(logs.splitlines()), 100)
        self.assertIn("OOMKilled", logs)
        self.assertIn("exit code 137", logs)

    def test_v2_second_call_uses_cache(self):
        tools = IncidentTools(mode="v2")
        tools.get_pod_logs()
        second = tools.get_pod_logs()
        self.assertIn("cached result", second)

    def test_events_show_crashloop(self):
        tools = IncidentTools(mode="v2")
        self.assertIn("CrashLoopBackOff", tools.get_pod_events())

    def test_runbook_search(self):
        tools = IncidentTools(mode="v2")
        self.assertIn("137", tools.search_runbook("OOMKilled"))


class TestAgent(unittest.TestCase):
    def test_v2_uses_far_fewer_tokens_than_v1(self):
        tracer = Tracer()
        v1 = run_mock("v1", tracer)
        v2 = run_mock("v2", tracer)
        self.assertLess(v2.total_tokens, v1.total_tokens // 5)
        self.assertIn("OOMKilled", v1.diagnosis)
        self.assertIn("OOMKilled", v2.diagnosis)
        self.assertEqual(len(v1.tool_calls), 4)
        self.assertEqual(len(v2.tool_calls), 4)

    def test_estimate_tokens(self):
        self.assertEqual(estimate_tokens(""), 0)
        self.assertEqual(estimate_tokens("abcd"), 1)
        self.assertGreater(estimate_tokens("x" * 4000), 900)


if __name__ == "__main__":
    unittest.main()
