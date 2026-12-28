import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
import server  # noqa: E402


def dom(name, devs):
    return {"name": name, "title": name, "facts": {"hostdevs": devs}, "issues": []}


class SharedPci(unittest.TestCase):
    def test_marks_both_sides_only_for_pci(self):
        a, b, c = dom("old", ["02:00.0", "02:00.1", "usb"]), dom("new", ["02:00.0", "usb"]), dom("x", ["03:00.0"])
        server.Core._shared_pci_issues([a, b, c])
        self.assertEqual([i["title"] for i in a["issues"]], ["直通设备 02:00.0 同时分配给了 new"])
        self.assertEqual([i["title"] for i in b["issues"]], ["直通设备 02:00.0 同时分配给了 old"])
        self.assertEqual(c["issues"], [])
        self.assertEqual(a["issues"][0]["level"], "info")

    def test_error_domain_without_facts(self):
        server.Core._shared_pci_issues([{"name": "broken", "error": "x"}, dom("ok", ["02:00.0"])])


class SlowDisk(unittest.TestCase):
    def disks(self, media):
        return [{"device": "cdrom", "source": "/x.iso", "media": {"kind": "机械硬盘", "models": []}},
                {"device": "disk", "target": "sda", "source": "/vol1/vm/a.qcow2", "media": media}]

    def test_qlc(self):
        i = server._slow_system_disk(self.disks({"kind": "NVMe", "models": ["INTEL SSDPEKNW512GZL"]}))
        self.assertEqual(i["id"], "slow_disk")
        self.assertIn("QLC", i["detail"])

    def test_hdd(self):
        self.assertIn("机械硬盘", server._slow_system_disk(self.disks({"kind": "机械硬盘", "models": ["ST4000"]}))["detail"])

    def test_fast_or_unknown(self):
        self.assertIsNone(server._slow_system_disk(self.disks({"kind": "NVMe", "models": ["THNSN5512GPUK"]})))
        self.assertIsNone(server._slow_system_disk(self.disks(None)))
        self.assertIsNone(server._slow_system_disk([]))


HOOK = """#!/bin/bash
TARGET_VM="demovm01"
GPU="0000:02:00.0"
AUDIO=0000:02:00.1
if [ "$1" = "$TARGET_VM" ]; then :; fi
"""


class Hook(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(server.parse_hook(HOOK), ({"demovm01"}, {"02:00.0", "02:00.1"}))

    def test_warns_other_vm_only(self):
        a, b, c = dom("x", ["02:00.0"]), dom("y", ["03:00.0"]), dom("demovm01", ["02:00.0"])
        for d, n in ((a, "demovm03"), (b, "other"), (c, "demovm01")):
            d["name"] = n
        server.hook_issues([a, b, c], HOOK)
        self.assertEqual([i["id"] for i in a["issues"]], ["hook_target"])
        self.assertEqual(b["issues"], [])
        self.assertEqual(c["issues"], [])

    def test_no_hook(self):
        d = dom("x", ["02:00.0"])
        server.hook_issues([d], "")
        self.assertEqual(d["issues"], [])


class Prune(unittest.TestCase):
    def test_keeps_first_and_newest(self):
        import tempfile
        d = tempfile.mkdtemp()
        names = ["2026121%d-0000%02d-fix.xml" % (i // 60, i % 60) for i in range(70)]
        for n in names:
            open(os.path.join(d, n), "w").close()
        open(os.path.join(d, "note.txt"), "w").close()
        dropped = server.prune_backups(d, keep=60)
        left = sorted(os.listdir(d))
        self.assertEqual(len(dropped), 9)
        self.assertIn(sorted(names)[0], left)          # the original config survives
        self.assertEqual(sorted(names)[-60:], [n for n in left if n.endswith(".xml")][1:])
        self.assertIn("note.txt", left)

    def test_small_folder_untouched(self):
        import tempfile
        d = tempfile.mkdtemp()
        for i in range(5):
            open(os.path.join(d, "%d.xml" % i), "w").close()
        self.assertEqual(server.prune_backups(d, keep=60), [])


if __name__ == "__main__":
    unittest.main()
