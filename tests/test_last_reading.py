import unittest

from overview_service import keep_last_readings


def plant(error=None, today=4.5, **extra):
    return {"id": "a", "name": "New name", "status": "ok", "error": None, "plant": None, "modules": [],
            "devices": [{"realTimeError": error}], "totals": {"todayGeneration": None if error else today}, **extra}


class KeepLastReadingTests(unittest.TestCase):
    def previous(self, at="2026-12-07T10:00:00+05:30", **extra):
        return {"fetchedAt": at, "accounts": [{**plant(), "name": "Old name", **extra}]}

    def test_unanswered_plant_keeps_the_last_reading_with_its_time(self):
        [out] = keep_last_readings([plant("no network")], self.previous(), "2026-12-07")
        self.assertEqual(out["totals"]["todayGeneration"], 4.5)
        self.assertEqual(out["name"], "New name")
        self.assertEqual(out["staleReading"], {"readAt": "2026-12-07T10:00:00+05:30", "reason": "no network"})

    def test_a_long_outage_keeps_the_original_reading_time(self):
        old = self.previous("2026-12-07T10:30:00+05:30", staleReading={"readAt": "2026-12-07T10:00:00+05:30", "reason": "x"})
        [out] = keep_last_readings([plant("no network")], old, "2026-12-07")
        self.assertEqual(out["staleReading"]["readAt"], "2026-12-07T10:00:00+05:30")

    def test_yesterdays_reading_is_never_carried(self):
        [out] = keep_last_readings([plant("no network")], self.previous("2026-12-06T17:00:00+05:30"), "2026-12-07")
        self.assertNotIn("staleReading", out)
        self.assertIsNone(out["totals"]["todayGeneration"])

    def test_a_fresh_reading_replaces_the_carried_one(self):
        [out] = keep_last_readings([plant(today=6.0)], self.previous(), "2026-12-07")
        self.assertEqual(out["totals"]["todayGeneration"], 6.0)
        self.assertNotIn("staleReading", out)


if __name__ == "__main__":
    unittest.main()
