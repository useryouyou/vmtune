# -*- coding: utf-8 -*-
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
from core import monitor  # noqa: E402


class Hist(unittest.TestCase):
    def test_roll(self):
        r = monitor.roll_minute([{"t": 125, "cpu": 10, "rd": 100, "rss_mib": 5},
                                 {"t": 130, "cpu": 30, "rd": 300, "rss_mib": 7}])
        self.assertEqual(r["t"], 120)
        self.assertEqual(r["cpu"], 20)
        self.assertEqual(r["cpu_max"], 30)
        self.assertEqual(r["rd"], 200)
        self.assertEqual(r["rss_mib"], 7)
        self.assertIsNone(monitor.roll_minute([]))

    def test_bucket_and_persist(self):
        path = os.path.join(tempfile.mkdtemp(), "h.json")
        m = monitor.Monitor(hist_path=path)
        base = (int(time.time()) // 60 - 3) * 60
        m._bucket_add("u", {"t": base, "cpu": 50}, base)
        m._bucket_add("u", {"t": base + 5, "cpu": 70}, base + 5)
        m._bucket_add("u", {"t": base + 61, "cpu": 0}, base + 61)   # closes the first minute
        self.assertEqual(len(m.hist["u"]), 1)
        self.assertEqual(m.hist["u"][0]["cpu_max"], 70)
        m._save()
        m2 = monitor.Monitor(hist_path=path)
        self.assertEqual(m2.history("u")["series"][0]["cpu"], 60)

    def test_old_points_dropped_on_load(self):
        path = os.path.join(tempfile.mkdtemp(), "h.json")
        with open(path, "w") as fh:
            fh.write('{"u":[{"t":1,"cpu":5}]}')
        self.assertEqual(monitor.Monitor(hist_path=path).history("u")["series"], [])


if __name__ == "__main__":
    unittest.main()
