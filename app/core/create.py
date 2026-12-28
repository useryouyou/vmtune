# -*- coding: utf-8 -*-
"""Create a new VM in the same shape fnOS's own VM app produces.

fnOS lists VMs straight from libvirt (ListAllDomains) and reads its own data
from <metadata><customMeta>, so a domain built here - with that metadata, an
8-character random name, the disk in <vol>/vm/pool/<uuid>-xxxx.qcow2 and VNC on
/var/run/vms/<name>.vnc.sock - shows up in the fnOS VM list and console too.

build_xml() is pure (no virsh, no files) so it can be tested anywhere.
"""

import glob
import os
import re
import time
import xml.etree.ElementTree as ET

from . import xmlhw

OVMF = {
    "uefi": ("/usr/share/OVMF/OVMF_CODE_4M.fd", "/usr/share/OVMF/OVMF_VARS_4M.fd"),
    # Microsoft keys enrolled: what Windows 11 expects
    "uefi_secure": ("/usr/share/OVMF/OVMF_CODE_4M.secboot.fd", "/usr/share/OVMF/OVMF_VARS_4M.ms.fd"),
}
NVRAM_DIR = "/var/lib/libvirt/qemu/nvram"
VNC_DIR = "/var/run/vms"

# id: (label, osType, osVersion, defaults)
OS_PRESETS = {
    "win11": ("Windows 11 / Server 2025", "windows", "11",
              {"vcpus": 4, "mem_mib": 8192, "disk_gib": 128, "firmware": "uefi_secure", "tpm": True,
               "disk_bus": "scsi", "nic_model": "virtio"}),
    "win10": ("Windows 10 / Server 2019-2022", "windows", "10",
              {"vcpus": 4, "mem_mib": 4096, "disk_gib": 80, "firmware": "uefi", "tpm": False,
               "disk_bus": "scsi", "nic_model": "virtio"}),
    "linux": ("Linux（Debian / Ubuntu / fnOS 等）", "linux", "6.x - 2.6 Kernel",
              {"vcpus": 2, "mem_mib": 2048, "disk_gib": 32, "firmware": "uefi", "tpm": False,
               "disk_bus": "scsi", "nic_model": "virtio"}),
    "other": ("其他系统", "other", "other",
              {"vcpus": 2, "mem_mib": 2048, "disk_gib": 32, "firmware": "bios", "tpm": False,
               "disk_bus": "sata", "nic_model": "e1000e"}),
}
FIRMWARES = ("uefi", "uefi_secure", "bios")
DISK_BUSES = ("scsi", "sata")
NIC_MODELS = ("virtio", "e1000e")
PIN_MODES = ("none", "exclusive", "shared")
_SAFE_TITLE = re.compile(r"^[^<>&\"'\x00-\x1f]{1,60}$")


class CreateError(ValueError):
    pass


# ------------------------------------------------------------------ inventory

def list_isos(roots=None, max_depth=4, limit=300):
    """ISO images on the data volumes, skipping fnOS @-folders and dot-folders."""
    roots = roots or sorted(glob.glob("/vol[0-9]*"))
    out = []
    for root in roots:
        base_depth = root.rstrip("/").count("/")
        for dirpath, dirnames, filenames in os.walk(root):
            depth = dirpath.count("/") - base_depth
            dirnames[:] = sorted(d for d in dirnames if not d.startswith(("@", ".", "#")))
            if depth >= max_depth:
                dirnames[:] = []
            for f in sorted(filenames):
                if f.lower().endswith(".iso"):
                    p = os.path.join(dirpath, f)
                    try:
                        size = os.path.getsize(p)
                    except OSError:
                        continue
                    out.append({"path": p, "name": f, "gib": round(size / 1024 ** 3, 2),
                                "virtio": f.lower().startswith("virtio-win")})
                    if len(out) >= limit:
                        return out
    return out


def list_pools():
    """<vol>/vm/pool folders fnOS created, with free space."""
    out = []
    for p in sorted(glob.glob("/vol[0-9]*/vm/pool")):
        if not os.path.isdir(p):
            continue
        try:
            st = os.statvfs(p)
            free = st.f_bavail * st.f_frsize / 1024 ** 3
        except OSError:
            free = 0
        try:
            from . import host
            media = host.media_of(p)
        except Exception:  # noqa - the disk type is a hint only
            media = {"kind": "未知", "models": [], "disks": 0}
        out.append({"path": p, "free_gib": round(free, 1), "media": media})
    # fastest first, so the wizard's default lands on NVMe when there is one
    rank = {"NVMe": 0, "SATA SSD": 1, "混合": 2, "未知": 3, "机械硬盘": 4}
    qlc = re.compile(r"SSDPEKNW|SSDPEKNU|QVO|660p|665p", re.I)   # QLC flash slows down on sustained writes
    out.sort(key=lambda x: (rank.get(x["media"]["kind"], 3), any(qlc.search(m) for m in x["media"]["models"]),
                            -x["free_gib"]))
    return out


def options(bridges, host_cpus, host_mem_mib, topo=None, core_use=None):
    isos = list_isos()
    return {
        "topo": topo or {}, "core_use": core_use or {},
        "presets": {k: {"label": v[0], "os_type": v[1], "os_version": v[2], "defaults": v[3]}
                    for k, v in OS_PRESETS.items()},
        "firmwares": FIRMWARES, "disk_buses": DISK_BUSES, "nic_models": NIC_MODELS,
        "isos": isos, "pools": list_pools(), "bridges": bridges,
        "host_cpus": host_cpus, "host_mem_mib": host_mem_mib,
        "ovmf_ok": all(os.path.isfile(a) and os.path.isfile(b) for a, b in OVMF.values()),
        "host_dmi": xmlhw.host_dmi(),
    }


# ------------------------------------------------------------------ validation

def _int(v, lo, hi, what):
    try:
        n = int(v)
    except (TypeError, ValueError):
        raise CreateError("%s 必须是整数" % what)
    if not lo <= n <= hi:
        raise CreateError("%s 范围是 %d-%d" % (what, lo, hi))
    return n


def _cpu_list(v, host_cpus, what):
    if v in (None, ""):
        return []
    if isinstance(v, str):
        v = [x for x in re.split(r"[,\s]+", v) if x]
    out = set()
    for x in v:
        x = str(x)
        m = re.match(r"^(\d+)(?:-(\d+))?$", x)
        if not m:
            raise CreateError("%s 格式不对：%s" % (what, x))
        a, b = int(m.group(1)), int(m.group(2) or m.group(1))
        if a > b or b >= host_cpus:
            raise CreateError("%s 超出宿主机范围（0-%d）" % (what, host_cpus - 1))
        out.update(range(a, b + 1))
    return sorted(out)


def pin_profile(spec, e_cores):
    """Pinning profile (pinning.validate format) for a validated spec, or None.
    Emulator/IO threads default to two E-cores outside the selection, so they
    never steal time from the vCPUs."""
    if spec.get("pin_mode", "none") == "none":
        return None
    cores = spec["cores"]
    if spec["pin_mode"] == "exclusive":
        vc = [[c] for c in cores]
    else:
        vc = [list(cores) for _ in range(spec["vcpus"])]
    emu = spec.get("emulator") or [c for c in e_cores if c not in cores][:2] or list(cores)
    return {"vcpus": vc, "emulator": emu, "iothread": emu}


def validate(spec, host_cpus, bridge_names, check_path):
    """Normalize the wizard's input. check_path(path, want_dir) must raise on a
    path outside the data volumes (storage.check_vol_path)."""
    s = dict(spec or {})
    out = {}
    title = (s.get("title") or "").strip()
    if not _SAFE_TITLE.match(title):
        raise CreateError("名称 1-60 个字符，不能含 < > & 引号")
    out["title"] = title
    preset = s.get("preset") or "linux"
    if preset not in OS_PRESETS:
        raise CreateError("未知的系统类型")
    out["preset"] = preset
    d = OS_PRESETS[preset][3]
    out["vcpus"] = _int(s.get("vcpus", d["vcpus"]), 1, max(1, host_cpus), "vCPU 数")
    out["mem_mib"] = _int(s.get("mem_mib", d["mem_mib"]), 512, 1024 * 1024, "内存（MiB）")
    fw = s.get("firmware") or d["firmware"]
    if fw not in FIRMWARES:
        raise CreateError("未知的固件类型")
    out["firmware"] = fw
    out["tpm"] = bool(s.get("tpm", d["tpm"]))
    if out["tpm"] and fw == "bios":
        raise CreateError("TPM 需要 UEFI 固件")
    bus = s.get("disk_bus") or d["disk_bus"]
    if bus not in DISK_BUSES:
        raise CreateError("未知的磁盘总线")
    out["disk_bus"] = bus
    model = s.get("nic_model") or d["nic_model"]
    if model not in NIC_MODELS:
        raise CreateError("未知的网卡型号")
    out["nic_model"] = model

    mode = s.get("disk_mode") or "new"
    if mode == "new":
        out["disk_gib"] = _int(s.get("disk_gib", d["disk_gib"]), 1, 16384, "磁盘容量（GB）")
        pool = s.get("pool") or ""
        real = check_path(pool, True)
        if not re.match(r"^/vol[0-9]+/", real):
            raise CreateError("磁盘位置必须在存储空间里")
        out["pool"] = pool.rstrip("/")
    elif mode == "existing":
        path = s.get("disk_path") or ""
        check_path(path, False)
        if not re.search(r"\.(qcow2|raw|img)$", path, re.I):
            raise CreateError("已有磁盘只支持 .qcow2 / .raw / .img")
        out["disk_path"] = path
    else:
        raise CreateError("未知的磁盘方式")
    out["disk_mode"] = mode

    for key in ("iso", "driver_iso"):
        v = (s.get(key) or "").strip()
        if v:
            check_path(v, False)
            if not v.lower().endswith(".iso"):
                raise CreateError("光盘镜像必须是 .iso 文件")
        out[key] = v
    if out["iso"] and out["iso"] == out["driver_iso"]:
        out["driver_iso"] = ""

    br = s.get("bridge") or ""
    if br:
        if br not in bridge_names:
            raise CreateError("网桥不存在：%s" % br)
        vlan = str(s.get("vlan") or "").strip()
        if vlan and (not vlan.isdigit() or not 1 <= int(vlan) <= 4094):
            raise CreateError("VLAN 必须是 1-4094")
        out["vlan"] = vlan
    out["bridge"] = br
    # CPU cores: none | exclusive (vCPU i -> core i, one each) | shared (all vCPUs float over the set)
    pm = s.get("pin_mode") or "none"
    if pm not in PIN_MODES:
        raise CreateError("未知的绑核方式")
    out["pin_mode"] = pm
    out["cores"], out["emulator"] = [], []
    if pm != "none":
        cores = _cpu_list(s.get("cores"), host_cpus, "所选核心")
        if not cores:
            raise CreateError("请至少选择一个核心")
        if pm == "exclusive":
            out["vcpus"] = len(cores)
        out["cores"] = cores
        out["emulator"] = _cpu_list(s.get("emulator"), host_cpus, "模拟线程核心")
    rl = s.get("realism")
    out["realism"] = None
    if isinstance(rl, dict) and rl.get("enabled"):
        try:
            out["realism"] = xmlhw.realism_params(rl)
        except ValueError as e:
            raise CreateError(str(e))
    out["perf"] = bool(s.get("perf", True))
    out["agent"] = bool(s.get("agent", True))
    out["autostart"] = bool(s.get("autostart", False))
    out["start"] = bool(s.get("start", False))
    return out


# ------------------------------------------------------------------ build

def _sub(parent, tag, attrs=None, text=None):
    el = ET.SubElement(parent, tag, attrs or {})
    if text is not None:
        el.text = text
    return el


def _cdrom(dev, path, target, boot=None):
    d = _sub(dev, "disk", {"type": "file", "device": "cdrom"})
    _sub(d, "driver", {"name": "qemu", "type": "raw"})
    _sub(d, "source", {"file": path})
    _sub(d, "target", {"dev": target, "bus": "sata"})
    _sub(d, "readonly")
    if boot:
        _sub(d, "boot", {"order": str(boot)})


def _meta(os_type, os_version, autostart, created):
    # fnOS writes each field in its own default namespace; keep the same text.
    return ("<metadata>\n    <customMeta xmlns=\"customMeta\">\n"
            "      <osType xmlns=\"osType\">%s</osType>\n"
            "      <osVersion xmlns=\"osVersion\">%s</osVersion>\n"
            "      <autostart xmlns=\"autostart\">%s</autostart>\n"
            "      <createdTime xmlns=\"createdTime\">%d</createdTime>\n"
            "    </customMeta>\n  </metadata>"
            % (os_type, os_version, "true" if autostart else "false", int(created)))


def build_xml(spec, name, uuid, disk_path, disk_format, ovs=True, created=None):
    """Domain XML for a validated spec. disk_format: qcow2 | raw."""
    _label, os_type, os_version, _d = OS_PRESETS[spec["preset"]]
    windows = os_type == "windows"
    r = ET.Element("domain", {"type": "kvm"})
    _sub(r, "name", text=name)
    _sub(r, "uuid", text=uuid)
    _sub(r, "title", text=spec["title"])
    _sub(r, "metadata")  # placeholder, replaced with fnOS's metadata text below
    kib = str(spec["mem_mib"] * 1024)
    _sub(r, "memory", {"unit": "KiB"}, kib)
    _sub(r, "currentMemory", {"unit": "KiB"}, kib)
    _sub(r, "vcpu", {"placement": "static"}, str(spec["vcpus"]))
    scsi = spec["disk_bus"] == "scsi"
    if scsi:
        _sub(r, "iothreads", text="1")

    os_el = _sub(r, "os")
    _sub(os_el, "type", {"arch": "x86_64", "machine": "q35"}, "hvm")
    fw = spec["firmware"]
    if fw != "bios":
        code, vars_tpl = OVMF[fw]
        secure = fw == "uefi_secure"
        # explicit loader + nvram template (no <firmware><feature>: that form is
        # only accepted together with firmware autoselection)
        _sub(os_el, "loader", {"readonly": "yes", "secure": "yes" if secure else "no", "type": "pflash"}, code)
        _sub(os_el, "nvram", {"template": vars_tpl}, "%s/%s_VARS.fd" % (NVRAM_DIR, name))
    _sub(os_el, "bootmenu", {"enable": "yes", "timeout": "5000"})

    feats = _sub(r, "features")
    _sub(feats, "acpi")
    _sub(feats, "apic")
    if windows:
        hv = _sub(feats, "hyperv", {"mode": "custom"})
        for k in ("relaxed", "vapic"):
            _sub(hv, k, {"state": "on"})
        _sub(hv, "spinlocks", {"state": "on", "retries": "8191"})
        for k in ("vpindex", "runtime", "synic", "stimer", "reset", "frequencies", "tlbflush", "ipi"):
            _sub(hv, k, {"state": "on"})
    if fw != "bios":
        _sub(feats, "smm", {"state": "on"})

    cpu = _sub(r, "cpu", {"mode": "host-passthrough", "check": "none", "migratable": "on"})
    _sub(cpu, "topology", {"sockets": "1", "dies": "1", "cores": str(spec["vcpus"]), "threads": "1"})
    clock = _sub(r, "clock", {"offset": "localtime" if windows else "utc"})
    _sub(clock, "timer", {"name": "rtc", "tickpolicy": "catchup"})
    _sub(clock, "timer", {"name": "pit", "tickpolicy": "delay"})
    _sub(clock, "timer", {"name": "hpet", "present": "no"})
    _sub(clock, "timer", {"name": "hypervclock" if windows else "kvmclock", "present": "yes"})
    _sub(r, "on_poweroff", text="destroy")
    _sub(r, "on_reboot", text="restart")
    _sub(r, "on_crash", text="destroy")
    pm = _sub(r, "pm")
    _sub(pm, "suspend-to-mem", {"enabled": "no"})
    _sub(pm, "suspend-to-disk", {"enabled": "no"})

    dev = _sub(r, "devices")
    _sub(dev, "emulator", text="/usr/bin/qemu-system-x86_64")
    # system disk first in boot order: an empty disk falls through to the installer ISO
    d = _sub(dev, "disk", {"type": "file", "device": "disk"})
    drv = {"name": "qemu", "type": disk_format, "cache": "none", "io": "native", "discard": "unmap", "detect_zeroes": "unmap"}
    _sub(d, "driver", drv)
    _sub(d, "source", {"file": disk_path})
    _sub(d, "target", {"dev": "sda", "bus": "scsi" if scsi else "sata"})
    _sub(d, "boot", {"order": "1"})
    nxt = iter(("sdb", "sdc", "sdd"))
    if spec.get("iso"):
        _cdrom(dev, spec["iso"], next(nxt), boot=2)
    if spec.get("driver_iso"):
        _cdrom(dev, spec["driver_iso"], next(nxt))
    if scsi:
        c = _sub(dev, "controller", {"type": "scsi", "index": "0", "model": "virtio-scsi"})
        _sub(c, "driver", {"iothread": "1"})
    _sub(dev, "controller", {"type": "usb", "index": "0", "model": "qemu-xhci"})
    _sub(dev, "controller", {"type": "virtio-serial", "index": "0"})
    # spare PCIe slots so disks, NICs and passthrough devices can be added later.
    # Indexes must be explicit: a pci controller without one is taken as index 0,
    # which on q35 has to be the pcie-root. The built-in devices take about 5 of
    # these, so 10 leaves ~5 free for hot-plugging NICs / passthrough later.
    _sub(dev, "controller", {"type": "pci", "index": "0", "model": "pcie-root"})
    for i in range(1, 11):
        _sub(dev, "controller", {"type": "pci", "index": str(i), "model": "pcie-root-port"})
    if spec.get("bridge"):
        xmlhw.nic_add(r, {"bridge": spec["bridge"], "vlan": spec.get("vlan"), "ovs": ovs,
                          "model": spec["nic_model"]})
    ch = _sub(dev, "channel", {"type": "qemu-vdagent"})
    src = _sub(ch, "source")
    _sub(src, "clipboard", {"copypaste": "yes"})
    _sub(ch, "target", {"type": "virtio", "name": "com.redhat.spice.0"})
    _sub(dev, "input", {"type": "tablet", "bus": "usb"})
    _sub(dev, "input", {"type": "keyboard", "bus": "usb"})
    if spec["tpm"]:
        t = _sub(dev, "tpm", {"model": "tpm-tis"})
        _sub(t, "backend", {"type": "emulator", "version": "2.0"})
    sock = "%s/%s.vnc.sock" % (VNC_DIR, name)
    g = _sub(dev, "graphics", {"type": "vnc", "socket": sock, "powerControl": "yes"})
    _sub(g, "listen", {"type": "socket", "socket": sock})
    _sub(dev, "audio", {"id": "1", "type": "none"})
    v = _sub(dev, "video")
    _sub(v, "model", {"type": "vga" if fw == "bios" else "virtio", "heads": "1", "primary": "yes"})
    mb = _sub(dev, "memballoon", {"model": "virtio", "autodeflate": "on", "freePageReporting": "on"})
    _sub(mb, "stats", {"period": "5"})

    if spec.get("agent"):
        xmlhw.fix_agent(r)
    if spec.get("perf"):
        xmlhw.fix_perf(r)
    if spec.get("realism"):
        xmlhw.fix_realism(r, spec["realism"])
    ET.indent(r, space="  ")
    text = ET.tostring(r, encoding="unicode")
    meta = _meta(os_type, os_version, spec.get("autostart"), created or time.time())
    return re.sub(r"<metadata\s*/>", lambda _m: meta, text, count=1) + "\n"
