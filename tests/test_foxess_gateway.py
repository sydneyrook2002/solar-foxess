import unittest
from unittest.mock import patch

import foxess_client
import foxess_gateway as gw


class GatewayObservesEveryCall(unittest.TestCase):
    def setUp(self):
        self.events = []
        gw._listeners.clear()
        gw.add_call_listener(self.events.append)
        foxess_client.register_key_label("KEY-GATEWAY-TEST", "Pugal")

    def tearDown(self):
        gw._listeners.clear()

    def test_a_call_is_reported_with_plant_purpose_and_duration(self):
        conn = gw.foxess_for_key("KEY-GATEWAY-TEST", "https://www.foxesscloud.com")
        with patch.object(foxess_client.FoxESSClient, "list_devices", return_value={"data": []}):
            with gw.foxess_purpose("past-day"):
                out = conn.list_devices()
        self.assertEqual(out, {"data": []})
        self.assertEqual(len(self.events), 1)
        e = self.events[0]
        self.assertEqual((e["op"], e["plant"], e["purpose"], e["ok"]), ("list_devices", "Pugal", "past-day", True))
        self.assertGreaterEqual(e["ms"], 0)

    def test_a_failure_is_reported_and_raised_unchanged(self):
        conn = gw.foxess_for_key("KEY-GATEWAY-TEST", "https://www.foxesscloud.com")
        with patch.object(foxess_client.FoxESSClient, "get_access_count", side_effect=foxess_client.FoxESSError("boom")):
            with self.assertRaises(foxess_client.FoxESSError):
                conn.get_access_count()
        self.assertFalse(self.events[0]["ok"])
        self.assertIn("boom", self.events[0]["error"])

    def test_a_listener_that_raises_never_breaks_the_call(self):
        def bad(_):
            raise RuntimeError("listener bug")
        gw._listeners.insert(0, bad)
        conn = gw.foxess_for_key("KEY-GATEWAY-TEST", "https://www.foxesscloud.com")
        with patch.object(foxess_client.FoxESSClient, "get_plant_list", return_value={"data": [1]}):
            self.assertEqual(conn.get_plant_list(), {"data": [1]})
        self.assertEqual(len(self.events), 1)

    def test_recent_calls_lists_newest_first(self):
        conn = gw.foxess_for_key("KEY-GATEWAY-TEST", "https://www.foxesscloud.com")
        with patch.object(foxess_client.FoxESSClient, "list_devices", return_value={}), patch.object(foxess_client.FoxESSClient, "get_plant_list", return_value={}):
            conn.list_devices()
            conn.get_plant_list()
        self.assertEqual([c["op"] for c in gw.recent_calls(2)], ["get_plant_list", "list_devices"])

    def test_every_call_carries_the_reason_that_started_it(self):
        conn = gw.foxess_for_key("KEY-GATEWAY-TEST", "https://www.foxesscloud.com")
        with patch.object(foxess_client.FoxESSClient, "list_devices", return_value={}):
            with gw.foxess_reason("warmer"):
                conn.list_devices()
            conn.list_devices()
        self.assertEqual([e["reason"] for e in self.events], ["warmer", "unknown"])

    def test_an_offline_inverter_is_never_asked_for_live_readings(self):
        conn = gw.foxess_for_key("KEY-GATEWAY-TEST", "https://www.foxesscloud.com")
        with gw.foxess_reason("user:overview"):
            self.assertFalse(conn.allow_live("get_real_time_data", online=False))
            self.assertTrue(conn.allow_live("get_real_time_data", online=True))
        self.assertEqual(len(self.events), 1)  # only the skip is recorded; the allowed call is recorded when it is made
        e = self.events[0]
        self.assertTrue(e["skipped"])
        self.assertEqual((e["op"], e["plant"], e["reason"]), ("get_real_time_data", "Pugal", "user:overview"))
