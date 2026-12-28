# -*- coding: utf-8 -*-
"""Run: python3 -m unittest discover -s tests  (from the project root)"""

import os
import sys
import unittest
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "app"))

from core import cpuset, pinning, xmlopt  # noqa: E402

WIN = open(os.path.join(HERE, "win11.xml"), encoding="utf-8").read()
LINUX = open(os.path.join(HERE, "linuxvm.xml"), encoding="utf-8").read()


class CpusetTest(unittest.TestCase):
    def test_roundtrip(self):
        self.assertEqual(cpuset.parse("0-5,8,10-11"), [0, 1, 2, 3, 4, 5, 8, 10, 11])
        self.assertEqual(cpuset.fmt([0, 1, 2, 5, 6, 9]), "0-2,5-6,9")
        self.assertEqual(cpuset.fmt([]), "")
        with self.assertRaises(ValueError):
            cpuset.parse("5-2")


class FactsTest(unittest.TestCase):
    def test_win(self):
        f = xmlopt.facts(WIN)
        self.assertEqual(f["title"], "win11")
        self.assertEqual(f["os_type"], "windows")
        self.assertEqual(f["vcpus"], 10)
        self.assertEqual(f["memory_mib"], 12288)
        self.assertTrue(f["has_gpu"])
        self.assertIn("02:00.0", f["hostdevs"])
        self.assertTrue(f["lsi_unused"])
        self.assertEqual(f["firmware"], "UEFI")

    def test_linux(self):
        f = xmlopt.facts(LINUX)
        self.assertEqual(f["domain_type"], "qemu")
        self.assertEqual(f["os_type"], "linux")
        self.assertFalse(f["has_gpu"])


class CheckTest(unittest.TestCase):
    def ids(self, xml):
        return {i["id"] for i in xmlopt.check(xml)}

    def test_win_issues(self):
        ids = self.ids(WIN)
        self.assertIn("hyperv", ids)
        self.assertIn("lsi", ids)
        self.assertIn("cdrom", ids)
        self.assertIn("iothread", ids)
        self.assertIn("disk:sdc", ids)
        self.assertNotIn("tcg", ids)

    def test_linux_tcg(self):
        issues = xmlopt.check(LINUX)
        tcg = [i for i in issues if i["id"] == "tcg"]
        self.assertEqual(len(tcg), 1)
        self.assertEqual(tcg[0]["level"], "bad")
        self.assertNotIn("hyperv", {i["id"] for i in issues})


class ApplyTest(unittest.TestCase):
    def test_metadata_preserved_verbatim(self):
        out = xmlopt.apply(WIN, "hyperv")
        self.assertIn('<customMeta xmlns="customMeta">', out)
        self.assertIn('<osType xmlns="osType">windows</osType>', out)
        self.assertNotIn("ns0:", out)
        self.assertIn("中文名", out)  # non-ASCII ISO path survives

    def test_kvm(self):
        out = xmlopt.apply(LINUX, "kvm")
        r = ET.fromstring(xmlopt._META_RE.sub("<metadata/>", out))
        self.assertEqual(r.get("type"), "kvm")
        cpu = r.find("cpu")
        self.assertEqual(cpu.get("mode"), "host-passthrough")
        self.assertIsNone(cpu.find("model"))
        self.assertEqual(cpu.find("topology").get("cores"), "3")
        self.assertNotIn("tcg", {i["id"] for i in xmlopt.check(out)})

    def test_hyperv_complete_and_ordered(self):
        out = xmlopt.apply(WIN, "hyperv")
        r = ET.fromstring(xmlopt._META_RE.sub("<metadata/>", out))
        tags = [c.tag for c in r.find("features/hyperv")]
        for t in xmlopt.HYPERV_WANT:
            self.assertIn(t, tags)
        self.assertEqual(tags, [t for t in xmlopt.HYPERV_ORDER if t in tags])
        self.assertEqual(r.find("features/hyperv/spinlocks").get("retries"), "8191")
        self.assertNotIn("hyperv", {i["id"] for i in xmlopt.check(out)})

    def test_disk(self):
        out = xmlopt.apply(WIN, "disk")
        r = ET.fromstring(xmlopt._META_RE.sub("<metadata/>", out))
        for disk in r.findall("devices/disk"):
            drv = disk.find("driver")
            if disk.get("device") == "disk":
                self.assertEqual((drv.get("cache"), drv.get("io"), drv.get("discard")),
                                 ("none", "native", "unmap"))
            else:
                self.assertIsNone(drv.get("cache"))

    def test_iothread(self):
        out = xmlopt.apply(WIN, "iothread")
        r = ET.fromstring(xmlopt._META_RE.sub("<metadata/>", out))
        self.assertEqual(r.findtext("iothreads"), "1")
        kids = [c.tag for c in r]
        self.assertEqual(kids.index("iothreads"), kids.index("vcpu") + 1)
        ctl = [c for c in r.findall("devices/controller") if c.get("model") == "virtio-scsi"][0]
        self.assertEqual(ctl.find("driver").get("iothread"), "1")

    def test_drop_lsi(self):
        out = xmlopt.apply(WIN, "drop_lsi")
        self.assertNotIn("lsilogic", out)
        self.assertIn("virtio-scsi", out)

    def test_lsi_kept_when_used(self):
        xml = WIN.replace("<address type='drive' controller='0' bus='0' target='0' unit='2'/>",
                          "<address type='drive' controller='1' bus='0' target='0' unit='2'/>")
        self.assertFalse(xmlopt.facts(xml)["lsi_unused"])

    def test_vcpus(self):
        out = xmlopt.apply(WIN, "vcpus", 6)
        f = xmlopt.facts(out)
        self.assertEqual(f["vcpus"], 6)
        r = ET.fromstring(xmlopt._META_RE.sub("<metadata/>", out))
        self.assertEqual(r.find("cpu/topology").get("cores"), "6")
        self.assertEqual(r.find("devices/interface/driver").get("queues"), "6")

    def test_normalize_makes_minimal_diff(self):
        import difflib
        old = xmlopt.normalize(WIN)
        new = xmlopt.apply(WIN, "drop_lsi")
        changed = [l for l in difflib.unified_diff(old.split("\n"), new.split("\n"), lineterm="", n=0)
                   if l[:1] in "+-" and not l.startswith(("+++", "---"))]
        self.assertTrue(changed)
        self.assertTrue(all("lsilogic" in l or "address" in l or "</controller>" in l for l in changed), changed)

    def test_firmware_efi_attribute(self):
        xml = LINUX.replace("<os>", "<os firmware='efi'>")
        self.assertEqual(xmlopt.facts(xml)["firmware"], "UEFI")
        self.assertEqual(xmlopt.facts(LINUX)["firmware"], "BIOS")

    def test_schema_view_strips_fnos_extension_only(self):
        xml = WIN.replace("<graphics type='vnc' socket='/var/run/vms/demovm01.vnc.sock'/>",
                          "<graphics type='vnc' socket='/var/run/vms/demovm01.vnc.sock' powerControl='yes'/>")
        self.assertIn("powerControl", xml)
        view = xmlopt.schema_view(xml)
        self.assertNotIn("powerControl", view)
        self.assertIn('socket="/var/run/vms/demovm01.vnc.sock"', view)
        self.assertIn("powerControl", xmlopt.apply(xml, "hyperv"))  # the real XML keeps it

    def test_unknown_action(self):
        with self.assertRaises(ValueError):
            xmlopt.apply(WIN, "rm -rf")


TOPO = {"hybrid": True, "p": [0, 1, 2, 3, 4, 5], "e": list(range(6, 14))}


class PinningTest(unittest.TestCase):
    def doms(self):
        return [
            {"uuid": "w", "title": "win11", "vcpus": 10, "has_gpu": True, "running": True},
            {"uuid": "h", "title": "linuxvm", "vcpus": 3, "has_gpu": False, "running": True},
            {"uuid": "o", "title": "openclaw", "vcpus": 4, "has_gpu": False, "running": False},
        ]

    def test_recommend(self):
        prof, notes = pinning.recommend(TOPO, self.doms())
        w = prof["w"]
        self.assertEqual(w["vcpus"][:6], [[0], [1], [2], [3], [4], [5]])
        self.assertEqual(w["vcpus"][6:], [[8], [9], [10], [11]])
        self.assertEqual(w["emulator"], [6, 7])
        self.assertEqual(prof["h"]["vcpus"][0], [12, 13])
        self.assertNotIn("o", prof)
        self.assertTrue(any("性能核" in n for n in notes))

    def test_recommend_six(self):
        d = self.doms()
        d[0]["vcpus"] = 6
        prof, notes = pinning.recommend(TOPO, d)
        self.assertEqual(prof["w"]["vcpus"], [[0], [1], [2], [3], [4], [5]])
        self.assertEqual(prof["h"]["vcpus"][0], list(range(8, 14)))
        self.assertFalse(notes)

    def test_validate(self):
        with self.assertRaises(ValueError):
            pinning.validate({"vcpus": [[0], [99]]}, range(14))
        with self.assertRaises(ValueError):
            pinning.validate({"vcpus": []}, range(14))
        ok = pinning.validate({"vcpus": [[1, 0]], "emulator": [7, 6]}, range(14))
        self.assertEqual(ok, {"vcpus": [[0, 1]], "emulator": [6, 7], "iothread": []})

    def test_plan(self):
        prof = {"vcpus": [[0], [1]], "emulator": [6, 7], "iothread": [6, 7]}
        live = {0: [0], 1: list(range(14)), 2: list(range(14))}
        ch = pinning.plan(prof, live, list(range(14)), {1: list(range(14))})
        self.assertIn(("vcpu", 1, [1]), ch)
        self.assertIn(("vcpu", 2, [0, 1]), ch)
        self.assertIn(("emulator", 0, [6, 7]), ch)
        self.assertIn(("iothread", 1, [6, 7]), ch)
        self.assertNotIn(("vcpu", 0, [0]), ch)
        self.assertEqual(pinning.plan(prof, {0: [0], 1: [1]}, [6, 7], {}), [])


if __name__ == "__main__":
    unittest.main()
