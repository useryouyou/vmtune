import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
from core import host  # noqa: E402


def mk(root, rel, text=None):
    p = os.path.join(root, rel)
    if text is None:
        os.makedirs(p, exist_ok=True)
    else:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f:
            f.write(text)
    return p


class Media(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        r = self.d
        # dm-6 -> md0 -> sda1, sdb1 (partitions of rotational disks)
        for disk in ("sda", "sdb"):
            mk(r, "devices/%s/queue/rotational" % disk, "1\n")
            mk(r, "devices/%s/device/model" % disk, "ST4000VN006\n")
            mk(r, "devices/%s/%s1/partition" % (disk, disk), "1\n")
            os.symlink(os.path.join(r, "devices", disk), os.path.join(mk(r, "blk"), disk))
            os.symlink(os.path.join(r, "devices", disk, disk + "1"), os.path.join(r, "blk", disk + "1"))
        mk(r, "blk/md0/slaves/sda1")
        mk(r, "blk/md0/slaves/sdb1")
        mk(r, "blk/dm-6/slaves/md0")
        mk(r, "blk/nvme0n1/device/model", "THNSN5512GPUK\n")
        mk(r, "blk/dm-1/slaves/nvme0n1")
        self.sys = os.path.join(r, "blk")

    def test_raid_of_hdd_partitions(self):
        self.assertEqual(host.leaf_disks("dm-6", self.sys), ["sda", "sdb"])
        self.assertEqual(host.disk_kind("sda", self.sys), "机械硬盘")

    def test_nvme(self):
        self.assertEqual(host.leaf_disks("dm-1", self.sys), ["nvme0n1"])
        self.assertEqual(host.disk_kind("nvme0n1", self.sys), "NVMe")

    def test_missing(self):
        self.assertEqual(host.leaf_disks("", self.sys), [])


if __name__ == "__main__":
    unittest.main()
