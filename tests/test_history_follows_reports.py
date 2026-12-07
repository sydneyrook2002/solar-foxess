import unittest
from unittest.mock import patch

import history_service

SERIES = {"generationPower": {"data": [{"time": "2026-12-07 11:22:08 IST+0530", "value": 2.7}]}}


def overview(last):
    return {"accounts": [{"devices": [{"deviceSN": "SN1", "lastUpdateTime": last}]}]}


class HistoryFollowsReports(unittest.TestCase):
    def behind(self, last):
        with patch.object(history_service, "peek_cached", return_value=overview(last)):
            return history_service.behind_last_report(SERIES, "SN1")

    def test_a_newer_report_makes_the_copy_old(self):
        self.assertTrue(self.behind("2026-12-07 11:27:13 IST+0530"))

    def test_the_same_report_keeps_the_copy(self):
        self.assertFalse(self.behind("2026-12-07 11:22:08 IST+0530"))

    def test_no_report_known_keeps_the_copy(self):
        self.assertFalse(self.behind(None))
