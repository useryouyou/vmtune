# -*- coding: utf-8 -*-
"""Background sampler: per-VM CPU %, memory, disk and network rates.

Samples `virsh domstats` every few seconds and keeps a ring buffer so the UI
can draw the last 10 minutes without asking libvirt itself.
"""

import collections
import json
import os
import threading
import time

from . import virsh

KEEP = 120  # samples (10 min at 5 s)


def _host_cpu():
    with open("/proc/stat") as fh:
        f = fh.readline().split()[1:]
    vals = [int(x) for x in f]
    idle = vals[3] + vals[4]
    return idle, sum(vals)


HIST_KEEP = 1440  # minutes (24 h)
_SUM = ("cpu", "rd", "wr", "rx", "tx")


def _host_mem():
    m = {}
    try:
        with open("/proc/meminfo") as fh:
            for line in fh:
                k, _s, v = line.partition(":")
                m[k] = int(v.split()[0]) // 1024
    except (OSError, ValueError, IndexError):
        return None, None
    return m.get("MemAvailable"), m.get("SwapTotal", 0) - m.get("SwapFree", 0)


def roll_minute(points):
    """Average a minute's samples into one history point (cpu_max keeps the spike)."""
    if not points:
        return None
    n = len(points)
    out = {"t": points[0]["t"] // 60 * 60}
    for k in _SUM:
        vals = [p.get(k) or 0 for p in points]
        out[k] = round(sum(vals) / n, 1) if k == "cpu" else int(sum(vals) / n)
    out["cpu_max"] = max(p.get("cpu") or 0 for p in points)
    for k in ("rss_mib", "mem_used_mib", "avail_mib", "swap_mib"):
        vals = [p[k] for p in points if p.get(k) is not None]
        if vals:
            out[k] = vals[-1]
    return out


class Monitor(object):
    def __init__(self, interval=5, hist_path=None):
        self.interval = interval
        self.lock = threading.Lock()
        self.series = collections.defaultdict(lambda: collections.deque(maxlen=KEEP))
        self.host = collections.deque(maxlen=KEEP)
        self.prev = {}
        self.prev_host = None
        self.ncpu = os.cpu_count() or 1
        self.error = ""
        self.hist = collections.defaultdict(lambda: collections.deque(maxlen=HIST_KEEP))
        self.bucket = collections.defaultdict(list)
        self.bucket_min = None
        self.hist_path = hist_path
        self.saved_at = time.time()
        self._load()

    # ------------------------------------------------- 24 h history
    def _load(self):
        if not self.hist_path:
            return
        try:
            with open(self.hist_path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            return
        cut = time.time() - HIST_KEEP * 60
        for key, pts in (data or {}).items():
            for p in pts:
                if isinstance(p, dict) and p.get("t", 0) >= cut:
                    self.hist[key].append(p)

    def _save(self):
        if not self.hist_path:
            return
        tmp = self.hist_path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({k: list(v) for k, v in self.hist.items()}, fh, separators=(",", ":"))
            os.replace(tmp, self.hist_path)
        except OSError:
            pass
        self.saved_at = time.time()

    def _bucket_add(self, key, point, now):
        minute = int(now) // 60
        if self.bucket_min is not None and minute != self.bucket_min:
            for k, pts in self.bucket.items():
                r = roll_minute(pts)
                if r:
                    self.hist[k].append(r)
            self.bucket = collections.defaultdict(list)
            if time.time() - self.saved_at > 600:
                self._save()
        self.bucket_min = minute
        self.bucket[key].append(point)

    def history(self, uuid):
        with self.lock:
            return {"series": list(self.hist.get(uuid, [])), "host": list(self.hist.get("host", []))}

    def sample(self):
        now = time.time()
        try:
            stats = virsh.domstats()
            self.error = ""
        except virsh.VirshError as exc:
            self.error = str(exc)
            return
        idle, total = _host_cpu()
        with self.lock:
            if self.prev_host:
                di, dt = idle - self.prev_host[0], total - self.prev_host[1]
                hp = {"t": int(now), "cpu": round(100.0 * (1 - di / dt), 1) if dt else 0}
                self.host.append(hp)
                avail, swap = _host_mem()
                self._bucket_add("host", dict(hp, avail_mib=avail, swap_mib=swap), now)
            self.prev_host = (idle, total)
            for uuid, s in stats.items():
                cur = {
                    "cpu": s.get("cpu.time", 0),
                    "rd": sum(v for k, v in s.items() if k.startswith("block.") and k.endswith(".rd.bytes")),
                    "wr": sum(v for k, v in s.items() if k.startswith("block.") and k.endswith(".wr.bytes")),
                    "rx": sum(v for k, v in s.items() if k.startswith("net.") and k.endswith(".rx.bytes")),
                    "tx": sum(v for k, v in s.items() if k.startswith("net.") and k.endswith(".tx.bytes")),
                    "t": now,
                }
                vcpus = s.get("vcpu.current", 1) or 1
                mem_total = s.get("balloon.current", 0)
                mem_avail = s.get("balloon.available", 0)
                mem_unused = s.get("balloon.unused", 0)
                p = self.prev.get(uuid)
                if p and cur["t"] > p["t"]:
                    dt = cur["t"] - p["t"]
                    point = {
                        "t": int(now),
                        # % of the VM's own vCPUs (100 = all vCPUs busy)
                        "cpu": round(max(0.0, (cur["cpu"] - p["cpu"]) / 1e9 / dt / vcpus * 100), 1),
                        "rd": int(max(0, cur["rd"] - p["rd"]) / dt),
                        "wr": int(max(0, cur["wr"] - p["wr"]) / dt),
                        "rx": int(max(0, cur["rx"] - p["rx"]) / dt),
                        "tx": int(max(0, cur["tx"] - p["tx"]) / dt),
                        "mem_mib": mem_total // 1024,
                        "mem_used_mib": (mem_avail - mem_unused) // 1024 if mem_avail and mem_unused else None,
                        "rss_mib": s.get("balloon.rss", 0) // 1024,
                    }
                    self.series[uuid].append(point)
                    self._bucket_add(uuid, point, now)
                self.prev[uuid] = cur
            for gone in [u for u in self.prev if u not in stats]:
                self.prev.pop(gone, None)

    def get(self, uuid=None):
        with self.lock:
            if uuid:
                return {"series": list(self.series.get(uuid, [])), "host": list(self.host)}
            return {"latest": {u: s[-1] for u, s in self.series.items() if s},
                    "host": list(self.host)[-1:] if self.host else [], "error": self.error}

    def run(self):
        while True:
            try:
                self.sample()
            except Exception as exc:  # noqa
                self.error = str(exc)
            time.sleep(self.interval)
