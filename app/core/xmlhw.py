# -*- coding: utf-8 -*-
"""More pure XML edits: guest agent, performance pack, realistic hardware
identity, NICs, PCI/USB hostdevs, disks, clone rewrite.

Like xmlopt, nothing here runs virsh. Every function takes the root Element
(from xmlopt.Doc) and a param, and edits in place.
"""

import random
import re
import xml.etree.ElementTree as ET

AGENT_NAME = "org.qemu.guest_agent.0"
_HEX = "0123456789abcdef"


def _int(text, default=0):
    try:
        return int((text or "").strip())
    except ValueError:
        return default


def _devices(r):
    dev = r.find("devices")
    if dev is None:
        dev = ET.SubElement(r, "devices")
    return dev


def _insert_dev(r, el, before_tags=("graphics", "video", "memballoon", "rng", "panic")):
    """Insert a device in a sensible spot (before graphics/video/memballoon)."""
    dev = _devices(r)
    kids = list(dev)
    for i, k in enumerate(kids):
        if k.tag in before_tags:
            dev.insert(i, el)
            return el
    dev.append(el)
    return el


# ------------------------------------------------------------------ facts

def facts(r):
    agent = any(c.find("target") is not None and c.find("target").get("name") == AGENT_NAME
                for c in r.findall("devices/channel"))
    nics = []
    for i in r.findall("devices/interface"):
        mac = i.find("mac")
        src = i.find("source")
        tag = i.find("vlan/tag")
        drv = i.find("driver")
        nics.append({"mac": mac.get("address") if mac is not None else "",
                     "type": i.get("type"),
                     "source": (src.get("bridge") or src.get("network") or "") if src is not None else "",
                     "ovs": i.find("virtualport") is not None and i.find("virtualport").get("type") == "openvswitch",
                     "model": i.find("model").get("type") if i.find("model") is not None else "",
                     "vlan": tag.get("id") if tag is not None else "",
                     "queues": drv.get("queues") if drv is not None else ""})
    usb, pci = [], []
    for hd in r.findall("devices/hostdev"):
        if hd.get("type") == "usb":
            v, p = hd.find("source/vendor"), hd.find("source/product")
            usb.append({"vendor": v.get("id") if v is not None else "", "product": p.get("id") if p is not None else ""})
        elif hd.get("type") == "pci":
            a = hd.find("source/address")
            if a is not None:
                pci.append(pci_addr(a))
    cpu = r.find("cpu")
    feats = {f.get("name"): f.get("policy") for f in (cpu.findall("feature") if cpu is not None else [])}
    timers = {t.get("name"): t.attrib for t in r.findall("clock/timer")}
    os_el = r.find("os")
    smbios = os_el.find("smbios").get("mode") if os_el is not None and os_el.find("smbios") is not None else ""
    return {
        "agent_channel": agent,
        "nics": nics,
        "usb": usb,
        "pci": pci,
        "cache_passthrough": cpu is not None and cpu.find("cache") is not None and cpu.find("cache").get("mode") == "passthrough",
        "invtsc": feats.get("invtsc") == "require",
        "migratable": cpu.get("migratable") if cpu is not None else None,
        "timers": timers,
        "smbios": smbios,
        "kvm_hidden": r.find("features/kvm/hidden") is not None and r.find("features/kvm/hidden").get("state") == "on",
        "vendor_id": r.find("features/hyperv/vendor_id") is not None,
        "ioapic_kvm": r.find("features/ioapic") is not None and r.find("features/ioapic").get("driver") == "kvm",
        "disk_serials": {d.find("target").get("dev"): (d.findtext("serial") or "")
                         for d in r.findall("devices/disk") if d.get("device") == "disk" and d.find("target") is not None},
        "disk_ssd": any(d.find("target") is not None and d.find("target").get("rotation_rate") == "1"
                        for d in r.findall("devices/disk") if d.get("device") == "disk"),
        "disk_model": next((" ".join(x for x in ((d.findtext("vendor") or "").strip(), (d.findtext("product") or "").strip()) if x)
                            for d in r.findall("devices/disk") if d.get("device") == "disk" and d.find("product") is not None), ""),
        "sysinfo": {"%s.%s" % (b.tag, e.get("name")): (e.text or "")
                    for si in r.findall("sysinfo") for b in si for e in b.findall("entry")},
        "mac_vendor": next((k for k, pre in MAC_VENDORS.items()
                            if any((m.get("address") or "").lower().startswith(pre) for m in r.findall("devices/interface/mac"))), ""),
        "hypervisor_hidden": cpu is not None and any(f.get("name") == "hypervisor" and f.get("policy") == "disable"
                                                     for f in cpu.findall("feature")),
        "balloon": next((m.get("model") for m in r.findall("devices/memballoon")), ""),
        "balloon_reclaim": any(m.get("freePageReporting") == "on" for m in r.findall("devices/memballoon")),
        "graphics_socket": next((g.get("socket") for g in r.findall("devices/graphics") if g.get("socket")), ""),
        "nvram": (r.findtext("os/nvram") or "").strip(),
        "autostart_hint": None,
    }


def pci_addr(a):
    def h(x, n):
        x = (x or "0").lower()
        x = x[2:] if x.startswith("0x") else x
        return x.zfill(n)
    return "%s:%s:%s.%s" % (h(a.get("domain"), 4), h(a.get("bus"), 2), h(a.get("slot"), 2), (a.get("function") or "0x0")[-1])


# --------------------------------------------------------------- checks

def check(r, f, os_type):
    """Extra issues (same shape as xmlopt.check)."""
    out = []

    def add(i, level, title, detail, action=None, cold=True):
        out.append({"id": i, "level": level, "title": title, "detail": detail, "action": action, "cold": cold})

    if not f["agent_channel"]:
        add("agent", "warn", "没有 QEMU Guest Agent 通道",
            "虚拟机里装了 qemu-guest-agent 也连不上宿主机：飞牛不能正常关机、看不到 IP 和系统信息。"
            "加上通道后，在虚拟机里装好 guest agent 即可。", "agent")
    want_perf = (not f["cache_passthrough"]) or (os_type == "windows" and not f["ioapic_kvm"])
    if r.get("type") == "kvm" and want_perf:
        add("perf", "info", "性能释放包未启用",
            "CPU 缓存拓扑直通、不变 TSC（invtsc）、KVM 中断控制器、网卡多队列和更精确的时钟设置。"
            "游戏、串流和多核负载更稳定。", "perf")
    if f["balloon"] == "virtio" and not f["balloon_reclaim"] and r.find("devices/hostdev") is None:
        add("memreclaim", "info", "虚拟机释放的内存不会还给宿主机",
            "打开空闲内存回收（free page reporting）后，虚拟机里释放掉的内存会还给 NAS，"
            "宿主机内存紧张时很有用。Linux 5.7 以上自动生效；Windows 取决于 virtio 气球驱动版本。", "memreclaim")
    return out


# ----------------------------------------------------------------- actions

def fix_agent(r, _p=None):
    for c in r.findall("devices/channel"):
        t = c.find("target")
        if t is not None and t.get("name") == AGENT_NAME:
            return
    ch = ET.Element("channel", {"type": "unix"})
    ET.SubElement(ch, "target", {"type": "virtio", "name": AGENT_NAME})
    _insert_dev(r, ch, before_tags=("input", "tpm", "graphics", "sound", "audio", "video", "hostdev", "memballoon"))


def fix_memreclaim(r, _p=None):
    """virtio balloon: hand pages the guest frees back to the host (free page reporting)."""
    if r.find("devices/hostdev") is not None:
        raise ValueError("这台虚拟机有直通设备，内存会被整块锁定，空闲内存回收不起作用")
    mbs = [m for m in r.findall("devices/memballoon") if m.get("model") == "virtio"]
    if not mbs:
        raise ValueError("这台虚拟机没有 virtio 内存气球设备")
    for m in mbs:
        m.set("autodeflate", "on")
        m.set("freePageReporting", "on")


def fix_perf(r, _p=None):
    """Performance pack. Safe on any KVM guest; cold."""
    cpu = r.find("cpu")
    if cpu is None or cpu.get("mode") != "host-passthrough":
        raise ValueError("请先把 CPU 模式改成 host-passthrough（体检里的 KVM 修复）")
    # invtsc is dropped by QEMU when the CPU is migratable; these VMs never migrate.
    cpu.set("migratable", "off")
    if cpu.find("cache") is None:
        cache = ET.Element("cache", {"mode": "passthrough"})
        topo = cpu.find("topology")
        idx = list(cpu).index(topo) + 1 if topo is not None else 0
        cpu.insert(idx, cache)
    else:
        cpu.find("cache").set("mode", "passthrough")
    if not any(f.get("name") == "invtsc" for f in cpu.findall("feature")):
        ET.SubElement(cpu, "feature", {"policy": "require", "name": "invtsc"})
    # interrupt controller in kernel
    feats = r.find("features")
    if feats is not None and feats.find("ioapic") is None:
        ET.SubElement(feats, "ioapic", {"driver": "kvm"})
    # clock
    windows = r.find("features/hyperv") is not None
    clock = r.find("clock")
    if clock is None:
        clock = ET.Element("clock", {"offset": "localtime" if windows else "utc"})
        feats_idx = list(r).index(feats) + 1 if feats is not None else len(r)
        r.insert(feats_idx + (1 if r.find("cpu") is not None else 0), clock)
    want = {"rtc": {"tickpolicy": "catchup"}, "pit": {"tickpolicy": "delay"}, "hpet": {"present": "no"}}
    if windows:
        want["hypervclock"] = {"present": "yes"}
    else:
        want["kvmclock"] = {"present": "yes"}
    have = {t.get("name"): t for t in clock.findall("timer")}
    for name, attrs in want.items():
        t = have.get(name)
        if t is None:
            t = ET.SubElement(clock, "timer", {"name": name})
        for k, v in attrs.items():
            t.set(k, v)
    # multiqueue virtio-net
    vcpus = _int(r.findtext("vcpu"), 1)
    q = str(max(1, min(vcpus, 8)))
    for iface in r.findall("devices/interface"):
        m = iface.find("model")
        if m is None or m.get("type") != "virtio":
            continue
        drv = iface.find("driver")
        if drv is None:
            drv = ET.Element("driver", {"name": "vhost"})
            iface.insert(list(iface).index(m) + 1, drv)
        drv.set("name", "vhost")
        if vcpus > 1:
            drv.set("queues", q)


SERIAL_CHARS = "0123456789ABCDEFGHJKLMNPRSTVWXYZ"
# MAC prefixes (OUIs) registered to real NIC makers, so the guest's NIC does not
# advertise QEMU's 52:54:00.
MAC_VENDORS = {"intel": "a0:36:9f", "realtek": "00:e0:4c"}
# SMBIOS fields: (sysinfo block, entry name, max length)
SMBIOS_FIELDS = {
    "sys_vendor": ("system", "manufacturer", 64), "product": ("system", "product", 64),
    "sys_version": ("system", "version", 64), "family": ("system", "family", 64),
    "board_vendor": ("baseBoard", "manufacturer", 64), "board": ("baseBoard", "product", 64),
    "board_version": ("baseBoard", "version", 64),
    "bios_vendor": ("bios", "vendor", 64), "bios_version": ("bios", "version", 64), "bios_date": ("bios", "date", 10),
    "chassis_vendor": ("chassis", "manufacturer", 64),
}
_SMBIOS_TEXT = re.compile(r"^[\x20-\x7e]{0,64}$")


def _serial(n=14, first="S"):
    rnd = random.SystemRandom()
    return first + "".join(rnd.choice(SERIAL_CHARS) for _ in range(n - len(first)))


def realism_params(p):
    """Validate/normalize realism options. Raises ValueError with a readable message."""
    p = dict(p or {})
    out = {"smbios": p.get("smbios") or "host"}
    if out["smbios"] not in ("host", "custom", "keep"):
        raise ValueError("未知的主板信息方式")
    if out["smbios"] == "custom":
        sm = {}
        for k, (_blk, _name, mx) in SMBIOS_FIELDS.items():
            v = str(p.get(k) or "").strip()
            if not _SMBIOS_TEXT.match(v) or len(v) > mx:
                raise ValueError("主板信息只能用英文、数字和常见符号，最长 %d 个字符：%s" % (mx, k))
            sm[k] = v
        if sm["bios_date"] and not re.match(r"^(0[1-9]|1[0-2])/(0[1-9]|[12]\d|3[01])/(19|20)\d\d$", sm["bios_date"]):
            raise ValueError("BIOS 日期格式是 月/日/年，例如 11/28/2024")
        if not sm["sys_vendor"] or not sm["product"]:
            raise ValueError("请至少填写系统厂商和型号")
        out.update(sm)
    dv, dp = str(p.get("disk_vendor") or "").strip(), str(p.get("disk_product") or "").strip()
    if not re.match(r"^[\x20-\x7e]{0,8}$", dv) or not re.match(r"^[\x20-\x7e]{0,16}$", dp):
        raise ValueError("磁盘厂商最长 8 个字符，型号最长 16 个字符（只能用英文和数字）")
    out["disk_vendor"], out["disk_product"] = dv, dp
    out["ssd"] = bool(p.get("ssd", True))
    mv = p.get("mac_vendor") or "keep"
    if mv not in ("keep",) + tuple(MAC_VENDORS):
        raise ValueError("未知的网卡厂商")
    out["mac_vendor"] = mv
    for k in ("hide_kvm", "hide_hypervisor", "no_balloon"):
        out[k] = bool(p.get(k, False))
    return out


def _sysinfo(r, p):
    """<sysinfo type='smbios'> from p (custom) and <os><smbios mode='sysinfo'/>."""
    for old in r.findall("sysinfo"):
        r.remove(old)
    si = ET.Element("sysinfo", {"type": "smbios"})
    blocks = {}
    for blk in ("bios", "system", "baseBoard", "chassis"):  # libvirt's order
        for k, (b, name, _mx) in SMBIOS_FIELDS.items():
            if b == blk and p.get(k):
                if blk not in blocks:
                    blocks[blk] = ET.SubElement(si, blk)
                e = ET.SubElement(blocks[blk], "entry", {"name": name})
                e.text = p[k]
    # each VM gets its own serial numbers, like a real machine
    for blk, name, first in (("system", "serial", "S"), ("baseBoard", "serial", "B"), ("chassis", "serial", "C")):
        if blk not in blocks:
            blocks[blk] = ET.SubElement(si, blk)
        e = ET.SubElement(blocks[blk], "entry", {"name": name})
        e.text = _serial(15, first)
    if "system" in blocks:  # keep entry order: manufacturer product version serial ... family
        sysb = blocks["system"]
        fam = [e for e in sysb if e.get("name") == "family"]
        for e in fam:
            sysb.remove(e)
            sysb.append(e)
    # place right after <vcpu>/<iothreads>/<cputune> (libvirt's own order)
    kids = [c.tag for c in r]
    idx = 0
    for t in ("vcpu", "iothreads", "cputune", "resource"):
        if t in kids:
            idx = kids.index(t) + 1
    r.insert(idx, si)
    os_el = r.find("os")
    sm = os_el.find("smbios")
    if sm is None:
        sm = ET.SubElement(os_el, "smbios")
    sm.set("mode", "sysinfo")


def fix_realism(r, p=None):
    """Realistic hardware identity, instead of 'QEMU' / blank:
    - smbios: host = NAS board/BIOS strings; custom = sysinfo from p; keep = don't touch.
      host/custom also give each VM its own system/board/chassis serial.
    - disks: serial numbers, SSD (rotation_rate=1), SCSI vendor/product strings.
    - mac_vendor: rewrite NIC MACs with a real vendor prefix (the guest's IP may change).
    - hide_kvm: hide the KVM signature (keeps Hyper-V enlightenments via vendor_id).
    - hide_hypervisor: clear the CPUID hypervisor bit (Windows then stops using
      Hyper-V enlightenments: slower).
    - no_balloon: remove the virtio memory balloon (real PCs have none)."""
    p = realism_params(p)
    os_el = r.find("os")
    if os_el is None:
        raise ValueError("缺少 <os>")
    if p["smbios"] == "host":
        for old in r.findall("sysinfo"):
            r.remove(old)
        host = {}
        for k, path in (("sys_vendor", "sys_vendor"), ("product", "product_name"), ("sys_version", "product_version"),
                        ("board_vendor", "board_vendor"), ("board", "board_name"), ("board_version", "board_version"),
                        ("bios_vendor", "bios_vendor"), ("bios_version", "bios_version"), ("bios_date", "bios_date"),
                        ("chassis_vendor", "chassis_vendor")):
            v = host_dmi().get(path, "")
            if v and _SMBIOS_TEXT.match(v) and v.lower() not in ("default string", "to be filled by o.e.m."):
                host[k] = v[:SMBIOS_FIELDS[k][2]]
        if host.get("sys_vendor") and host.get("product"):
            _sysinfo(r, host)
        else:  # no readable DMI: fall back to QEMU's host mode
            sm = os_el.find("smbios")
            if sm is None:
                sm = ET.SubElement(os_el, "smbios")
            sm.set("mode", "host")
    elif p["smbios"] == "custom":
        _sysinfo(r, p)
    for d in r.findall("devices/disk"):
        if d.get("device") != "disk":
            continue
        tgt = d.find("target")
        bus = tgt.get("bus") if tgt is not None else ""
        if p["ssd"] and tgt is not None and bus in ("scsi", "sata", "ide"):
            tgt.set("rotation_rate", "1")
        if not (d.findtext("serial") or "").strip():
            s = ET.Element("serial")
            s.text = _serial(14)
            d.insert(list(d).index(tgt) + 1 if tgt is not None else len(d), s)
        if bus == "scsi":
            for tag in ("vendor", "product"):
                old = d.find(tag)
                if old is not None:
                    d.remove(old)
            ser = d.find("serial")
            pos = list(d).index(ser) + 1
            if p["disk_vendor"]:
                e = ET.Element("vendor")
                e.text = p["disk_vendor"]
                d.insert(pos, e)
                pos += 1
            if p["disk_product"]:
                e = ET.Element("product")
                e.text = p["disk_product"]
                d.insert(pos, e)
    if p["mac_vendor"] in MAC_VENDORS:
        pre = MAC_VENDORS[p["mac_vendor"]]
        for m in r.findall("devices/interface/mac"):
            if not (m.get("address") or "").lower().startswith(pre):
                m.set("address", random_mac(pre))
    cpu = r.find("cpu")
    if cpu is not None:
        hv_feat = [f for f in cpu.findall("feature") if f.get("name") == "hypervisor"]
        if p["hide_hypervisor"]:
            if not hv_feat:
                ET.SubElement(cpu, "feature", {"policy": "disable", "name": "hypervisor"})
            else:
                hv_feat[0].set("policy", "disable")
    if p["no_balloon"]:
        for mb in r.findall("devices/memballoon"):
            for k in list(mb):
                mb.remove(k)
            mb.attrib.clear()
            mb.set("model", "none")
    if p["hide_kvm"]:
        feats = r.find("features")
        if feats is None:
            raise ValueError("缺少 <features>")
        kvm = feats.find("kvm")
        if kvm is None:
            kvm = ET.SubElement(feats, "kvm")
        hid = kvm.find("hidden")
        if hid is None:
            hid = ET.SubElement(kvm, "hidden")
        hid.set("state", "on")
        hv = feats.find("hyperv")
        if hv is not None and hv.find("vendor_id") is None:
            vid = ET.Element("vendor_id", {"state": "on", "value": "GenuineIntel"[:12]})
            # keep libvirt's element order: after reset
            kids = [c.tag for c in hv]
            idx = kids.index("reset") + 1 if "reset" in kids else len(kids)
            hv.insert(idx, vid)


_DMI_DIR = "/sys/class/dmi/id"


def host_dmi():
    """The NAS's own board/BIOS strings (world-readable DMI files only)."""
    out = {}
    for f in ("sys_vendor", "product_name", "product_version", "board_vendor", "board_name", "board_version",
              "bios_vendor", "bios_version", "bios_date", "chassis_vendor"):
        try:
            with open("%s/%s" % (_DMI_DIR, f), encoding="ascii", errors="replace") as fh:
                out[f] = fh.read().strip()
        except OSError:
            out[f] = ""
    return out


def unfix_realism(r, _p=None):
    """Back to QEMU's defaults. Disk serials and MACs are kept (changing them
    again would only confuse the guest)."""
    os_el = r.find("os")
    if os_el is not None and os_el.find("smbios") is not None:
        os_el.remove(os_el.find("smbios"))
    for si in r.findall("sysinfo"):
        r.remove(si)
    for d in r.findall("devices/disk"):
        tgt = d.find("target")
        if tgt is not None and "rotation_rate" in tgt.attrib:
            del tgt.attrib["rotation_rate"]
        for tag in ("vendor", "product"):
            if d.find(tag) is not None:
                d.remove(d.find(tag))
    cpu = r.find("cpu")
    if cpu is not None:
        for f in cpu.findall("feature"):
            if f.get("name") == "hypervisor" and f.get("policy") == "disable":
                cpu.remove(f)
    for mb in r.findall("devices/memballoon"):
        if mb.get("model") == "none":
            mb.set("model", "virtio")
            ET.SubElement(mb, "stats", {"period": "5"})
    kvm = r.find("features/kvm")
    if kvm is not None and kvm.find("hidden") is not None:
        kvm.remove(kvm.find("hidden"))
        if not len(kvm):
            r.find("features").remove(kvm)
    hv = r.find("features/hyperv")
    if hv is not None and hv.find("vendor_id") is not None:
        hv.remove(hv.find("vendor_id"))


def random_mac(prefix="52:54:00"):
    rnd = random.SystemRandom()
    return prefix + ":" + ":".join("%02x" % rnd.randint(0, 255) for _ in range(3))


def nic_add(r, p):
    p = p or {}
    bridge = p.get("bridge") or ""
    if not re.match(r"^[A-Za-z0-9_.:-]{1,32}$", bridge):
        raise ValueError("非法的网桥名")
    iface = ET.Element("interface", {"type": "bridge"})
    ET.SubElement(iface, "mac", {"address": random_mac()})
    ET.SubElement(iface, "source", {"bridge": bridge})
    vlan = str(p.get("vlan") or "").strip()
    if vlan:
        if not vlan.isdigit() or not 1 <= int(vlan) <= 4094:
            raise ValueError("VLAN 必须是 1-4094")
        v = ET.SubElement(iface, "vlan")
        ET.SubElement(v, "tag", {"id": vlan})
    if p.get("ovs", True):
        ET.SubElement(iface, "virtualport", {"type": "openvswitch"})
    ET.SubElement(iface, "model", {"type": p.get("model") or "virtio"})
    last = r.findall("devices/interface")
    dev = _devices(r)
    if last:
        dev.insert(list(dev).index(last[-1]) + 1, iface)
    else:
        _insert_dev(r, iface)
    return iface


def _find_nic(r, mac):
    for i in r.findall("devices/interface"):
        m = i.find("mac")
        if m is not None and m.get("address", "").lower() == (mac or "").lower():
            return i
    raise ValueError("找不到网卡 %s" % mac)


def nic_remove(r, p):
    r.find("devices").remove(_find_nic(r, (p or {}).get("mac")))


def nic_vlan(r, p):
    p = p or {}
    i = _find_nic(r, p.get("mac"))
    v = i.find("vlan")
    if v is not None:
        i.remove(v)
    vlan = str(p.get("vlan") or "").strip()
    if vlan:
        if not vlan.isdigit() or not 1 <= int(vlan) <= 4094:
            raise ValueError("VLAN 必须是 1-4094")
        v = ET.Element("vlan")
        ET.SubElement(v, "tag", {"id": vlan})
        src = i.find("source")
        i.insert(list(i).index(src) + 1 if src is not None else 1, v)


_PCI_RE = re.compile(r"^([0-9a-f]{4}):([0-9a-f]{2}):([0-9a-f]{2})\.([0-7])$")


def pci_hostdev(addr):
    m = _PCI_RE.match((addr or "").lower())
    if not m:
        raise ValueError("非法的 PCI 地址")
    hd = ET.Element("hostdev", {"mode": "subsystem", "type": "pci", "managed": "yes"})
    src = ET.SubElement(hd, "source")
    ET.SubElement(src, "address", {"domain": "0x" + m.group(1), "bus": "0x" + m.group(2),
                                   "slot": "0x" + m.group(3), "function": "0x" + m.group(4)})
    return hd


def pci_add(r, p):
    addr = (p or {}).get("addr")
    hd = pci_hostdev(addr)
    for old in r.findall("devices/hostdev"):
        a = old.find("source/address")
        if old.get("type") == "pci" and a is not None and pci_addr(a) == addr.lower():
            return
    _insert_dev(r, hd, before_tags=("memballoon", "rng", "panic"))


def pci_remove(r, p):
    addr = ((p or {}).get("addr") or "").lower()
    dev = r.find("devices")
    for hd in r.findall("devices/hostdev"):
        a = hd.find("source/address")
        if hd.get("type") == "pci" and a is not None and pci_addr(a) == addr:
            dev.remove(hd)
            return
    raise ValueError("这台虚拟机没有直通 %s" % addr)


def usb_hostdev(vendor, product):
    for x in (vendor, product):
        if not re.match(r"^(0x)?[0-9a-fA-F]{4}$", x or ""):
            raise ValueError("非法的 USB ID")
    hd = ET.Element("hostdev", {"mode": "subsystem", "type": "usb", "managed": "yes"})
    src = ET.SubElement(hd, "source")
    ET.SubElement(src, "vendor", {"id": "0x" + vendor[-4:].lower()})
    ET.SubElement(src, "product", {"id": "0x" + product[-4:].lower()})
    return hd


def disk_target_free(r, bus):
    prefix = {"scsi": "sd", "sata": "sd", "virtio": "vd"}.get(bus, "sd")
    used = {d.find("target").get("dev") for d in r.findall("devices/disk") if d.find("target") is not None}
    for c in "abcdefghijklmnopqrstuvwxyz":
        if prefix + c not in used:
            return prefix + c
    raise ValueError("没有空闲的磁盘名")


def disk_bus_for(r):
    for ctl in r.findall("devices/controller"):
        if ctl.get("type") == "scsi" and ctl.get("model") == "virtio-scsi":
            return "scsi"
    return "virtio"


def disk_element(path, target, bus, iothread=False):
    d = ET.Element("disk", {"type": "file", "device": "disk"})
    drv = {"name": "qemu", "type": "qcow2", "cache": "none", "io": "native", "discard": "unmap", "detect_zeroes": "unmap"}
    if iothread and bus == "virtio":
        drv["iothread"] = "1"
    ET.SubElement(d, "driver", drv)
    ET.SubElement(d, "source", {"file": path})
    ET.SubElement(d, "target", {"dev": target, "bus": bus})
    return d


def disk_add(r, p):
    p = p or {}
    bus = disk_bus_for(r)
    tgt = p.get("target") or disk_target_free(r, bus)
    el = disk_element(p["path"], tgt, bus, iothread=r.find("iothreads") is not None)
    last = r.findall("devices/disk")
    dev = _devices(r)
    if last:
        dev.insert(list(dev).index(last[-1]) + 1, el)
    else:
        dev.insert(0, el)
    return tgt


def disk_remove(r, p):
    tgt = (p or {}).get("target")
    for d in r.findall("devices/disk"):
        t = d.find("target")
        if t is not None and t.get("dev") == tgt and d.get("device") == "disk":
            r.find("devices").remove(d)
            return
    raise ValueError("找不到磁盘 %s" % tgt)


# --------------------------------------------------------------- clone

def clone_rewrite(r, new_name, new_uuid, new_title, disk_map, nvram_path, keep_hostdev=False):
    """Rewrite a domain for a clone. disk_map: {old_path: new_path}."""
    r.find("name").text = new_name
    u = r.find("uuid")
    if u is None:
        u = ET.Element("uuid")
        r.insert(1, u)
    u.text = new_uuid
    t = r.find("title")
    if t is None:
        t = ET.Element("title")
        r.insert(list(r).index(r.find("uuid")) + 1, t)
    t.text = new_title
    for d in r.findall("devices/disk"):
        src = d.find("source")
        if src is not None and src.get("file") in disk_map:
            src.set("file", disk_map[src.get("file")])
    nv = r.find("os/nvram")
    if nv is not None and nvram_path:
        nv.text = nvram_path
    for m in r.findall("devices/interface/mac"):
        m.set("address", random_mac())
    for g in r.findall("devices/graphics"):
        if g.get("socket"):
            g.set("socket", "/var/run/vms/%s.vnc.sock" % new_name)
            ls = g.find("listen")
            if ls is not None and ls.get("socket"):
                ls.set("socket", "/var/run/vms/%s.vnc.sock" % new_name)
    if not keep_hostdev:
        dev = r.find("devices")
        for hd in r.findall("devices/hostdev"):
            dev.remove(hd)
    # strip runtime-only/unique bits
    for path in ("devices/interface/target", "devices/interface/alias"):
        for el in r.findall(path):
            parent = next(p for p in r.iter() if el in list(p))
            parent.remove(el)


ACTIONS = {
    "agent": fix_agent,
    "perf": fix_perf,
    "memreclaim": fix_memreclaim,
    "realism": fix_realism,
    "unrealism": unfix_realism,
    "nic_add": nic_add,
    "nic_remove": nic_remove,
    "nic_vlan": nic_vlan,
    "pci_add": pci_add,
    "pci_remove": pci_remove,
    "disk_remove": disk_remove,
}
