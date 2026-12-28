# -*- coding: utf-8 -*-
"""Host device inventory: USB, PCI (with IOMMU groups and drivers), bridges."""

import glob
import os
import re
import subprocess

# Host drivers we refuse to hand to a VM: taking them would pull the NAS's own
# disks, network or display out from under it.
PROTECTED_DRIVERS = {"ahci", "nvme", "xhci_hcd", "ehci-pci", "e1000e", "igc", "igb", "r8169", "r8125",
                     "i915", "xe", "pcieport", "mei_me", "snd_hda_intel_host", "iwlwifi", "smbus",
                     "i801_smbus", "intel-lpss", "thunderbolt"}


def _read(path, default=""):
    try:
        with open(path, "r") as fh:
            return fh.read().strip()
    except OSError:
        return default


def _run(args):
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=15,
                           env=dict(os.environ, LANG="C", LC_ALL="C"))
        return p.stdout if p.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


def usb_devices():
    names = {}
    for line in _run(["lsusb"]).splitlines():
        m = re.match(r"^Bus (\d+) Device (\d+): ID ([0-9a-f]{4}):([0-9a-f]{4})\s*(.*)$", line)
        if m:
            names[(m.group(3), m.group(4))] = m.group(5).strip()
    out = []
    for d in sorted(glob.glob("/sys/bus/usb/devices/*")):
        vid = _read(d + "/idVendor")
        pid = _read(d + "/idProduct")
        if not vid or not pid:
            continue
        cls = _read(d + "/bDeviceClass")
        if cls == "09":  # hubs
            continue
        label = names.get((vid, pid)) or " ".join(x for x in (_read(d + "/manufacturer"), _read(d + "/product")) if x)
        out.append({"vendor": vid, "product": pid, "name": label or "%s:%s" % (vid, pid),
                    "bus": _read(d + "/busnum"), "dev": _read(d + "/devnum"),
                    "speed": _read(d + "/speed"), "path": os.path.basename(d)})
    return out


def pci_devices():
    names = {}
    for line in _run(["lspci", "-Dnn"]).splitlines():
        m = re.match(r"^([0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7])\s+(.*)$", line)
        if m:
            names[m.group(1)] = m.group(2)
    out = []
    for d in sorted(glob.glob("/sys/bus/pci/devices/*")):
        addr = os.path.basename(d)
        drv = os.path.basename(os.path.realpath(d + "/driver")) if os.path.exists(d + "/driver") else ""
        grp = os.path.basename(os.path.realpath(d + "/iommu_group")) if os.path.exists(d + "/iommu_group") else ""
        cls = _read(d + "/class")
        if cls.startswith("0x0604") or cls.startswith("0x0600"):  # bridges, host bridge
            continue
        vf_of = os.path.basename(os.path.realpath(d + "/physfn")) if os.path.exists(d + "/physfn") else ""
        gpu_vf = bool(vf_of) and cls.startswith("0x03")
        out.append({"addr": addr, "name": names.get(addr, addr), "driver": drv, "group": grp,
                    "gpu_vf": gpu_vf, "vf_count": int(_read(d + "/sriov_numvfs", "0") or 0),
                    "class": cls, "protected": drv in PROTECTED_DRIVERS and not gpu_vf,
                    "vfio": drv == "vfio-pci"})
    groups = {}
    for x in out:
        groups.setdefault(x["group"], []).append(x["addr"])
    for x in out:
        x["group_members"] = groups.get(x["group"], [])
    return out


def bridges():
    out = []
    for d in sorted(glob.glob("/sys/class/net/*")):
        n = os.path.basename(d)
        if n.startswith(("veth", "docker", "br-", "lo", "vnet", "tailscale", "ovs-system")):
            continue
        # fnOS puts each NIC on an Open vSwitch bridge named <nic>-ovs
        is_ovs = n.endswith("-ovs")
        is_br = os.path.isdir(d + "/bridge")
        if is_br or is_ovs:
            out.append({"name": n, "ovs": is_ovs, "state": _read(d + "/operstate")})
    return out
