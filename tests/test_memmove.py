# -*- coding: utf-8 -*-
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
from core import memuse, storage  # noqa: E402

CID = "a" * 64


def _w(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        fh.write(text)


class Mem(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.mkdtemp()
        p = lambda *a: os.path.join(self.t, *a)  # noqa: E731
        self.proc, self.cg, self.dk, self.run = p("proc"), p("cg"), p("docker"), p("run")
        _w(p("proc", "meminfo"), "MemTotal: 1000 kB\nMemAvailable: 100 kB\nCached: 50 kB\n"
                                 "SReclaimable: 10 kB\nSwapTotal: 1000 kB\nSwapFree: 50 kB\n")
        _w(p("proc", "10", "status"), "Name:\tqemu-system-x86\nVmRSS:\t400 kB\nVmSwap:\t20 kB\n")
        _w(p("proc", "10", "cgroup"), "0::/machine.slice/machine-qemu\n")
        _w(p("proc", "20", "status"), "Name:\tsmbd\nVmRSS:\t30 kB\nVmSwap:\t5 kB\n")
        _w(p("proc", "20", "cgroup"), "0::/system.slice/smbd.service\n")
        _w(p("proc", "21", "status"), "Name:\tsmbd\nVmRSS:\t10 kB\n")
        _w(p("proc", "21", "cgroup"), "0::/system.slice/smbd.service\n")
        _w(p("proc", "30", "status"), "Name:\tchrome\nVmRSS:\t900 kB\n")
        _w(p("proc", "30", "cgroup"), "0::/system.slice/docker-%s.scope\n" % CID)
        sc = p("cg", "system.slice", "docker-%s.scope" % CID)
        _w(os.path.join(sc, "memory.current"), str(2 * 1024 ** 3))
        _w(os.path.join(sc, "memory.swap.current"), str(900 * 1024))
        _w(os.path.join(sc, "memory.max"), "max\n")
        _w(p("docker", CID, "config.v2.json"), json.dumps({"Name": "/nas-browser"}))
        _w(p("run", "vm1.pid"), "10\n")

    def test_report(self):
        r = memuse.report([("vm1", "linuxvm", 4096)], self.proc, self.cg, self.dk, self.run)
        self.assertEqual(r["host"]["swap_used"], 950 * 1024)
        self.assertEqual(r["vms"][0]["name"], "linuxvm")
        self.assertEqual(r["vms"][0]["mem"], 400 * 1024)
        self.assertEqual(r["containers"][0]["name"], "nas-browser")
        self.assertEqual(r["containers"][0]["limit"], 0)
        # qemu and the container's process are not counted as services; smbd is grouped
        self.assertEqual([s["name"] for s in r["services"]], ["smbd"])
        self.assertEqual(r["services"][0]["count"], 2)
        self.assertTrue(any("nas-browser" in t for t in r["tips"]))
        self.assertTrue(any("没有内存上限" in t for t in r["tips"]))

    def test_missing_tree(self):
        r = memuse.report([("x", "x", 0)], self.t + "/no", self.t + "/no", self.t + "/no", self.t + "/no")
        self.assertEqual(r["vms"], [])
        self.assertEqual(r["containers"], [])


XML = """<domain type='kvm'><name>a</name><devices>
<disk type='file' device='disk'><driver name='qemu' type='qcow2' cache='none'/>
<source file='%s'/><target dev='sda' bus='scsi'/></disk>
<disk type='file' device='cdrom'><driver name='qemu' type='raw'/><source file='/vol1/iso/x.iso'/>
<target dev='sdb' bus='sata'/></disk></devices></domain>"""


class Move(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.mkdtemp()
        self.src_dir = os.path.join(self.t, "a")
        self.dst_dir = os.path.join(self.t, "b")
        os.makedirs(self.src_dir)
        os.makedirs(self.dst_dir)
        self.src = os.path.join(self.src_dir, "disk-x.qcow2")
        _w(self.src, "data")
        self.xml = XML % self.src

    def test_plan_and_rewrite(self):
        plan = storage.plan_move(self.xml, self.dst_dir, "raw")
        self.assertEqual(len(plan), 1)          # cdrom is left alone
        t, src, dst, _u = plan[0]
        self.assertEqual((t, src), ("sda", self.src))
        self.assertEqual(dst, os.path.join(self.dst_dir, "disk-x.raw"))
        out = storage.rewrite_disk_paths(self.xml, {src: dst}, "raw")
        self.assertIn(dst, out)
        self.assertIn("type=\"raw\" cache=\"none\"", out.replace("'", '"'))
        self.assertIn("x.iso", out)

    def test_already_there(self):
        with self.assertRaises(storage.StorageError):
            storage.plan_move(self.xml, self.src_dir, "qcow2")

    def test_target_exists(self):
        _w(os.path.join(self.dst_dir, "disk-x.qcow2"), "")
        with self.assertRaises(storage.StorageError):
            storage.plan_move(self.xml, self.dst_dir, "qcow2")

    def test_bad_format(self):
        with self.assertRaises(storage.StorageError):
            storage.plan_move(self.xml, self.dst_dir, "vmdk")


if __name__ == "__main__":
    unittest.main()
