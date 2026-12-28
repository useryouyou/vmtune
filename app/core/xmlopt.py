# -*- coding: utf-8 -*-
"""Pure functions over libvirt domain XML: find problems and apply fixes.

Nothing here runs virsh, so every rule can be tested on any machine.

fnOS keeps its own data in <metadata> under several default namespaces
(customMeta, osType, ...). ElementTree would rename those to ns0:, ns1:, which
fnOS may not read back. So the <metadata> block is cut out as raw text before
parsing and put back verbatim afterwards.
"""

import re
import xml.etree.ElementTree as ET

from . import xmlhw

_META_RE = re.compile(r"<metadata>.*?</metadata>", re.S)
_META_MARK = "<metadata/>"

HYPERV_ORDER = ["relaxed", "vapic", "spinlocks", "vpindex", "runtime", "synic",
                "stimer", "reset", "vendor_id", "frequencies", "reenlightenment",
                "tlbflush", "ipi", "evmcs"]
HYPERV_WANT = ["relaxed", "vapic", "spinlocks", "vpindex", "runtime", "synic",
               "stimer", "reset", "frequencies", "tlbflush", "ipi"]


class Doc(object):
    def __init__(self, xml_text):
        m = _META_RE.search(xml_text)
        self.meta = m.group(0) if m else None
        body = _META_RE.sub(_META_MARK, xml_text, count=1) if m else xml_text
        self.root = ET.fromstring(body)

    def tostring(self):
        ET.indent(self.root, space="  ")
        text = ET.tostring(self.root, encoding="unicode")
        if self.meta is not None:
            text = re.sub(r"<metadata\s*/>", lambda _m: self.meta, text, count=1)
        return text + "\n"


# --------------------------------------------------------------------- facts

def facts(xml_text):
    d = Doc(xml_text)
    r = d.root
    meta = d.meta or ""
    os_type = ""
    m = re.search(r"<osType[^>]*>([^<]*)</osType>", meta)
    if m:
        os_type = m.group(1).strip().lower()
    vcpu_el = r.find("vcpu")
    mem_el = r.find("memory")
    machine = (r.find("os/type").get("machine") if r.find("os/type") is not None else "") or ""
    cpu = r.find("cpu")
    disks = []
    for disk in r.findall("devices/disk"):
        tgt = disk.find("target")
        src = disk.find("source")
        drv = disk.find("driver")
        disks.append({
            "device": disk.get("device"),
            "target": tgt.get("dev") if tgt is not None else "",
            "bus": tgt.get("bus") if tgt is not None else "",
            "source": (src.get("file") or src.get("dev") or "") if src is not None else "",
            "format": drv.get("type") if drv is not None else "",
            "cache": drv.get("cache") if drv is not None else None,
            "io": drv.get("io") if drv is not None else None,
            "discard": drv.get("discard") if drv is not None else None,
            "detect_zeroes": drv.get("detect_zeroes") if drv is not None else None,
            "iothread": drv.get("iothread") if drv is not None else None,
        })
    hostdevs = []
    for hd in r.findall("devices/hostdev"):
        a = hd.find("source/address")
        if a is not None and a.get("bus"):
            hostdevs.append("%s:%s.%s" % (a.get("bus")[2:] if a.get("bus").startswith("0x") else a.get("bus"),
                                          (a.get("slot") or "")[2:], (a.get("function") or "")[2:]))
        else:
            hostdevs.append(hd.get("type") or "hostdev")
    hv = r.find("features/hyperv")
    return {
        "uuid": (r.findtext("uuid") or "").strip(),
        "name": (r.findtext("name") or "").strip(),
        "title": (r.findtext("title") or "").strip() or (r.findtext("name") or "").strip(),
        "domain_type": r.get("type"),
        "os_type": os_type or ("windows" if hv is not None else "linux"),
        "machine": machine,
        "firmware": "UEFI" if (r.find("os/loader") is not None or
                               (r.find("os") is not None and r.find("os").get("firmware") == "efi")) else "BIOS",
        "vcpus": int((vcpu_el.text or "0").strip()) if vcpu_el is not None else 0,
        "memory_mib": _mem_mib(mem_el),
        "cpu_mode": cpu.get("mode") if cpu is not None else None,
        "cpu_model": cpu.findtext("model") if cpu is not None else None,
        "disks": disks,
        "hostdevs": hostdevs,
        "has_gpu": len(hostdevs) > 0,
        "hyperv": [c.tag for c in hv] if hv is not None else [],
        "iothreads": int((r.findtext("iothreads") or "0").strip() or 0),
        "xml_cputune": r.find("cputune") is not None,
        "lsi_unused": _unused_lsi(r) is not None,
        "net_models": [i.find("model").get("type") for i in r.findall("devices/interface") if i.find("model") is not None],
        "hw": xmlhw.facts(r),
    }


def _mem_mib(el):
    if el is None:
        return 0
    v = int((el.text or "0").strip())
    unit = (el.get("unit") or "KiB").lower()
    mult = {"b": 1.0 / 1048576, "bytes": 1.0 / 1048576, "kib": 1.0 / 1024, "k": 1.0 / 1024,
            "mib": 1, "m": 1, "gib": 1024, "g": 1024}.get(unit, 1.0 / 1024)
    return int(v * mult)


def _unused_lsi(root):
    for ctl in root.findall("devices/controller"):
        if ctl.get("type") == "scsi" and ctl.get("model") == "lsilogic":
            idx = ctl.get("index", "0")
            for disk in root.findall("devices/disk"):
                tgt = disk.find("target")
                if tgt is None or tgt.get("bus") != "scsi":
                    continue
                addr = disk.find("address")
                ctl_of_disk = addr.get("controller", "0") if addr is not None else "0"
                if ctl_of_disk == idx:
                    break
            else:
                return ctl
    return None


# -------------------------------------------------------------------- checks

def check(xml_text):
    """Return a list of issues, each {id, level, title, detail, action, cold}.

    level: bad / warn / info. action: the fix id for apply(), or None.
    cold: True if the fix only takes effect after a full shutdown and start.
    """
    f = facts(xml_text)
    out = []

    def add(i, level, title, detail, action=None, cold=True):
        out.append({"id": i, "level": level, "title": title, "detail": detail,
                    "action": action, "cold": cold})

    if f["domain_type"] == "qemu":
        add("tcg", "bad", "使用纯软件模拟（TCG），没有用 KVM",
            "每条指令都由软件翻译执行，比硬件虚拟化慢 10 倍以上，并占用大量宿主机 CPU。"
            "修复后改为 KVM + host-passthrough。", "kvm")
    elif f["cpu_mode"] not in ("host-passthrough", "host-model"):
        add("cpumodel", "warn", "CPU 型号为模拟型号（%s）" % (f["cpu_model"] or f["cpu_mode"]),
            "改为 host-passthrough 可以把宿主机 CPU 的全部指令集交给虚拟机。", "kvm")

    for d in f["disks"]:
        if d["device"] != "disk" or not d["source"]:
            continue
        miss = []
        if d["cache"] != "none":
            miss.append("cache=none")
        if d["io"] != "native":
            miss.append("io=native")
        if d["discard"] != "unmap":
            miss.append("discard=unmap")
        if d.get("detect_zeroes") != "unmap":
            miss.append("detect_zeroes=unmap")
        if miss:
            add("disk:" + d["target"], "warn", "磁盘 %s 未优化" % d["target"],
                "缺少 %s。discard=unmap 让虚拟机里的 TRIM 真正释放 qcow2 占用的空间；"
                "cache=none + io=native 让 IO 延迟更稳定。" % "、".join(miss), "disk")
            break

    if f["iothreads"] == 0 and any(d["device"] == "disk" and d["bus"] in ("scsi", "virtio") for d in f["disks"]):
        add("iothread", "info", "磁盘 IO 没有独立线程",
            "加一个 IOThread，把磁盘 IO 从 vCPU 线程中拆出来，可以和模拟线程一起绑到能效核。", "iothread")

    if f["os_type"] == "windows":
        missing = [x for x in HYPERV_WANT if x not in f["hyperv"]]
        if missing:
            add("hyperv", "warn", "Hyper-V 优化项不全",
                "缺少：%s。补齐后 Windows 在多核调度、计时、TLB 刷新上的开销会明显下降。" % ", ".join(missing),
                "hyperv")

    if f["lsi_unused"]:
        add("lsi", "info", "存在没有用到的 LSI SCSI 控制器",
            "它没有挂任何磁盘，Windows 里会显示为一个没有驱动的设备。可以删除。", "drop_lsi")

    cds = [d for d in f["disks"] if d["device"] == "cdrom" and d["source"]]
    if cds:
        add("cdrom", "info", "挂着 %d 个光盘镜像" % len(cds),
            "、".join(d["source"].rsplit("/", 1)[-1] for d in cds) + "。装完系统后可以弹出。",
            "eject", cold=False)

    if f["vcpus"] > 1 and not f["xml_cputune"]:
        add("pin", "info", "vCPU 没有绑定到固定核心",
            "vCPU 会在性能核和能效核之间漂移。可以在「绑核」页设置，由本应用在虚拟机启动后自动应用。",
            None, cold=False)
    out.extend(xmlhw.check(Doc(xml_text).root, f["hw"], f["os_type"]))
    return out


# ------------------------------------------------------------------- actions

def schema_view(xml_text):
    """Copy of the XML with fnOS-only extensions removed, for strict validation.

    fnOS puts powerControl='yes' on a socket-based VNC <graphics>, which the
    stock libvirt schema rejects; that one failure masks every other error under
    <devices>. Removing it here lets the rest of the document be checked fully.
    """
    d = Doc(xml_text)
    for g in d.root.iter("graphics"):
        g.attrib.pop("powerControl", None)
    return d.tostring()


def normalize(xml_text):
    """Re-serialize without changes, so a diff against apply() shows only real edits."""
    return Doc(xml_text).tostring()


def apply(xml_text, action, param=None):
    d = Doc(xml_text)
    r = d.root
    fn = {
        "kvm": _fix_kvm,
        "disk": _fix_disk,
        "iothread": _fix_iothread,
        "hyperv": _fix_hyperv,
        "drop_lsi": _fix_drop_lsi,
        "vcpus": _fix_vcpus,
        "memory": _fix_memory,
    }.get(action) or xmlhw.ACTIONS.get(action)
    if fn is None:
        raise ValueError("unknown action: %s" % action)
    fn(r, param)
    return d.tostring()


def _fix_kvm(r, _p):
    r.set("type", "kvm")
    old = r.find("cpu")
    topo = old.find("topology") if old is not None else None
    new = ET.Element("cpu", {"mode": "host-passthrough", "check": "none", "migratable": "on"})
    vcpus = int((r.findtext("vcpu") or "1").strip())
    if topo is not None:
        t = ET.SubElement(new, "topology", dict(topo.attrib))
    else:
        t = ET.SubElement(new, "topology", {"sockets": "1", "dies": "1", "cores": str(vcpus), "threads": "1"})
    _ = t
    if old is not None:
        idx = list(r).index(old)
        r.remove(old)
        r.insert(idx, new)
    else:
        feats = r.find("features")
        idx = list(r).index(feats) + 1 if feats is not None else len(r)
        r.insert(idx, new)


def _fix_disk(r, _p):
    for disk in r.findall("devices/disk"):
        if disk.get("device") != "disk":
            continue
        drv = disk.find("driver")
        if drv is None:
            drv = ET.Element("driver", {"name": "qemu"})
            disk.insert(0, drv)
        drv.set("cache", "none")
        drv.set("io", "native")
        drv.set("discard", "unmap")
        # writes of all-zero blocks become TRIM: no space allocated in the image
        drv.set("detect_zeroes", "unmap")


def _fix_iothread(r, _p):
    if r.find("iothreads") is None:
        el = ET.Element("iothreads")
        el.text = "1"
        vcpu = r.find("vcpu")
        idx = list(r).index(vcpu) + 1 if vcpu is not None else 0
        r.insert(idx, el)
    for ctl in r.findall("devices/controller"):
        if ctl.get("type") == "scsi" and ctl.get("model") == "virtio-scsi":
            drv = ctl.find("driver")
            if drv is None:
                drv = ET.SubElement(ctl, "driver")
            drv.set("iothread", "1")
    for disk in r.findall("devices/disk"):
        tgt = disk.find("target")
        if disk.get("device") == "disk" and tgt is not None and tgt.get("bus") == "virtio":
            drv = disk.find("driver")
            if drv is not None:
                drv.set("iothread", "1")


def _fix_hyperv(r, _p):
    feats = r.find("features")
    if feats is None:
        feats = ET.Element("features")
        os_el = r.find("os")
        r.insert(list(r).index(os_el) + 1 if os_el is not None else 0, feats)
    hv = feats.find("hyperv")
    if hv is None:
        hv = ET.SubElement(feats, "hyperv", {"mode": "custom"})
    have = {c.tag: c for c in hv}
    for name in HYPERV_WANT:
        if name in have:
            continue
        attrs = {"state": "on"}
        if name == "spinlocks":
            attrs["retries"] = "8191"
        el = ET.Element(name, attrs)
        if name == "stimer":
            ET.SubElement(el, "direct", {"state": "on"})
        have[name] = el
    for c in list(hv):
        hv.remove(c)
    for name in HYPERV_ORDER:
        if name in have:
            hv.append(have.pop(name))
    for el in have.values():
        hv.append(el)
    clock = r.find("clock")
    if clock is not None and not any(t.get("name") == "hypervclock" for t in clock.findall("timer")):
        ET.SubElement(clock, "timer", {"name": "hypervclock", "present": "yes"})


def _fix_drop_lsi(r, _p):
    ctl = _unused_lsi(r)
    if ctl is not None:
        r.find("devices").remove(ctl)


def _fix_memory(r, mib):
    mib = int(mib)
    if mib < 256 or mib > 1024 * 1024:
        raise ValueError("内存大小超出范围")
    for tag in ("memory", "currentMemory"):
        el = r.find(tag)
        if el is not None:
            el.text = str(mib * 1024)
            el.set("unit", "KiB")


def _fix_vcpus(r, n):
    n = int(n)
    if n < 1 or n > 256:
        raise ValueError("vcpus out of range")
    vcpu = r.find("vcpu")
    vcpu.text = str(n)
    topo = r.find("cpu/topology")
    if topo is not None:
        topo.set("sockets", "1")
        topo.set("dies", "1")
        topo.set("cores", str(n))
        topo.set("threads", "1")
    ct = r.find("cputune")
    if ct is not None:
        for pin in ct.findall("vcpupin"):
            if int(pin.get("vcpu", "0")) >= n:
                ct.remove(pin)
    for iface in r.findall("devices/interface"):
        drv = iface.find("driver")
        if drv is not None and drv.get("queues") and int(drv.get("queues")) > n:
            drv.set("queues", str(n))
