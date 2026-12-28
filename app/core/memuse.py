# -*- coding: utf-8 -*-
"""Who is using the host's memory and swap: VMs, Docker containers, other services.

Everything is read from /proc and the cgroup v2 tree; nothing is changed.
Paths are parameters so the tests can point them at a fake tree.
"""

import json
import os
import re

PROC = "/proc"
CGROUP = "/sys/fs/cgroup"
DOCKER = "/var/lib/docker/containers"
LIBVIRT_RUN = "/run/libvirt/qemu"

_KB = re.compile(r"^(\w+):\s+(\d+)\s*kB", re.M)
_DOCKER_SCOPE = re.compile(r"docker-([0-9a-f]{64})\.scope")


def _read(path):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


def _int(path):
    t = _read(path).strip()
    return int(t) if t.isdigit() else 0


def meminfo(proc=PROC):
    m = {k: int(v) * 1024 for k, v in _KB.findall(_read(os.path.join(proc, "meminfo")))}
    return {"total": m.get("MemTotal", 0), "available": m.get("MemAvailable", 0),
            "cached": m.get("Cached", 0) + m.get("SReclaimable", 0),
            "swap_total": m.get("SwapTotal", 0),
            "swap_used": m.get("SwapTotal", 0) - m.get("SwapFree", 0)}


def proc_mem(pid, proc=PROC):
    """(rss, swap, name) in bytes for one process."""
    t = _read(os.path.join(proc, str(pid), "status"))
    m = {k: int(v) * 1024 for k, v in _KB.findall(t)}
    nm = re.search(r"^Name:\s*(.+)$", t, re.M)
    return m.get("VmRSS", 0), m.get("VmSwap", 0), (nm.group(1).strip() if nm else "")


def _docker_dirs(docker):
    """fnOS keeps Docker's data root on a volume (e.g. /vol1/docker), not /var/lib/docker."""
    dirs = [docker]
    if docker == DOCKER:
        try:
            cfg = json.loads(_read("/etc/docker/daemon.json") or "{}")
            if cfg.get("data-root"):
                dirs.insert(0, os.path.join(cfg["data-root"], "containers"))
        except ValueError:
            pass
        try:
            dirs += ["/%s/docker/containers" % v for v in sorted(os.listdir("/")) if re.fullmatch(r"vol\d+", v)]
        except OSError:
            pass
    return dirs


def _container_name(cid, docker=DOCKER):
    for d in _docker_dirs(docker):
        t = _read(os.path.join(d, cid, "config.v2.json"))
        if t:
            try:
                return (json.loads(t).get("Name") or cid[:12]).lstrip("/")
            except ValueError:
                break
    return cid[:12]


def containers(cgroup=CGROUP, docker=DOCKER):
    out = []
    base = os.path.join(cgroup, "system.slice")
    try:
        names = os.listdir(base)
    except OSError:
        return out
    for n in names:
        m = _DOCKER_SCOPE.fullmatch(n)
        if not m:
            continue
        d = os.path.join(base, n)
        limit = _read(os.path.join(d, "memory.max")).strip()
        out.append({"name": _container_name(m.group(1), docker),
                    "mem": _int(os.path.join(d, "memory.current")),
                    "swap": _int(os.path.join(d, "memory.swap.current")),
                    "limit": int(limit) if limit.isdigit() else 0})
    return out


def vms(domains, run=LIBVIRT_RUN, proc=PROC):
    """domains: [(name, title, allocated_bytes)] of running VMs."""
    out = []
    for name, title, alloc in domains:
        pid = _read(os.path.join(run, name + ".pid")).strip()
        if not pid.isdigit():
            continue
        rss, swap, _n = proc_mem(pid, proc)
        out.append({"name": title or name, "mem": rss, "swap": swap, "alloc": alloc, "pid": int(pid)})
    return out


def services(skip_pids=(), proc=PROC, top=8):
    """Biggest other processes on the host, grouped by name (not in a container, not QEMU)."""
    groups = {}
    try:
        pids = [p for p in os.listdir(proc) if p.isdigit()]
    except OSError:
        return []
    skip = set(str(p) for p in skip_pids)
    for pid in pids:
        if pid in skip:
            continue
        cg = _read(os.path.join(proc, pid, "cgroup"))
        if "docker-" in cg or "machine.slice" in cg or "machine-qemu" in cg:
            continue
        rss, swap, name = proc_mem(pid, proc)
        if not name or rss + swap == 0:
            continue
        g = groups.setdefault(name, {"name": name, "mem": 0, "swap": 0, "count": 0})
        g["mem"] += rss
        g["swap"] += swap
        g["count"] += 1
    return sorted(groups.values(), key=lambda g: g["mem"] + g["swap"], reverse=True)[:top]


def report(domains, proc=PROC, cgroup=CGROUP, docker=DOCKER, run=LIBVIRT_RUN):
    v = vms(domains, run, proc)
    c = sorted(containers(cgroup, docker), key=lambda x: x["mem"] + x["swap"], reverse=True)
    s = services([x["pid"] for x in v], proc)
    host = meminfo(proc)
    tips = []
    if host["swap_total"] and host["swap_used"] > 0.85 * host["swap_total"]:
        big = sorted([("容器", x) for x in c] + [("虚拟机", x) for x in v],
                     key=lambda kx: kx[1]["swap"], reverse=True)[:3]
        if big and big[0][1]["swap"] > 0:
            tips.append("Swap 快满了，换出最多的是：" + "、".join(
                "%s %s（%.1f GB）" % (k, x["name"], x["swap"] / 1024 ** 3) for k, x in big if x["swap"] > 0))
    for x in c:
        if not x["limit"] and x["mem"] > 1.5 * 1024 ** 3:
            tips.append("容器 %s 占了 %.1f GB 且没有内存上限，可以考虑加上限。" % (x["name"], x["mem"] / 1024 ** 3))
    return {"host": host, "vms": v, "containers": c, "services": s, "tips": tips}
