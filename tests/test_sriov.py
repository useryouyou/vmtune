import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
import server  # noqa: E402
from core import sriov  # noqa: E402

PF = "0000:00:02.0"


class FakeNas(object):
    """A small sysfs tree whose sriov_numvfs behaves like the kernel's."""

    def __init__(self, total=7, version="2026.09.16-sriov", iommu=True, vendor="0x8086"):
        self.root = tempfile.mkdtemp()
        self.fail = None
        for d in ("i915", "vfio-pci"):
            os.makedirs(self.p("/sys/bus/pci/drivers/" + d))
        self.dev(PF, vendor, "i915")
        if total is not None:
            self.put(sriov.PCI + PF + "/sriov_totalvfs", total)
            self.put(sriov.PCI + PF + "/sriov_numvfs", 0)
            self.put(sriov.PCI + PF + "/sriov_drivers_autoprobe", 1)
        self.put("/sys/module/i915/version", version)
        if iommu:
            os.makedirs(self.p("/sys/kernel/iommu_groups/0"))
        self.log = []

    def p(self, path):
        return self.root + path

    def put(self, path, v):
        os.makedirs(os.path.dirname(self.p(path)), exist_ok=True)
        with open(self.p(path), "w") as fh:
            fh.write(str(v))

    def dev(self, addr, vendor, drv=None):
        self.put(sriov.PCI + addr + "/class", "0x030000")
        self.put(sriov.PCI + addr + "/vendor", vendor)
        self.put(sriov.PCI + addr + "/device", "0x7d67")
        if drv:
            os.symlink(self.p("/sys/bus/pci/drivers/" + drv), self.p(sriov.PCI + addr + "/driver"))

    def write(self, path, value):
        self.log.append((path.replace(sriov.PCI, ""), str(value)))
        if path.endswith("/sriov_numvfs"):
            cur, n = int(open(self.p(path)).read()), int(value)
            if self.fail and n:
                raise OSError(self.fail, "Input/output error")
            if cur and n:
                raise OSError(16, "Device or resource busy")
            for i in range(cur):
                a = "0000:00:02.%d" % (i + 1)
                os.unlink(self.p(sriov.PCI + PF + "/virtfn%d" % i))
                shutil.rmtree(self.p(sriov.PCI + a))
            for i in range(n):
                a = "0000:00:02.%d" % (i + 1)
                self.dev(a, "0x8086")
                os.symlink(self.p(sriov.PCI + PF), self.p(sriov.PCI + a + "/physfn"))
                os.symlink(self.p(sriov.PCI + a), self.p(sriov.PCI + PF + "/virtfn%d" % i))
        if path == "/sys/bus/pci/drivers_probe":
            os.symlink(self.p("/sys/bus/pci/drivers/vfio-pci"), self.p(sriov.PCI + value + "/driver"))
            return
        self.put(path, value)


class Base(unittest.TestCase):
    def nas(self, **kw):
        n = FakeNas(**kw)
        self.addCleanup(shutil.rmtree, n.root, True)
        for t, v in ((mock.patch.object(sriov, "SYS", n.root), 0), (mock.patch.object(sriov, "_write", n.write), 0)):
            t.start()
            self.addCleanup(t.stop)
        return n


class Detect(Base):
    def test_ready(self):
        self.nas()
        st = sriov.status()
        self.assertEqual((st["state"], st["pf"], st["total"], st["num"]), ("ready", PF, 7, 0))

    def test_stock_driver(self):
        self.nas(version="")
        self.assertEqual(sriov.status()["state"], "no_driver")

    def test_old_gpu(self):
        self.nas(total=None)
        self.assertEqual(sriov.status()["state"], "no_sriov")

    def test_no_iommu(self):
        self.nas(iommu=False)
        self.assertEqual(sriov.status()["state"], "no_iommu")

    def test_amd(self):
        self.nas(vendor="0x1002")
        self.assertEqual(sriov.status()["state"], "none")

    def test_unsupported_refused(self):
        n = self.nas(version="")
        with self.assertRaises(ValueError):
            sriov.set_vfs(2)
        self.assertEqual(n.log, [])


class Change(Base):
    def test_enable_binds_to_vfio_not_host(self):
        n = self.nas()
        self.assertEqual(sriov.set_vfs(2), ["0000:00:02.1", "0000:00:02.2"])
        self.assertEqual(n.log[0], (PF + "/sriov_drivers_autoprobe", "0"))
        self.assertEqual({v["driver"] for v in sriov.status()["vfs"]}, {"vfio-pci"})
        self.assertNotIn(PF + "/driver_override", [x[0] for x in n.log])

    def test_change_goes_through_zero(self):
        n = self.nas()
        sriov.set_vfs(2)
        del n.log[:]
        self.assertEqual(len(sriov.set_vfs(4)), 4)
        self.assertEqual([v for p, v in n.log if p.endswith("sriov_numvfs")], ["0", "4"])

    def test_same_number_changes_nothing(self):
        n = self.nas()
        sriov.set_vfs(3)
        del n.log[:]
        sriov.set_vfs(3)
        self.assertEqual(n.log, [])

    def test_range(self):
        self.nas()
        for bad in (-1, 8):
            with self.assertRaises(ValueError):
                sriov.set_vfs(bad)

    def test_driver_error_is_explained(self):
        n = self.nas()
        n.fail = 5
        with self.assertRaisesRegex(ValueError, "重启 NAS"):
            sriov.set_vfs(1)

    def test_off(self):
        self.nas()
        sriov.set_vfs(2)
        self.assertEqual(sriov.set_vfs(0), [])


class Server(Base):
    """The checks that protect VMs, with two made-up VMs."""

    def setUp(self):
        self.n = self.nas()
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.core = server.Core(self.tmp, self.tmp)
        self.vms = {"a" * 8 + "-1111-4111-8111-" + "a" * 12: ["甲", "running", []],
                    "b" * 8 + "-2222-4222-8222-" + "b" * 12: ["乙", "shut off", []]}
        self.a, self.b = list(self.vms)
        self.started = []

        def pci_add(uuid, addr, force=False):
            self.vms[uuid][2].append(addr)
            return {"ok": True, "backup": "x"}
        for t in (mock.patch.object(server.virsh, "list_domains", lambda: [
                    {"uuid": u, "name": v[0], "state": v[1]} for u, v in self.vms.items()]),
                  mock.patch.object(server.virsh, "dumpxml", lambda u, inactive=False: u),
                  mock.patch.object(server.virsh, "autostart", lambda u: True),
                  mock.patch.object(server.virsh, "power", lambda u, a: self.started.append((u, a)) or ""),
                  mock.patch.object(server.xmlopt, "facts", lambda x: {
                      "title": self.vms[x][0], "hostdevs": [], "hw": {"pci": self.vms[x][2]}}),
                  mock.patch.object(server.devices, "pci_devices", lambda: []),
                  mock.patch.object(self.core, "pci_add", pci_add)):
            t.start()
            self.addCleanup(t.stop)

    def test_bind_gives_each_vm_its_own(self):
        self.core.set_sriov(2)
        self.assertEqual(self.core.sriov_bind(self.a)["addr"], "0000:00:02.1")
        self.assertEqual(self.core.sriov_bind(self.b)["addr"], "0000:00:02.2")
        with self.assertRaisesRegex(ValueError, "已经绑定"):
            self.core.sriov_bind(self.a)

    def test_bind_when_all_used_or_off(self):
        with self.assertRaisesRegex(ValueError, "还没有开启"):
            self.core.sriov_bind(self.a)
        self.core.set_sriov(1)
        self.core.sriov_bind(self.a)
        with self.assertRaisesRegex(ValueError, "都已经绑定"):
            self.core.sriov_bind(self.b)

    def test_running_vm_blocks_any_change(self):
        self.core.set_sriov(2)
        self.core.sriov_bind(self.a)
        for n in (0, 1, 3):
            with self.assertRaisesRegex(ValueError, "正在使用"):
                self.core.set_sriov(n)
        self.assertEqual(sriov.status()["num"], 2)

    def test_stopped_vm_keeps_its_vf(self):
        self.core.set_sriov(2)
        self.vms[self.b][2].append("0000:00:02.2")
        with self.assertRaisesRegex(ValueError, "解除绑定"):
            self.core.set_sriov(1)
        self.core.set_sriov(3)
        self.assertEqual(sriov.status()["num"], 3)

    def test_gpu_already_passed_through_whole(self):
        self.vms[self.b][2].append(PF)
        with self.assertRaisesRegex(ValueError, "本身已经直通"):
            self.core.set_sriov(1)

    def test_saved_and_restored_after_reboot(self):
        self.core.set_sriov(2)
        self.vms[self.b][2].append("0000:00:02.1")
        self.n.write(sriov.PCI + PF + "/sriov_numvfs", 0)  # what a reboot does
        core = server.Core(self.tmp, self.tmp)
        real = open

        def fake_open(p, *a, **k):
            if p == "/proc/uptime":
                import io
                return io.StringIO("60.0 1.0")
            return real(p, *a, **k)
        with mock.patch("builtins.open", fake_open):
            core.restore_sriov()
        self.assertEqual(sriov.status()["num"], 2)
        self.assertEqual(self.started, [(self.b, "start")])

    def test_restore_failure_is_reported(self):
        self.core.set_sriov(1)
        self.n.write(sriov.PCI + PF + "/sriov_numvfs", 0)
        self.n.fail = 5
        self.core.restore_sriov()
        self.assertIn("重启 NAS", self.core.sriov_error)


if __name__ == "__main__":
    unittest.main()
