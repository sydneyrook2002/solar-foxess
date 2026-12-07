"""Every request to FoxESS is counted once, with why, and a person only sees the counts for their own plants."""

import unittest
from pathlib import Path
from unittest.mock import patch

import foxess_client
import foxess_gateway
import usage


class CallCounting(unittest.TestCase):
    def test_a_call_that_sends_two_requests_counts_two(self):
        class TwoRequests:
            def __init__(self, **kw): pass
            def get_history_data(self):
                foxess_client._record_call("/op/v0/device/history/query", "k")
                foxess_client._record_call("/op/v0/device/history/query", "k")

        with patch.object(foxess_gateway, "FoxESSClient", TwoRequests):
            foxess_gateway.foxess_for_key("k", "https://x.test", "Counting").get_history_data()
        foxess_client.drain_pending_calls()
        self.assertEqual(foxess_gateway.recent_calls(1)[0]["requests"], 2)

    def test_only_the_gateway_talks_to_foxess(self):
        root = Path(__file__).resolve().parent.parent
        direct = [p.name for p in [*root.glob("*.py"), *root.glob("routes/*.py")] if "FoxESSClient(" in p.read_text(encoding="utf-8")]
        self.assertEqual(sorted(direct), ["foxess_gateway.py", "main.py"])  # main.py is a command-line tool, not the server

    def test_other_peoples_plants_are_left_out(self):
        calls = [{"plant": "Mine", "at": 1}, {"plant": "Theirs", "at": 2}]
        with patch.object(usage, "recent_calls", return_value=calls):
            self.assertEqual(usage.latest_calls({"Mine"}, 10), [calls[0]])


if __name__ == "__main__":
    unittest.main()
