"""A spent daily allowance must stop further requests for that key and say so plainly."""

import unittest
from unittest.mock import MagicMock

import foxess_client as fc


def _client(payload):
    c = fc.FoxESSClient(api_key="key-for-quota-test-1", base_url="https://www.foxesscloud.com")
    resp = MagicMock(status_code=200)
    resp.json.return_value = payload
    c._session = MagicMock()
    c._session.request.return_value = resp
    return c


class QuotaTest(unittest.TestCase):
    def setUp(self):
        fc._RATE_LIMITS.clear()

    def test_spent_allowance_pauses_the_key(self):
        c = _client({"errno": 40402, "msg": "The daily API call limit has been exceeded"})
        with self.assertRaises(fc.FoxESSError) as e:
            c.list_devices()
        self.assertIn("daily allowance", str(e.exception))
        calls = c._session.request.call_count
        with self.assertRaises(fc.FoxESSError):
            c.list_devices()
        self.assertEqual(c._session.request.call_count, calls)  # no request was spent while paused

    def test_too_frequent_is_a_short_pause(self):
        c = _client({"errno": 40400, "msg": "Visit too frequently"})
        with self.assertRaises(fc.FoxESSError):
            c.list_devices()
        pause = fc._RATE_LIMITS[c._rate_limit_key]
        import time
        self.assertLess(pause - time.time(), 120)

    def test_unrelated_error_does_not_pause(self):
        c = _client({"errno": 40257, "msg": "invalid parameter: limit"})
        with self.assertRaises(fc.FoxESSError):
            c.list_devices()
        self.assertNotIn(c._rate_limit_key, fc._RATE_LIMITS)


if __name__ == "__main__":
    unittest.main()
