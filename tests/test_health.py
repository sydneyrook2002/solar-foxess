import threading
import time
import unittest
from unittest import mock

from routes import system


class HealthTests(unittest.TestCase):
    def test_says_starting_instead_of_hanging_while_the_database_copy_loads(self):
        release = threading.Event()
        with mock.patch.object(system, "check_storage", side_effect=lambda: release.wait(10)), \
                mock.patch.object(system, "RUNNING_ON_RENDER", False):
            started = time.time()
            self.assertEqual(system.health()["status"], "starting")
            self.assertLess(time.time() - started, 4)
        release.set()

    def test_ok_once_the_database_answers(self):
        with mock.patch.object(system, "check_storage", return_value=None):
            self.assertTrue(system._storage_answers())

    def test_a_real_storage_error_is_still_raised(self):
        with mock.patch.object(system, "check_storage", side_effect=RuntimeError("down")):
            with self.assertRaises(RuntimeError):
                system._storage_answers()


if __name__ == "__main__":
    unittest.main()
