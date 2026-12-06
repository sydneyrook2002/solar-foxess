import unittest
from datetime import datetime, timezone

import weather_client as wc


class BackoffTests(unittest.TestCase):
    def test_daily_limit_waits_until_midnight_utc(self):
        now = datetime(2026, 12, 5, 18, 30, tzinfo=timezone.utc)
        err = 'Open-Meteo HTTP 429: {"reason":"Daily API request limit exceeded. Please try again tomorrow."}'
        self.assertAlmostEqual(wc.backoff_seconds(err, now), 5.5 * 3600 + 60)

    def test_minute_or_hour_limit_keeps_short_wait(self):
        err = 'Open-Meteo HTTP 429: {"reason":"Minutely API request limit exceeded."}'
        self.assertEqual(wc.backoff_seconds(err), wc.SHORT_BACKOFF_SECONDS)

    def test_just_before_midnight_never_below_short_wait(self):
        now = datetime(2026, 12, 5, 23, 59, 50, tzinfo=timezone.utc)
        self.assertEqual(wc.backoff_seconds("429 Daily limit", now), wc.SHORT_BACKOFF_SECONDS)


if __name__ == "__main__":
    unittest.main()
