import unittest
from types import SimpleNamespace
from unittest.mock import patch

import overview_service


def _client(info, signal={"signal": -64}):
    def wifi(_sn):
        if isinstance(info, Exception):
            raise info
        return info
    return SimpleNamespace(get_wifi_info=wifi, get_module_signal=lambda _sn: signal,
                           get_module_list=lambda: {"data": [{"moduleSN": "M1", "softVersion": "1.10"}]})


DEV = {"moduleSN": "M1", "status": 1}
INFO = {"ssid": "Home", "ip": "192.168.1.3", "gateway": "192.168.1.1"}


class Wifi(unittest.TestCase):
    def setUp(self):
        fresh = patch.object(overview_service, "cached_foxess_read", lambda key, ttl, fetch, plant, keep=0: fetch())
        fresh.start()
        self.addCleanup(fresh.stop)

    def load(self, client, dev=DEV, stored=None):
        with patch.object(overview_service, "get_weather_cache", return_value=stored):
            return overview_service.load_wifi(SimpleNamespace(id="a", name="A"), client, dev)

    def test_name_signal_and_firmware(self):
        got = self.load(_client(INFO))
        self.assertEqual((got["name"], got["signalDbm"], got["firmware"]), ("Home", -64, "1.10"))

    def test_offline_logger_keeps_the_last_name_and_shows_no_signal(self):
        got = self.load(_client(RuntimeError("Device offline")), {"moduleSN": "M1", "status": 3}, stored=(INFO, 1))
        self.assertEqual((got["name"], got["signalDbm"]), ("Home", None))

    def test_offline_and_never_read_says_so_without_a_name(self):
        got = self.load(_client(RuntimeError("Device offline")), {"moduleSN": "M1", "status": 3})
        self.assertEqual((got["name"], got["signalDbm"]), (None, None))


if __name__ == "__main__":
    unittest.main()
