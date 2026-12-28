# -*- coding: utf-8 -*-
"""Intel GPU sharing (SR-IOV): split the integrated GPU into virtual functions (VFs) for VMs.

The physical function (PF, usually 00:02.0) always stays with the NAS, so media
transcoding keeps working. Only VFs are handed to VMs. Nothing here touches the boot
loader or installs a driver: it uses the SR-IOV capable driver that is already loaded.
"""

import glob
import os
import re
import subprocess

SYS = ""  # tests point this at a fake tree
PCI = "/sys/bus/pci/devices/"
ADDR = re.compile(r"^[0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]$")


def _read(path, default=""):
    try:
        with open(SYS + path, "r") as fh:
            return fh.read().strip()
    except OSError:
        return default


def _write(path, value):
    with open(SYS + path, "w") as fh:
        fh.write(str(value))


def _link(path):
    p = SYS + path
    return os.path.basename(os.path.realpath(p)) if os.path.exists(p) else ""


def _int(text):
    try:
        return int(text)
    except ValueError:
        return 0


def _modprobe(name):
    if not SYS:
        subprocess.run(["modprobe", name], capture_output=True, timeout=20)


def intel_gpus():
    """Addresses of Intel display controllers that are not VFs themselves."""
    out = []
    for d in sorted(glob.glob(SYS + PCI + "*")):
        a = os.path.basename(d)
        if (_read(PCI + a + "/class").startswith("0x03") and _read(PCI + a + "/vendor") == "0x8086"
                and not os.path.exists(d + "/physfn")):
            out.append(a)
    return out


def vfs(pf):
    """VF addresses of a PF, in VF order."""
    links = glob.glob(SYS + PCI + pf + "/virtfn*")
    return [os.path.basename(os.path.realpath(x))
            for x in sorted(links, key=lambda x: int(re.sub(r"\D", "", os.path.basename(x)) or 0))]


def driver_ready(pf, drv):
    """True when the loaded driver can create VFs. The stock i915 cannot."""
    if drv == "i915":
        return "sriov" in _read("/sys/module/i915/version").lower() or \
            bool(glob.glob(SYS + PCI + pf + "/drm/card*/*iov"))
    if drv == "xe":
        return os.path.exists(SYS + "/sys/module/xe/parameters/max_vfs")
    return False


def status():
    """What this NAS can do. 'state' is one of: none, no_sriov, no_iommu, no_driver, ready."""
    gpus = intel_gpus()
    if not gpus:
        return {"state": "none", "total": 0, "num": 0, "vfs": []}
    pf = next((a for a in gpus if _int(_read(PCI + a + "/sriov_totalvfs"))), gpus[0])
    base = PCI + pf
    drv = _link(base + "/driver")
    st = {"pf": pf, "device": _read(base + "/device"), "driver": drv,
          "driver_version": _read("/sys/module/%s/version" % drv) if drv else "",
          "total": _int(_read(base + "/sriov_totalvfs")), "num": _int(_read(base + "/sriov_numvfs")),
          "vfs": [{"addr": a, "driver": _link(PCI + a + "/driver"), "group": _link(PCI + a + "/iommu_group")}
                  for a in vfs(pf)]}
    if not st["total"]:
        st["state"] = "no_sriov"
    elif not driver_ready(pf, drv):
        st["state"] = "no_driver"
    elif not glob.glob(SYS + "/sys/kernel/iommu_groups/*"):
        st["state"] = "no_iommu"
    else:
        st["state"] = "ready"
    return st


def set_vfs(n):
    """Create exactly n VFs (0 = off) and leave them for VMs. Returns the VF addresses.

    The kernel only allows 0 -> n, so any change removes every VF first: the caller
    must have checked that no running VM uses one."""
    n = int(n)
    st = status()
    if st["state"] != "ready" and not (n == 0 and st["num"]):
        raise ValueError("这台 NAS 现在不能开启核显 SR-IOV")
    if not 0 <= n <= st["total"]:
        raise ValueError("虚拟核显数量要在 0 到 %d 之间" % st["total"])
    pf, cur = st["pf"], st["num"]
    num = PCI + pf + "/sriov_numvfs"
    if cur != n:
        # keep the NAS's own GPU driver off the VFs, so no extra /dev/dri cards appear on the host
        if n:
            _write(PCI + pf + "/sriov_drivers_autoprobe", 0)
        try:
            if cur:
                _write(num, 0)
            if n:
                _write(num, n)
        except OSError as exc:
            if cur and _int(_read(num)) == 0:
                try:
                    _write(num, cur)
                except OSError:
                    pass
            raise ValueError("核显驱动拒绝了这次设置（%s）。请重启 NAS 后再试；仍然不行，说明驱动和当前内核不匹配。"
                             % (exc.strerror or exc))
        if _int(_read(num)) != n:
            raise ValueError("已写入，但核显驱动没有创建出 %d 个虚拟核显" % n)
    out = vfs(pf)
    if out:
        _modprobe("vfio-pci")
    for a in out:
        if _link(PCI + a + "/driver") == "vfio-pci":
            continue
        try:  # libvirt binds it again when the VM starts, so a failure here is not fatal
            _write(PCI + a + "/driver_override", "vfio-pci")
            if not _link(PCI + a + "/driver"):
                _write("/sys/bus/pci/drivers_probe", a)
        except OSError:
            pass
    return out
