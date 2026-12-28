# -*- coding: utf-8 -*-
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

from core import create, xmlopt  # noqa: E402

UUID = "11111111-2222-3333-4444-555555555555"


def ok_path(p, want_dir):
    if not p.startswith("/vol"):
        raise ValueError("bad path")
    return p


def spec(**kw):
    s = {"title": "测试机", "preset": "win11", "pool": "/vol1/vm/pool", "iso": "/vol3/1000/iso/a.iso",
         "driver_iso": "/vol3/1000/iso/virtio-win-0.1.302.iso", "bridge": "eth0-ovs"}
    s.update(kw)
    return create.validate(s, 14, {"eth0-ovs"}, ok_path)


class TestCreate(unittest.TestCase):
    def build(self, s, path="/vol1/vm/pool/%s-abcd.qcow2" % UUID, fmt="qcow2"):
        return create.build_xml(s, "abcd1234", UUID, path, fmt, ovs=True, created=1700000000)

    def test_defaults_win11(self):
        s = spec()
        self.assertEqual((s["vcpus"], s["mem_mib"], s["disk_gib"], s["firmware"], s["tpm"]), (4, 8192, 128, "uefi_secure", True))

    def test_win11_xml_shape(self):
        x = self.build(spec())
        f = xmlopt.facts(x)
        self.assertEqual(f["name"], "abcd1234")
        self.assertEqual(f["title"], "测试机")
        self.assertEqual(f["vcpus"], 4)
        self.assertIn('<osType xmlns="osType">windows</osType>', x)
        self.assertIn('<createdTime xmlns="createdTime">1700000000</createdTime>', x)
        self.assertIn("OVMF_CODE_4M.secboot.fd", x)
        self.assertIn("OVMF_VARS_4M.ms.fd", x)
        self.assertIn("/var/lib/libvirt/qemu/nvram/abcd1234_VARS.fd", x)
        self.assertIn("/var/run/vms/abcd1234.vnc.sock", x)
        self.assertIn('powerControl="yes"', x)
        self.assertIn("<tpm", x)
        self.assertIn("<hyperv", x)
        self.assertIn("org.qemu.guest_agent.0", x)
        self.assertIn('<cache mode="passthrough"', x)   # perf pack applied
        self.assertIn('iothread="1"', x)
        disks = [d for d in f["disks"] if d["device"] == "disk"]
        self.assertEqual(disks[0]["source"], "/vol1/vm/pool/%s-abcd.qcow2" % UUID)
        cds = [d for d in f["disks"] if d["device"] == "cdrom"]
        self.assertEqual(len(cds), 2)
        # metadata survives a parse/serialize round trip untouched
        self.assertIn('<customMeta xmlns="customMeta">', xmlopt.normalize(x))
        self.assertEqual(xmlopt.check(x) and [i["id"] for i in xmlopt.check(x) if i["level"] != "info"], [])

    def test_linux_bios_sata(self):
        s = spec(preset="linux", firmware="bios", disk_bus="sata", tpm=False, driver_iso="", perf=False, agent=False)
        x = self.build(s)
        self.assertNotIn("<loader", x)
        self.assertNotIn("<hyperv", x)
        self.assertNotIn("<tpm", x)
        self.assertNotIn("guest_agent", x)
        self.assertIn('offset="utc"', x)
        self.assertIn('bus="sata"', x)
        self.assertNotIn("virtio-scsi", x)
        self.assertIn('type="vga"', x)

    def test_no_network_no_iso(self):
        x = self.build(spec(bridge="", iso="", driver_iso=""))
        self.assertNotIn("<interface", x)
        self.assertNotIn('device="cdrom"', x)

    def test_existing_raw(self):
        s = spec(disk_mode="existing", disk_path="/vol3/vm/win11_sys.raw")
        x = self.build(s, path=s["disk_path"], fmt="raw")
        self.assertIn('type="raw"', x)
        self.assertIn("/vol3/vm/win11_sys.raw", x)

    def test_validation(self):
        for bad in ({"title": ""}, {"title": "a<b"}, {"preset": "dos"}, {"vcpus": 99}, {"mem_mib": 100},
                    {"firmware": "bios", "tpm": True}, {"bridge": "nope"}, {"vlan": "5000"},
                    {"pool": "/etc"}, {"iso": "/vol3/x.img"}, {"disk_mode": "existing", "disk_path": "/vol3/x.vmdk"},
                    {"disk_gib": 0}, {"nic_model": "rtl"}):
            with self.assertRaises(ValueError, msg=str(bad)):
                spec(**bad)

    def test_pci_controllers_indexed(self):
        r = xmlopt.Doc(self.build(spec())).root
        pci = [c for c in r.iter("controller") if c.get("type") == "pci"]
        self.assertTrue(all(c.get("index") for c in pci))
        self.assertEqual([c.get("model") for c in pci if c.get("index") == "0"], ["pcie-root"])

    def test_pin_exclusive(self):
        s = spec(pin_mode="exclusive", cores=[0, 1, 2, 3, 4, 5], vcpus=2)
        self.assertEqual(s["vcpus"], 6)          # exclusive: one vCPU per chosen core
        p = create.pin_profile(s, list(range(6, 14)))
        self.assertEqual(p["vcpus"], [[0], [1], [2], [3], [4], [5]])
        self.assertEqual(p["emulator"], [6, 7])
        self.assertIn('cores="6"', self.build(s))

    def test_pin_shared_and_ranges(self):
        s = spec(pin_mode="shared", cores="12-13", vcpus=3, emulator="6")
        p = create.pin_profile(s, list(range(6, 14)))
        self.assertEqual(p["vcpus"], [[12, 13]] * 3)
        self.assertEqual(p["emulator"], [6])
        s = spec(pin_mode="shared", cores=[6, 7], vcpus=2)
        self.assertEqual(create.pin_profile(s, [6, 7])["emulator"], [6, 7])   # no free E-core left
        self.assertIsNone(create.pin_profile(spec(), [6]))
        for bad in ({"pin_mode": "x"}, {"pin_mode": "shared", "cores": []}, {"pin_mode": "shared", "cores": [14]},
                    {"pin_mode": "shared", "cores": "3-1"}, {"pin_mode": "shared", "cores": [1], "emulator": "a"}):
            with self.assertRaises(ValueError, msg=str(bad)):
                spec(**bad)

    def test_vlan_on_nic(self):
        x = self.build(spec(vlan="20"))
        self.assertIn('<tag id="20"', x)


if __name__ == "__main__":
    unittest.main()
