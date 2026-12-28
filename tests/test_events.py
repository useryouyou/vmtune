# -*- coding: utf-8 -*-
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
from core import virsh  # noqa: E402


class EventParse(unittest.TestCase):
    def test_started(self):
        self.assertEqual(virsh.parse_started("event 'lifecycle' for domain 'demovm01': Started Booted\n"), "demovm01")
        self.assertEqual(virsh.parse_started("event 'lifecycle' for domain 'a b': Started Restored"), "a b")

    def test_other_events(self):
        for line in ("event 'lifecycle' for domain 'x': Stopped Destroyed", "event 'lifecycle' for domain 'x': Resumed Unpaused",
                     "event loop timed out", "", None):
            self.assertIsNone(virsh.parse_started(line))
        self.assertEqual(virsh.parse_lifecycle("event 'lifecycle' for domain 'x': Stopped Shutdown"), ("x", "Stopped"))
        self.assertIsNone(virsh.parse_lifecycle("event 'lifecycle' for domain 'x': Suspended Paused"))


class Isolation(unittest.TestCase):
    def setUp(self):
        from core import host
        self.h = host
        self.online = list(range(14))

    def test_takes_only_busy_chosen_cores(self):
        self.assertEqual(self.h.isolation_plan(self.online, [0, 1, 2, 3, 4, 5], {0, 1, 2, 3, 8, 9}), [4, 5, 6, 7, 8, 9, 10, 11, 12, 13])

    def test_nothing_running_means_no_restriction(self):
        self.assertIsNone(self.h.isolation_plan(self.online, [0, 1, 2, 3, 4, 5], set()))
        self.assertIsNone(self.h.isolation_plan(self.online, [0, 1], {8, 9}))

    def test_always_leaves_host_two_cores(self):
        self.assertIsNone(self.h.isolation_plan([0, 1, 2], [0, 1], {0, 1}))
        self.assertEqual(self.h.isolation_plan([0, 1, 2, 3], [0, 1], {0, 1}), [2, 3])


class MemReclaim(unittest.TestCase):
    def _r(self, extra=""):
        import xml.etree.ElementTree as ET
        return ET.fromstring("<domain><devices><memballoon model='virtio'><stats period='5'/></memballoon>%s</devices></domain>" % extra)

    def test_sets_flags(self):
        from core import xmlhw
        r = self._r()
        xmlhw.fix_memreclaim(r)
        mb = r.find("devices/memballoon")
        self.assertEqual((mb.get("freePageReporting"), mb.get("autodeflate")), ("on", "on"))

    def test_refuses_with_passthrough(self):
        from core import xmlhw
        with self.assertRaises(ValueError):
            xmlhw.fix_memreclaim(self._r("<hostdev mode='subsystem' type='pci'/>"))


if __name__ == "__main__":
    unittest.main()
