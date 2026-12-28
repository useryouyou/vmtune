# -*- coding: utf-8 -*-
import os
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "app"))

from core import schedule, wsproxy, xmlhw, xmlopt  # noqa: E402

WIN = open(os.path.join(HERE, "win11.xml"), encoding="utf-8").read()
HER = open(os.path.join(HERE, "linuxvm.xml"), encoding="utf-8").read()
HER_KVM = xmlopt.apply(HER, "kvm")


def F(x):
    return xmlopt.facts(x)["hw"]


class HwTests(unittest.TestCase):
    def test_agent_channel_added_once(self):
        self.assertFalse(F(WIN)["agent_channel"])
        self.assertIn("agent", [i["id"] for i in xmlopt.check(WIN)])
        x = xmlopt.apply(WIN, "agent")
        self.assertTrue(F(x)["agent_channel"])
        self.assertEqual(xmlopt.apply(x, "agent").count(xmlhw.AGENT_NAME), 1)
        self.assertNotIn("agent", [i["id"] for i in xmlopt.check(x)])

    def test_perf_pack_windows(self):
        x = xmlopt.apply(WIN, "perf")
        f = F(x)
        self.assertTrue(f["cache_passthrough"])
        self.assertTrue(f["invtsc"])
        self.assertEqual(f["migratable"], "off")
        self.assertTrue(f["ioapic_kvm"])
        self.assertEqual(f["timers"]["hpet"]["present"], "no")
        self.assertIn("hypervclock", f["timers"])
        self.assertEqual(f["nics"][0]["queues"], "8")  # 10 vCPUs -> capped at 8
        self.assertIn('socket="/var/run/vms/demovm01.vnc.sock"', x)  # fnOS bits survive
        self.assertIn('<osType xmlns="osType">windows</osType>', x)
        self.assertEqual(xmlopt.apply(x, "perf"), xmlopt.normalize(x))  # idempotent

    def test_perf_pack_linux_needs_host_passthrough(self):
        with self.assertRaises(ValueError):
            xmlopt.apply(HER, "perf")
        f = F(xmlopt.apply(HER_KVM, "perf"))
        self.assertIn("kvmclock", f["timers"])
        self.assertNotIn("hypervclock", f["timers"])

    MSI = {"sys_vendor": "Micro-Star International Co., Ltd.", "product_name": "MS-7E42", "product_version": "2.0",
           "board_vendor": "Micro-Star International Co., Ltd.", "board_name": "B860M GAMING PLUS WIFI (MS-7E42)",
           "board_version": "2.0", "bios_vendor": "American Megatrends International, LLC.", "bios_version": "2.A10",
           "bios_date": "11/28/2024", "chassis_vendor": "Default string"}

    def setUp(self):
        self._dmi = xmlhw.host_dmi
        xmlhw.host_dmi = lambda: dict(self.MSI)

    def tearDown(self):
        xmlhw.host_dmi = self._dmi

    def test_realism_and_undo(self):
        x = xmlopt.apply(WIN, "realism", {"hide_kvm": True})
        f = F(x)
        self.assertEqual(f["smbios"], "sysinfo")
        self.assertEqual(f["sysinfo"]["system.product"], "MS-7E42")
        self.assertEqual(f["sysinfo"]["bios.date"], "11/28/2024")
        self.assertNotIn("chassis.manufacturer", f["sysinfo"])  # "Default string" skipped
        self.assertEqual(len(f["sysinfo"]["system.serial"]), 15)
        self.assertTrue(f["disk_ssd"])
        self.assertTrue(f["kvm_hidden"])
        self.assertTrue(f["vendor_id"])
        self.assertTrue(all(len(s) == 14 for s in f["disk_serials"].values()))
        self.assertIn('socket="/var/run/vms/demovm01.vnc.sock"', x)
        u = F(xmlopt.apply(x, "unrealism"))
        self.assertEqual(u["smbios"], "")
        self.assertEqual(u["sysinfo"], {})
        self.assertFalse(u["disk_ssd"])
        self.assertFalse(u["kvm_hidden"])
        self.assertFalse(u["vendor_id"])

    def test_realism_no_dmi_falls_back_to_host_mode(self):
        xmlhw.host_dmi = lambda: {}
        self.assertEqual(F(xmlopt.apply(WIN, "realism"))["smbios"], "host")

    def test_realism_custom_full(self):
        p = {"smbios": "custom", "sys_vendor": "Dell Inc.", "product": "OptiPlex 7010", "bios_vendor": "Dell Inc.",
             "bios_version": "1.2.3", "bios_date": "03/15/2024", "disk_vendor": "Samsung", "disk_product": "SSD 990 PRO",
             "mac_vendor": "intel", "hide_hypervisor": True, "no_balloon": True}
        x = xmlopt.apply(WIN, "realism", p)
        f = F(x)
        self.assertEqual(f["sysinfo"]["system.manufacturer"], "Dell Inc.")
        self.assertEqual(f["sysinfo"]["bios.version"], "1.2.3")
        self.assertNotEqual(f["sysinfo"]["system.serial"], F(xmlopt.apply(WIN, "realism", p))["sysinfo"]["system.serial"])
        self.assertEqual(f["disk_model"], "Samsung SSD 990 PRO")
        self.assertEqual(f["mac_vendor"], "intel")
        self.assertTrue(all(n["mac"].startswith("a0:36:9f") for n in f["nics"]))
        self.assertTrue(f["hypervisor_hidden"])
        self.assertEqual(f["balloon"], "none")
        self.assertEqual(x.count("<sysinfo"), 1)
        x2 = xmlopt.apply(x, "realism", p)  # re-apply: still one sysinfo, one vendor per disk
        self.assertEqual(x2.count("<sysinfo"), 1)
        self.assertEqual(x2.count("<vendor>Samsung</vendor>"), x.count("<vendor>Samsung</vendor>"))
        u = F(xmlopt.apply(x, "unrealism"))
        self.assertFalse(u["hypervisor_hidden"])
        self.assertEqual(u["balloon"], "virtio")
        self.assertEqual(u["disk_model"], "")
        self.assertEqual(u["mac_vendor"], "intel")  # MAC kept on undo

    def test_realism_rejects_bad_input(self):
        for bad in ({"smbios": "custom", "sys_vendor": "A", "product": "B", "bios_date": "2024-01-01"},
                    {"smbios": "custom", "sys_vendor": "", "product": "B"},
                    {"smbios": "custom", "sys_vendor": "中文", "product": "B"},
                    {"disk_vendor": "TOOLONGVENDOR"}, {"mac_vendor": "qemu"}, {"smbios": "weird"}):
            with self.assertRaises(ValueError):
                xmlopt.apply(WIN, "realism", bad)

    def test_realism_keeps_existing_serial(self):
        x = WIN.replace("<target dev='sdc' bus='scsi'/>", "<target dev='sdc' bus='scsi'/><serial>KEEPME</serial>", 1)
        self.assertEqual(F(xmlopt.apply(x, "realism"))["disk_serials"]["sdc"], "KEEPME")

    def test_nic_add_vlan_remove(self):
        x = xmlopt.apply(WIN, "nic_add", {"bridge": "eth0-ovs", "vlan": "20"})
        nics = F(x)["nics"]
        self.assertEqual(len(nics), 2)
        self.assertEqual(nics[1]["vlan"], "20")
        self.assertTrue(nics[1]["ovs"])
        mac = nics[1]["mac"]
        x2 = xmlopt.apply(x, "nic_vlan", {"mac": mac, "vlan": ""})
        self.assertEqual(F(x2)["nics"][1]["vlan"], "")
        x3 = xmlopt.apply(x2, "nic_remove", {"mac": mac})
        self.assertEqual(len(F(x3)["nics"]), 1)
        with self.assertRaises(ValueError):
            xmlopt.apply(WIN, "nic_add", {"bridge": "bad name;rm"})
        with self.assertRaises(ValueError):
            xmlopt.apply(WIN, "nic_add", {"bridge": "br0", "vlan": "5000"})

    def test_pci_add_remove(self):
        self.assertEqual(F(WIN)["pci"], ["0000:02:00.0", "0000:02:00.1"])
        x = xmlopt.apply(WIN, "pci_add", {"addr": "0000:05:00.0"})
        self.assertIn("0000:05:00.0", F(x)["pci"])
        self.assertEqual(xmlopt.apply(x, "pci_add", {"addr": "0000:05:00.0"}).count("bus=\"0x05\""), 1)
        y = xmlopt.apply(x, "pci_remove", {"addr": "0000:02:00.1"})
        self.assertEqual(F(y)["pci"], ["0000:02:00.0", "0000:05:00.0"])
        with self.assertRaises(ValueError):
            xmlopt.apply(WIN, "pci_add", {"addr": "02:00.0; reboot"})

    def test_disk_target_and_element(self):
        d = xmlopt.Doc(WIN)
        bus = xmlhw.disk_bus_for(d.root)
        self.assertEqual(bus, "scsi")
        tgt = xmlhw.disk_target_free(d.root, bus)
        used = [x["target"] for x in xmlopt.facts(WIN)["disks"]]
        self.assertNotIn(tgt, used)
        self.assertTrue(tgt.startswith("sd"))

    def test_memory(self):
        x = xmlopt.apply(WIN, "memory", 8192)
        self.assertEqual(xmlopt.facts(x)["memory_mib"], 8192)
        with self.assertRaises(ValueError):
            xmlopt.apply(WIN, "memory", 10)

    def test_clone_rewrite(self):
        d = xmlopt.Doc(WIN)
        src = xmlopt.facts(WIN)["disks"]
        disk = next(x["source"] for x in src if x["device"] == "disk")
        xmlhw.clone_rewrite(d.root, "abcd1234", "11111111-2222-3333-4444-555555555555", "win11 克隆",
                            {disk: "/vol1/vm/pool/new.qcow2"}, "/var/lib/libvirt/qemu/nvram/abcd1234_VARS.fd")
        x = d.tostring()
        f = xmlopt.facts(x)
        self.assertEqual(f["name"], "abcd1234")
        self.assertEqual(f["uuid"], "11111111-2222-3333-4444-555555555555")
        self.assertEqual(f["title"], "win11 克隆")
        self.assertEqual(f["hostdevs"], [])
        self.assertIn("/vol1/vm/pool/new.qcow2", x)
        self.assertIn("abcd1234.vnc.sock", x)
        self.assertIn("abcd1234_VARS.fd", x)
        self.assertNotIn("52:54:00:00:00:01", x)

    def test_check_has_new_issue_ids(self):
        ids = [i["id"] for i in xmlopt.check(WIN)]
        self.assertIn("agent", ids)
        self.assertIn("perf", ids)


class ScheduleTests(unittest.TestCase):
    U = "aaaaaaaa-1111-4111-8111-aaaaaaaaaaaa"

    def test_validate_and_due(self):
        t = schedule.validate({"uuid": self.U, "action": "snapshot", "time": "03:30", "days": [0, 6, 6],
                               "params": {"keep": 99}})
        self.assertEqual(t["days"], [0, 6])
        self.assertEqual(t["params"]["keep"], 50)
        now = time.strptime("2026-12-14 03:30", "%Y-%m-%d %H:%M")  # a Monday
        self.assertTrue(schedule.due(t, now))
        t["last"] = "2026-12-14 03:30"
        self.assertFalse(schedule.due(t, now))
        for bad in ({"time": "25:00"}, {"days": []}, {"action": "rm"}):
            with self.assertRaises(ValueError):
                schedule.validate(dict({"uuid": self.U, "action": "start", "time": "01:00", "days": [1]}, **bad))
        with self.assertRaises(ValueError):
            schedule.validate({"uuid": self.U, "action": "export", "time": "01:00", "days": [1]})


class WsTests(unittest.TestCase):
    def test_accept_key_rfc_example(self):
        self.assertEqual(wsproxy.accept_key("dGhlIHNhbXBsZSBub25jZQ=="), "s3pPLMBiTxaQ9kYGzzhZRbK+xOo=")

    def test_frame_roundtrip_masked(self):
        payload = bytes(range(200))
        mask = b"\x01\x02\x03\x04"
        masked = bytes(c ^ mask[i % 4] for i, c in enumerate(payload))
        raw = bytes([0x82, 0x80 | 126]) + (200).to_bytes(2, "big") + mask + masked
        r = wsproxy.FrameReader()
        self.assertEqual(r.feed(raw[:5]), [])
        self.assertEqual(r.feed(raw[5:]), [(2, payload)])

    def test_socket_path_guard(self):
        with self.assertRaises(ValueError):
            wsproxy.check_socket("/etc/passwd")
        with self.assertRaises(ValueError):
            wsproxy.check_socket("/var/run/vms/../../etc/x.vnc.sock")


if __name__ == "__main__":
    unittest.main()
