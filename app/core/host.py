# -*- coding: utf-8 -*-
"""Host facts (CPU topology, memory, power) and the few host knobs we change."""

import glob
import os
import re

from . import cpuset

SYS = os.environ.get("VMTUNE_SYSROOT", "")  # tests point this at a fake tree


def _read(path, default=""):
    try:
        with open(SYS + path, "r") as fh:
            return fh.read().strip()
    except OSError:
        return default


def _write(path, value):
    with open(SYS + path, "w") as fh:
        fh.write(str(value))


def cpu_topology():
    online = cpuset.parse(_read("/sys/devices/system/cpu/online", "0"))
    p = cpuset.parse(_read("/sys/devices/cpu_core/cpus"))
    e = cpuset.parse(_read("/sys/devices/cpu_atom/cpus"))
    hybrid = bool(p and e)
    if not hybrid:
        p, e = online, []
    model = ""
    for line in _read("/proc/cpuinfo").splitlines():
        if line.startswith("model name"):
            model = line.split(":", 1)[1].strip()
            break
    cpus = []
    for c in online:
        base = "/sys/devices/system/cpu/cpu%d/cpufreq/" % c
        cpus.append({
            "id": c,
            "kind": "P" if c in p else ("E" if c in e else "?"),
            "max_mhz": int(_read(base + "cpuinfo_max_freq", "0") or 0) // 1000,
            "cur_mhz": int(_read(base + "scaling_cur_freq", "0") or 0) // 1000,
            "governor": _read(base + "scaling_governor"),
            "epp": _read(base + "energy_performance_preference"),
        })
    return {"model": model, "hybrid": hybrid, "p": p, "e": e, "cpus": cpus,
            "epp_choices": _read("/sys/devices/system/cpu/cpu0/cpufreq/"
                                 "energy_performance_available_preferences").split()}


def memory():
    info = {}
    for line in _read("/proc/meminfo").splitlines():
        m = re.match(r"^(\w+):\s+(\d+)", line)
        if m:
            info[m.group(1)] = int(m.group(2)) // 1024  # MiB
    return {
        "total": info.get("MemTotal", 0),
        "available": info.get("MemAvailable", 0),
        "swap_total": info.get("SwapTotal", 0),
        "swap_free": info.get("SwapFree", 0),
        "anon_huge": info.get("AnonHugePages", 0),
        "thp": _read("/sys/kernel/mm/transparent_hugepage/enabled"),
        "ksm_run": _read("/sys/kernel/mm/ksm/run"),
        "ksm_shared": int(_read("/sys/kernel/mm/ksm/pages_shared", "0") or 0) * 4 // 1024,
        "ksm_sharing": int(_read("/sys/kernel/mm/ksm/pages_sharing", "0") or 0) * 4 // 1024,
        "swappiness": _read("/proc/sys/vm/swappiness"),
        "psi": _read("/proc/pressure/memory"),
    }


def fs_of(path):
    """Filesystem type that holds path (longest mount prefix)."""
    best = ("", "")
    for line in _read("/proc/mounts").splitlines():
        parts = line.split()
        if len(parts) < 3:
            continue
        mnt = parts[1].replace("\\040", " ")
        if (path == mnt or path.startswith(mnt.rstrip("/") + "/")) and len(mnt) > len(best[0]):
            best = (mnt, parts[2])
    return best[1]


def _raw(path):
    try:
        with open(path) as fh:
            return fh.read().strip()
    except OSError:
        return ""


def mount_dev(path):
    """Block device name (e.g. 'dm-3', 'md127', 'nvme0n1p1') that holds path."""
    best = ("", "")
    for line in _read("/proc/mounts").splitlines():
        parts = line.split()
        if len(parts) < 3 or not parts[0].startswith("/dev/"):
            continue
        mnt = parts[1].replace("\\040", " ")
        if (path == mnt or path.startswith(mnt.rstrip("/") + "/")) and len(mnt) > len(best[0]):
            best = (mnt, parts[0])
    if not best[1]:
        return ""
    return os.path.basename(os.path.realpath(best[1]))


def leaf_disks(dev, sysfs="/sys/class/block", depth=0):
    """Physical disks under a block device: follows dm/md slaves and partitions to whole disks."""
    if not dev or depth > 6:
        return []
    base = os.path.join(sysfs, dev)
    slaves = os.path.join(base, "slaves")
    if os.path.isdir(slaves) and os.listdir(slaves):
        out = []
        for s in sorted(os.listdir(slaves)):
            out += leaf_disks(s, sysfs, depth + 1)
        return sorted(set(out))
    if os.path.exists(os.path.join(base, "partition")):
        return leaf_disks(os.path.basename(os.path.dirname(os.path.realpath(base))), sysfs, depth + 1)
    return [dev]


def disk_kind(disk, sysfs="/sys/class/block"):
    if disk.startswith("nvme"):
        return "NVMe"
    rot = _raw(os.path.join(sysfs, disk, "queue", "rotational"))
    return "机械硬盘" if rot == "1" else "SATA SSD" if rot == "0" else "未知"


def media_of(path, sysfs="/sys/class/block"):
    """{'kind': 'NVMe' / 'SATA SSD' / '机械硬盘' / '混合', 'models': [...], 'disks': n} for the disks behind path."""
    disks = leaf_disks(mount_dev(path), sysfs)
    if not disks:
        return {"kind": "未知", "models": [], "disks": 0}
    kinds = {disk_kind(d, sysfs) for d in disks}
    models = sorted({_raw(os.path.join(sysfs, d, "device", "model")) for d in disks} - {""})
    return {"kind": kinds.pop() if len(kinds) == 1 else "混合", "models": models, "disks": len(disks)}


def volumes():
    """fnOS storage spaces (/volN mount points) with size, free space and disk type."""
    out = []
    for p in sorted(glob.glob("/vol[0-9]*"), key=lambda x: int(re.sub(r"\D", "", x) or 0)):
        if not os.path.ismount(p):
            continue
        try:
            st = os.statvfs(p)
            total, free = st.f_blocks * st.f_frsize, st.f_bavail * st.f_frsize
        except OSError:
            continue
        try:
            media = media_of(p)
        except Exception:  # noqa
            media = {"kind": "未知", "models": [], "disks": 0}
        out.append({"path": p, "total": total, "free": free, "fs": fs_of(p), "media": media,
                    "pool": os.path.isdir(os.path.join(p, "vm", "pool"))})
    return out


def snapshot():
    return {"cpu": cpu_topology(), "mem": memory(),
            "kernel": _read("/proc/sys/kernel/osrelease"),
            "cmdline": _read("/proc/cmdline")}


# ------------------------------------------------------------------ knobs

def current_knobs():
    topo = cpu_topology()
    p_epp = sorted({c["epp"] for c in topo["cpus"] if c["kind"] == "P" and c["epp"]})
    e_epp = sorted({c["epp"] for c in topo["cpus"] if c["kind"] == "E" and c["epp"]})
    mem = memory()
    return {"epp_p": p_epp[0] if len(p_epp) == 1 else ",".join(p_epp),
            "epp_e": e_epp[0] if len(e_epp) == 1 else ",".join(e_epp),
            "ksm": mem["ksm_run"], "swappiness": mem["swappiness"]}


def set_epp(cpus, value):
    if not re.match(r"^[a-z_]+$", value or ""):
        raise ValueError("bad epp value")
    done = []
    for c in cpus:
        path = "/sys/devices/system/cpu/cpu%d/cpufreq/energy_performance_preference" % int(c)
        if os.path.exists(SYS + path):
            _write(path, value)
            done.append(c)
    return done


def set_ksm(on):
    _write("/sys/kernel/mm/ksm/run", "1" if on else "0")


def set_swappiness(v):
    v = int(v)
    if not 0 <= v <= 200:
        raise ValueError("swappiness 0-200")
    _write("/proc/sys/vm/swappiness", v)


def apply_knobs(knobs):
    """Apply a saved knob dict; missing keys are left alone. Returns list of errors."""
    errors = []
    topo = cpu_topology()
    for key, cpus in (("epp_p", topo["p"]), ("epp_e", topo["e"])):
        if knobs.get(key):
            try:
                set_epp(cpus, knobs[key])
            except Exception as exc:  # noqa
                errors.append("%s: %s" % (key, exc))
    if knobs.get("ksm") in ("0", "1"):
        try:
            set_ksm(knobs["ksm"] == "1")
        except Exception as exc:  # noqa
            errors.append("ksm: %s" % exc)
    if knobs.get("swappiness") not in (None, ""):
        try:
            set_swappiness(knobs["swappiness"])
        except Exception as exc:  # noqa
            errors.append("swappiness: %s" % exc)
    return errors


# ------------------------------------------------------------------ core isolation
# Everything that is not a VM lives in these cgroups (fnOS services and Docker
# containers are in system.slice); VMs are in machine.slice and are not touched.
HOST_SLICES = ("system.slice", "user.slice", "init.scope")
MIN_HOST_CPUS = 2


def host_slice_cpus():
    """AllowedCPUs currently set on system.slice ('' = not restricted)."""
    cur = _read("/sys/fs/cgroup/system.slice/cpuset.cpus")
    if cur and cpuset.parse(cur) == cpuset.parse(_read("/sys/devices/system/cpu/online", "0")):
        return ""  # every online CPU = no restriction
    return cur


def isolation_plan(online, isolate, busy):
    """CPUs the host may use, or None for 'no restriction'.

    isolate: cores the user allows us to take from the host; busy: cores that
    running VMs' vCPUs are pinned to. We only take cores that are both, and never
    leave the host fewer than MIN_HOST_CPUS."""
    take = sorted(set(isolate) & set(busy) & set(online))
    if not take:
        return None
    rest = [c for c in online if c not in take]
    if len(rest) < MIN_HOST_CPUS:
        return None
    return rest


def set_host_cpus(cpus):
    """Restrict (list) or release (None) the host slices. Runtime only: a reboot resets it."""
    import subprocess
    val = cpuset.fmt(cpus) if cpus else ""
    errors = []
    for s in HOST_SLICES:
        p = subprocess.run(["systemctl", "set-property", "--runtime", s, "AllowedCPUs=" + val],
                           capture_output=True, text=True, timeout=30)
        if p.returncode != 0:
            errors.append("%s: %s" % (s, (p.stderr or p.stdout).strip()))
        elif not cpus:
            # systemd 252 drops the property but leaves the old value in the
            # cgroup; put every online CPU back ourselves (the kernel refuses an
            # empty write here with ENOSPC).
            try:
                with open("/sys/fs/cgroup/%s/cpuset.cpus" % s, "w") as f:
                    f.write(_read("/sys/devices/system/cpu/online", "0") + "\n")
            except OSError as e:
                errors.append("%s: %s" % (s, e))
    return errors


def glob_count(pattern):
    return len(glob.glob(SYS + pattern))
