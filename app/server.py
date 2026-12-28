# -*- coding: utf-8 -*-
"""vmtune: VM tuning console for fnOS.

Runs as root (it calls virsh and writes /sys knobs) and listens only on the
fnOS gateway Unix socket; the gateway authenticates the NAS session and passes
the identity in X-Trim-* headers, which we require to be an administrator.
"""

import argparse
import json
import logging
import os
import re
import shutil
import signal
import socket
import socketserver
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlparse, parse_qs

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from core import sriov, cpuset, create, devices, host, memuse, monitor, pinning, rdp, schedule, storage, streaming, virsh, wsproxy, xmlhw, xmlopt  # noqa: E402
import uuid as uuidlib  # noqa: E402
import xml.etree.ElementTree as ET  # noqa: E402

VERSION = "1.3.2"
MAX_BODY = 256 * 1024
log = logging.getLogger("vmtune")


# ====================================================================== core

_QLC = re.compile(r"SSDPEKNW|SSDPEKNU|QVO|660p|665p", re.I)


def _slow_system_disk(disks):
    """An 'info' issue when the first hard disk lives on a spinning disk or QLC flash."""
    d = next((x for x in disks if x.get("device") == "disk"), None)
    m = (d or {}).get("media") or {}
    if not m:
        return None
    if m.get("kind") == "机械硬盘":
        why = "机械硬盘随机读写慢，开机、更新和打开软件都会卡"
    elif any(_QLC.search(x) for x in m.get("models") or []):
        why = "这块是 QLC 闪存（%s），缓存写满或盘快满时速度会大幅下降" % "、".join(m["models"])
    else:
        return None
    return {"id": "slow_disk", "level": "info", "title": "系统盘放在较慢的硬盘上",
            "detail": "%s 在 %s 上：%s。可以在「快照与备份」里克隆到 NVMe 存储，或新建虚拟机后迁移数据。"
                      % (d.get("target") or "系统盘", d["source"], why)}


def prune_backups(folder, keep=60):
    """Keep the newest `keep` XML backups of a VM plus the very first one (its state before this app)."""
    try:
        names = sorted(n for n in os.listdir(folder) if n.endswith(".xml"))
    except OSError:
        return []
    drop = names[1:-keep] if len(names) > keep + 1 else []
    for n in drop:
        try:
            os.unlink(os.path.join(folder, n))
        except OSError:
            pass
    return drop


_HOOK = "/etc/libvirt/hooks/qemu"


def parse_hook(text):
    """(vm names a GPU-switching hook targets, PCI addresses it mentions) - read only, best effort."""
    names = set(re.findall(r"""^\s*(?:export\s+)?\w*(?:TARGET|VM)\w*\s*=\s*["']?([A-Za-z0-9_.-]+)""", text, re.M))
    pci = {m.lower() for m in re.findall(r"\b(?:[0-9a-fA-F]{4}:)?([0-9a-fA-F]{2}:[0-9a-fA-F]{2}\.[0-7])\b", text)}
    return names, pci


def hook_issues(doms, text):
    """Warn about VMs that pass through a device the hook manages but are not the VM it targets."""
    if not text:
        return
    names, pci = parse_hook(text)
    if not names or not pci:
        return
    for d in doms:
        f = d.get("facts")
        if not f or d["name"] in names:
            continue
        hit = sorted(a for a in f["hostdevs"] if a.lower() in pci)
        if hit:
            d.setdefault("issues", []).append({
                "id": "hook_target", "level": "warn",
                "title": "显卡切换脚本不管这台虚拟机",
                "detail": "它直通了 %s，但 %s 里只写了 %s。这台开机时脚本不会把设备从宿主机或容器里收回来，"
                          "可能开不了机或卡住。把脚本里的虚拟机名改成（或加上）%s 后再给它开机。"
                          % ("、".join(hit), _HOOK, "、".join(sorted(names)), d["name"])})


class Core(object):
    def __init__(self, data_dir, ui_dir, dev=False):
        self.data = data_dir
        self.ui = ui_dir
        self.dev = dev
        self.lock = threading.RLock()
        self.cfg_path = os.path.join(data_dir, "config.json")
        self.cfg = self._load()
        self.last_reconcile = {"at": 0, "applied": [], "errors": []}
        self.sriov_lock = threading.Lock()
        self.sriov_error = ""
        self.jobs = storage.Jobs()
        self.snaps = storage.Snapshots(data_dir, self.backup)
        self.monitor = monitor.Monitor(hist_path=os.path.join(data_dir, "history.json"))

    # ---------------------------------------------------------- config
    def _load(self):
        try:
            with open(self.cfg_path, "r", encoding="utf-8") as fh:
                cfg = json.load(fh)
        except (OSError, ValueError):
            cfg = {}
        cfg.setdefault("profiles", {})
        cfg.setdefault("knobs", {})
        cfg.setdefault("knobs_orig", {})
        cfg.setdefault("pending", {})
        cfg.setdefault("auto_pin", True)
        cfg.setdefault("tasks", [])
        cfg.setdefault("boot", {"enabled": False, "items": []})
        cfg.setdefault("isolate", {"enabled": False, "cpus": []})
        cfg.setdefault("isolate_applied", "")
        cfg.setdefault("moonlight_web", "")
        cfg.setdefault("sriov", {"vfs": 0})
        return cfg

    def save(self):
        tmp = self.cfg_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(self.cfg, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, self.cfg_path)

    # ---------------------------------------------------------- backups
    def backup(self, uuid, reason):
        xml = virsh.dumpxml(uuid, inactive=True)
        d = os.path.join(self.data, "backups", uuid)
        os.makedirs(d, exist_ok=True)
        name = "%s-%s.xml" % (time.strftime("%Y%m%d-%H%M%S"), reason)
        with open(os.path.join(d, name), "w", encoding="utf-8") as fh:
            fh.write(xml)
        prune_backups(d)
        return name

    def list_backups(self, uuid):
        d = os.path.join(self.data, "backups", virsh.check_uuid(uuid))
        try:
            return sorted(os.listdir(d), reverse=True)
        except OSError:
            return []

    def restore(self, uuid, name):
        if "/" in name or not name.endswith(".xml"):
            raise ValueError("非法的备份文件名")
        path = os.path.join(self.data, "backups", virsh.check_uuid(uuid), name)
        with open(path, "r", encoding="utf-8") as fh:
            xml = fh.read()
        self.backup(uuid, "before-restore")
        virsh.define(xml, schema_text=xmlopt.schema_view(xml))
        self._mark_pending(uuid)
        log.info("restore %s <- %s", uuid, name)

    def _domid(self, uuid):
        try:
            return virsh.run("domid", uuid).strip()
        except virsh.VirshError:
            return "-"

    def _mark_pending(self, uuid):
        with self.lock:
            did = self._domid(uuid)
            if did not in ("-", ""):
                self.cfg["pending"][uuid] = did
                self.save()

    def _pending(self, uuid, running):
        did = self.cfg["pending"].get(uuid)
        if not did:
            return False
        if not running or self._domid(uuid) != did:
            # the domain has been cold-started since (or is off): config is live on next boot
            if not running:
                return False
            self.cfg["pending"].pop(uuid, None)
            self.save()
            return False
        return True

    # ---------------------------------------------------------- state
    def state(self):
        snap = host.snapshot()
        doms = []
        for d in virsh.list_domains():
            item = {"uuid": d["uuid"], "name": d["name"], "state": d["state"],
                    "running": d["state"] == "running"}
            try:
                xml = virsh.dumpxml(d["uuid"], inactive=True)
                item["facts"] = xmlopt.facts(xml)
                item["issues"] = xmlopt.check(xml)
            except Exception as exc:  # noqa
                item["error"] = str(exc)
                doms.append(item)
                continue
            f = item["facts"]
            item["title"] = f["title"]
            for disk in f["disks"]:
                if disk["source"].startswith("/"):
                    disk["fs"] = host.fs_of(disk["source"])
                    try:
                        disk["media"] = host.media_of(disk["source"])
                    except Exception:  # noqa - hint only
                        disk["media"] = None
            slow = _slow_system_disk(f["disks"])
            if slow:
                item["issues"].append(slow)
            prof = self.cfg["profiles"].get(d["uuid"])
            item["profile"] = prof
            if prof:
                item["issues"] = [i for i in item["issues"] if i["id"] != "pin"]
            if item["running"]:
                try:
                    item["live"] = {
                        "vcpupin": {str(k): v for k, v in virsh.vcpupin_live(d["uuid"]).items()},
                        "emulator": virsh.emulatorpin_live(d["uuid"]),
                        "iothreads": {str(k): v for k, v in virsh.iothreads_live(d["uuid"]).items()},
                        "where": {str(k): v for k, v in virsh.vcpu_where(d["uuid"]).items()},
                    }
                except virsh.VirshError as exc:
                    item["live_error"] = str(exc)
                try:
                    item["ips"] = streaming.cached_ips(d["uuid"])["ips"]
                except Exception:  # noqa - an address is a nicety, never break the state call
                    item["ips"] = []
            item["pending_restart"] = self._pending(d["uuid"], item["running"])
            try:
                item["autostart"] = virsh.autostart(d["uuid"])
            except virsh.VirshError:
                item["autostart"] = None
            doms.append(item)
        self._shared_pci_issues(doms)
        try:
            with open(_HOOK) as fh:
                hook_issues(doms, fh.read(65536))
        except OSError:
            pass
        host_issues = self._host_issues(snap)
        return {"version": VERSION, "host": snap, "knobs": host.current_knobs(),
                "saved_knobs": self.cfg["knobs"], "auto_pin": self.cfg["auto_pin"],
                "host_issues": host_issues, "domains": doms, "host_dmi": xmlhw.host_dmi(),
                "volumes": host.volumes(),
                "reconcile": self.last_reconcile,
                "isolate": dict(self.cfg.get("isolate") or {}, host_cpus=host.host_slice_cpus()),
                "jobs": [j for j in self.jobs.list() if j["status"] == "running" or
                         (j["ended"] or 0) > time.time() - 120],
                "console": os.path.isfile(os.path.join(self.ui, "novnc", "core", "rfb.js"))}

    @staticmethod
    def _shared_pci_issues(doms):
        """Note PCI devices passed through to more than one VM: only one of them can run at a time."""
        users = {}
        for d in doms:
            for a in (d.get("facts") or {}).get("hostdevs", []):
                if ":" in a:
                    users.setdefault(a, []).append(d)
        for a, ds in users.items():
            if len(ds) < 2:
                continue
            for d in ds:
                others = [o.get("title") or o["name"] for o in ds if o is not d]
                d.setdefault("issues", []).append({
                    "id": "pci_shared", "level": "info",
                    "title": "直通设备 %s 同时分配给了 %s" % (a, "、".join(others)),
                    "detail": "同一个设备同一时间只能给一台虚拟机用。开机时如果另一台正在运行，本应用会拒绝开机并提示；"
                              "显卡切换脚本（hook）里写死了虚拟机名的，也要同步修改。"})

    def _host_issues(self, snap):
        out = []
        mem = snap["mem"]
        if mem["swap_total"] and (mem["swap_total"] - mem["swap_free"]) > mem["swap_total"] * 0.8:
            out.append({"level": "bad", "title": "swap 快用完了",
                        "detail": "已用 %d / %d MiB。宿主机在频繁换页，虚拟机会出现卡顿。"
                                  "根本办法是加内存，或减少虚拟机分配的内存。"
                                  % (mem["swap_total"] - mem["swap_free"], mem["swap_total"])})
        if mem["total"] and mem["available"] < mem["total"] * 0.1:
            out.append({"level": "warn", "title": "可用内存不足 10%%",
                        "detail": "可用 %d MiB / 共 %d MiB。" % (mem["available"], mem["total"])})
        if mem["ksm_run"] == "0":
            out.append({"level": "info", "title": "KSM 内存合并未开启",
                        "detail": "开启后内核会合并多台虚拟机之间相同的内存页，内存紧张时能省出一些空间，代价是少量 CPU。"})
        if self.sriov_error:
            out.append({"level": "warn", "title": "核显 SR-IOV 没有自动恢复", "detail": self.sriov_error})
        p_epp = {c["epp"] for c in snap["cpu"]["cpus"] if c["kind"] == "P"}
        if snap["cpu"]["hybrid"] and p_epp and p_epp != {"performance"}:
            out.append({"level": "info", "title": "性能核的能耗策略是 %s" % "/".join(sorted(p_epp)),
                        "detail": "改为 performance 能降低 vCPU 唤醒和升频的延迟，代价是待机功耗多几瓦。"})
        return out

    # ---------------------------------------------------------- actions
    def fix(self, uuid, action, param=None):
        virsh.check_uuid(uuid)
        with self.lock:
            if action == "eject":
                running = virsh.run("domstate", uuid).strip() == "running"
                xml = virsh.dumpxml(uuid, inactive=True)
                f = xmlopt.facts(xml)
                done = []
                for d in f["disks"]:
                    if d["device"] == "cdrom" and d["source"]:
                        virsh.eject(uuid, d["target"], running)
                        done.append(d["target"])
                log.info("eject %s %s", uuid, done)
                return {"ok": True, "ejected": done}
            xml = virsh.dumpxml(uuid, inactive=True)
            new = xmlopt.apply(xml, action, param)
            name = self.backup(uuid, action)
            virsh.define(new, schema_text=xmlopt.schema_view(new))
            self._mark_pending(uuid)
            log.info("fix %s %s param=%s backup=%s", uuid, action, param, name)
            return {"ok": True, "backup": name}

    def set_profile(self, uuid, profile):
        virsh.check_uuid(uuid)
        online = cpuset.parse(host._read("/sys/devices/system/cpu/online", "0"))
        clean = pinning.validate(profile, online)
        with self.lock:
            self.cfg["profiles"][uuid] = clean
            self.save()
        log.info("profile %s %s", uuid, clean)
        return self.reconcile_one(uuid, clean)

    def clear_profile(self, uuid):
        with self.lock:
            self.cfg["profiles"].pop(uuid, None)
            self.save()
        # release live pins back to all host CPUs
        try:
            online = cpuset.parse(host._read("/sys/devices/system/cpu/online", "0"))
            for i in virsh.vcpupin_live(uuid):
                virsh.pin_vcpu(uuid, i, online)
            virsh.pin_emulator(uuid, online)
            for tid in virsh.iothreads_live(uuid):
                virsh.pin_iothread(uuid, tid, online)
        except virsh.VirshError:
            pass
        log.info("profile cleared %s", uuid)
        return {"ok": True}

    def reconcile_one(self, uuid, prof):
        if virsh.run("domstate", uuid).strip() != "running":
            return {"ok": True, "applied": [], "note": "虚拟机未运行，会在它启动后自动应用。"}
        changes = pinning.plan(prof, virsh.vcpupin_live(uuid), virsh.emulatorpin_live(uuid),
                               virsh.iothreads_live(uuid))
        for kind, idx, cpus in changes:
            if kind == "vcpu":
                virsh.pin_vcpu(uuid, idx, cpus)
            elif kind == "emulator":
                virsh.pin_emulator(uuid, cpus)
            else:
                virsh.pin_iothread(uuid, idx, cpus)
        return {"ok": True, "applied": [[k, i, cpuset.fmt(c)] for k, i, c in changes]}

    def reconcile_all(self):
        applied, errors = [], []
        if self.cfg.get("auto_pin", True):
            for uuid, prof in list(self.cfg["profiles"].items()):
                try:
                    r = self.reconcile_one(uuid, prof)
                    if r.get("applied"):
                        applied.append({"uuid": uuid, "changes": r["applied"]})
                        log.info("reconcile %s %s", uuid, r["applied"])
                except virsh.VirshError as exc:
                    if "failed to get domain" not in str(exc):
                        errors.append({"uuid": uuid, "error": str(exc)})
        self.last_reconcile = {"at": int(time.time()), "applied": applied, "errors": errors}
        self.apply_isolation()  # fallback if an event was missed

    def on_started(self, name):
        """A domain just started (libvirt event): pin it now instead of waiting for the next tick."""
        if not self.cfg.get("auto_pin", True):
            return
        try:
            uuid = virsh.run("domuuid", name).strip()
        except virsh.VirshError:
            return
        prof = self.cfg["profiles"].get(uuid)
        if not prof:
            return
        for _ in range(5):  # vCPU threads can lag the Started event by a moment
            try:
                r = self.reconcile_one(uuid, prof)
                if r.get("applied"):
                    log.info("pin on start %s %s", uuid, r["applied"])
                break
            except virsh.VirshError:
                time.sleep(0.5)
        self.apply_isolation()

    def on_stopped(self, _name):
        self.apply_isolation()

    # ---------------------------------------------------------- core isolation
    def apply_isolation(self):
        """While VMs pinned to the chosen cores run, keep NAS services and Docker off those cores."""
        with self.lock:
            iso = self.cfg.get("isolate") or {}
            topo = host.cpu_topology()
            online = [c["id"] for c in topo["cpus"]]
            want = None
            if iso.get("enabled"):
                try:
                    running = set(virsh.run("list", "--uuid").split())
                except virsh.VirshError:
                    return
                busy = set()
                for uuid, prof in self.cfg["profiles"].items():
                    if uuid in running:
                        for cpus in prof.get("vcpus") or []:
                            busy.update(cpus)
                want = host.isolation_plan(online, iso.get("cpus") or topo["p"], busy)
            want_s = cpuset.fmt(want) if want else ""
            applied = self.cfg.get("isolate_applied", "")
            cur = cpuset.fmt(cpuset.parse(host.host_slice_cpus())) if host.host_slice_cpus() else ""
            if want_s == applied and cur == want_s:
                return
            if not want_s:
                # Release only a restriction that is ours: the one we recorded, or
                # (for 0.2.8, whose release left the cgroup value behind) exactly
                # "all CPUs except the chosen ones".
                chosen = set(iso.get("cpus") or [])
                guess = cpuset.fmt([c for c in online if c not in chosen]) if chosen else ""
                ours = {v for v in (applied, self.cfg.get("isolate_last", ""), guess) if v}
                if not applied and cur not in ours:
                    return  # nothing of ours to release; leave others' settings alone
                if not cur and not applied:
                    return
            errors = host.set_host_cpus(want)
            if errors:
                log.warning("isolation %s failed: %s", want_s or "release", errors)
                return
            if want_s:
                self.cfg["isolate_last"] = want_s
            self.cfg["isolate_applied"] = want_s
            self.save()
            log.info("isolation: host services on %s", want_s or "all CPUs")

    def set_isolation(self, enabled, cpus):
        online = cpuset.parse(host._read("/sys/devices/system/cpu/online", "0"))
        cpus = sorted({int(c) for c in (cpus or [])})
        if any(c not in online for c in cpus):
            raise ValueError("核心不存在")
        if enabled and len(online) - len(cpus) < host.MIN_HOST_CPUS:
            raise ValueError("至少要给 NAS 留 %d 个核心" % host.MIN_HOST_CPUS)
        with self.lock:
            self.cfg["isolate"] = {"enabled": bool(enabled), "cpus": cpus}
            self.save()
        log.info("isolation setting enabled=%s cpus=%s", enabled, cpus)
        self.apply_isolation()
        return {"ok": True, "host_cpus": host.host_slice_cpus()}

    def release_isolation(self):
        with self.lock:
            if self.cfg.get("isolate_applied"):
                host.set_host_cpus(None)
                self.cfg["isolate_applied"] = ""
                self.save()
                log.info("isolation released on exit")

    def watch_events(self):
        while True:
            try:
                virsh.watch_starts(self.on_started, self.on_stopped)
            except Exception as exc:  # noqa
                log.warning("event watch stopped: %s", exc)
            time.sleep(5)

    def delete_vm(self, uuid, confirm, delete_disks):
        """Undefine a powered-off VM; optionally delete its own disk files."""
        virsh.check_uuid(uuid)
        st = virsh.state(uuid)
        if st != "shut off":
            raise ValueError("请先关机再删除（当前：%s）" % st)
        f = xmlopt.facts(virsh.dumpxml(uuid, inactive=True))
        if (confirm or "").strip() not in (f["title"], f["name"]):
            raise ValueError("确认名称不对，没有删除")
        files, kept = [], []
        if delete_disks:
            others = set()
            for d in virsh.list_domains():
                if d["uuid"] == uuid:
                    continue
                try:
                    others.update(x["source"] for x in xmlopt.facts(virsh.dumpxml(d["uuid"], inactive=True))["disks"])
                except Exception:  # noqa
                    pass
            for d in f["disks"]:
                p = d["source"]
                if d["device"] != "disk" or not p.startswith("/"):
                    continue
                try:
                    real = storage.check_vol_path(p, must_exist=True)
                except storage.StorageError:
                    kept.append({"path": p, "why": "不在存储空间里或文件不存在"})
                    continue
                if p in others or real in others:
                    kept.append({"path": p, "why": "还被其他虚拟机使用"})
                    continue
                files.append(real)
        bak = self.backup(uuid, "deleted")
        virsh.undefine(uuid)
        removed = []
        for p in files:
            try:
                os.unlink(p)
                removed.append(p)
            except OSError as exc:
                kept.append({"path": p, "why": str(exc)})
        with self.lock:
            self.cfg["profiles"].pop(uuid, None)
            self.cfg["pending"].pop(uuid, None)
            self.cfg["tasks"] = [t for t in self.cfg["tasks"] if t.get("uuid") != uuid]
            b = self.cfg.get("boot") or {}
            b["items"] = [i for i in b.get("items", []) if i.get("uuid") != uuid]
            self.save()
        if delete_disks:
            shutil.rmtree(os.path.join(self.data, "snapshots", uuid), ignore_errors=True)
        log.info("delete %s (%s) removed=%s kept=%s backup=%s", uuid, f["title"], removed, kept, bak)
        return {"ok": True, "removed": removed, "kept": kept, "backup": bak}

    def set_knobs(self, knobs):
        allowed = {"epp_p", "epp_e", "ksm", "swappiness"}
        knobs = {k: str(v) for k, v in knobs.items() if k in allowed}
        with self.lock:
            cur = host.current_knobs()
            for k in knobs:
                self.cfg["knobs_orig"].setdefault(k, cur.get(k, ""))
            self.cfg["knobs"].update(knobs)
            self.cfg["knobs"] = {k: v for k, v in self.cfg["knobs"].items() if v != ""}
            self.save()
        errors = host.apply_knobs(knobs)
        log.info("knobs %s errors=%s", knobs, errors)
        return {"ok": not errors, "errors": errors}

    def reset_knobs(self):
        with self.lock:
            orig = dict(self.cfg["knobs_orig"])
            self.cfg["knobs"] = {}
            self.cfg["knobs_orig"] = {}
            self.save()
        errors = host.apply_knobs(orig)
        return {"ok": not errors, "errors": errors}

    def recommend(self):
        st_doms = []
        for d in virsh.list_domains():
            try:
                f = xmlopt.facts(virsh.dumpxml(d["uuid"], inactive=True))
            except Exception:  # noqa
                continue
            running = d["state"] == "running"
            n = f["vcpus"]
            if running:
                try:
                    n = len(virsh.vcpupin_live(d["uuid"])) or n
                except virsh.VirshError:
                    pass
            st_doms.append({"uuid": d["uuid"], "title": f["title"], "vcpus": n,
                            "has_gpu": f["has_gpu"], "running": running})
        profiles, notes = pinning.recommend(host.cpu_topology(), st_doms)
        return {"profiles": profiles, "notes": notes}

    # ---------------------------------------------------------- lifecycle
    def fstrim(self, uuid):
        """Ask the guest (via QEMU Guest Agent) to TRIM its filesystems, so the qcow2 file shrinks."""
        virsh.check_uuid(uuid)
        if virsh.state(uuid) != "running":
            raise ValueError("虚拟机没有运行")
        before = self._disk_alloc(uuid)
        try:
            virsh.run("domfstrim", uuid, timeout=600)
        except virsh.VirshError as exc:
            if "agent" in str(exc).lower():
                raise ValueError("连不上虚拟机里的 Guest Agent：请确认已加 Guest Agent 通道，并在虚拟机里装好 qemu-guest-agent")
            raise
        after = self._disk_alloc(uuid)
        log.info("fstrim %s %d -> %d MiB", uuid, before, after)
        return {"ok": True, "before_mib": before, "after_mib": after}

    def _disk_alloc(self, uuid):
        total = 0
        for _t, path, _f in storage._disks(virsh.dumpxml(uuid, inactive=True)):
            try:
                total += os.stat(path).st_blocks * 512
            except OSError:
                pass
        return total // 1048576

    def pci_holders(self, uuid):
        """{pci address: [titles of OTHER running VMs that pass it through]} for this VM's PCI devices."""
        mine = [a for a in xmlopt.facts(virsh.dumpxml(uuid, inactive=True))["hostdevs"] if ":" in a]
        out = {}
        if not mine:
            return out
        for d in virsh.list_domains():
            if d["uuid"] == uuid or d["state"] != "running":
                continue
            try:
                f = xmlopt.facts(virsh.dumpxml(d["uuid"]))
            except Exception:  # noqa
                continue
            for a in set(mine) & set(f["hostdevs"]):
                out.setdefault(a, []).append(f["title"] or d["name"])
        return out

    def power(self, uuid, action):
        virsh.check_uuid(uuid)
        if action in ("start", "resume"):
            held = self.pci_holders(uuid)
            if held:
                raise ValueError("直通设备正被其他运行中的虚拟机占用：" + "；".join(
                    "%s → %s" % (a, "、".join(t)) for a, t in sorted(held.items())) + "。请先把那台关机。")
            gone = [a for a in xmlopt.facts(virsh.dumpxml(uuid, inactive=True))["hw"]["pci"]
                    if not os.path.exists("/sys/bus/pci/devices/" + a)] if action == "start" else []
            if gone:
                raise ValueError("直通设备 %s 现在不存在。如果它是虚拟核显，请到「宿主机 → 核显共享」重新开启；"
                                 "不需要了就在「硬件」页移除。" % "、".join(gone))
        out = virsh.power(uuid, action)
        log.info("power %s %s", uuid, action)
        return {"ok": True, "msg": out.strip()}

    def save_xml(self, uuid, xml_text):
        """Raw XML editor: same domain only, strict schema check, backup first."""
        virsh.check_uuid(uuid)
        cur = xmlopt.facts(virsh.dumpxml(uuid, inactive=True))
        try:
            new = xmlopt.facts(xml_text)
        except ET.ParseError as exc:
            raise ValueError("XML 格式错误：%s" % exc)
        if new["uuid"] != uuid or new["name"] != cur["name"]:
            raise ValueError("不能修改虚拟机的 uuid 和 name（会变成另一台虚拟机）")
        name = self.backup(uuid, "xml-edit")
        virsh.define(xml_text, schema_text=xmlopt.schema_view(xml_text))
        self._mark_pending(uuid)
        log.info("xml edit %s backup=%s", uuid, name)
        return {"ok": True, "backup": name}

    def preview(self, uuid, action, param):
        old = virsh.dumpxml(uuid, inactive=True)
        return {"old": xmlopt.normalize(old), "new": xmlopt.apply(old, action, param)}

    # ---------------------------------------------------------- devices
    def _owner_of_pci(self, addr):
        for d in virsh.list_domains():
            try:
                f = xmlopt.facts(virsh.dumpxml(d["uuid"], inactive=True))
            except Exception:  # noqa
                continue
            if addr in f["hw"]["pci"]:
                yield d, f

    def pci_add(self, uuid, addr, force=False):
        dev = next((x for x in devices.pci_devices() if x["addr"] == addr), None)
        if dev is None:
            raise ValueError("宿主机上没有这个 PCI 设备")
        if dev.get("vf_count"):
            raise ValueError("%s 已经拆分成多个虚拟设备，不能把它本身直通出去，否则分出去的都会失效" % addr)
        if dev["protected"] and not force:
            raise ValueError("%s 正被宿主机的 %s 驱动使用（磁盘、网卡或核显），直通会让 NAS 自己失去它" %
                             (addr, dev["driver"]))
        for d, f in self._owner_of_pci(addr):
            if d["uuid"] != uuid and d["state"] == "running":
                raise ValueError("「%s」正在运行并占用这个设备，先关掉它或把设备从它那里移除" % f["title"])
        members = [m for m in dev["group_members"] if m != addr and not m.startswith(addr[:-1])]
        r = self.fix(uuid, "pci_add", {"addr": addr})
        if members:
            r["warning"] = "同一 IOMMU 组里还有 %s，它们也要直通或不被宿主机使用，否则虚拟机会启动失败" % ", ".join(members)
        return r

    # ---------------------------------------------------------- integrated GPU sharing (SR-IOV)
    def _pci_users(self):
        """{pci address: [{uuid, title, running}]} over every VM's saved and live configuration."""
        out = {}
        for d in virsh.list_domains():
            run = d["state"] != "shut off"
            seen = set()
            for inactive in ((True, False) if run else (True,)):
                try:
                    f = xmlopt.facts(virsh.dumpxml(d["uuid"], inactive=inactive))
                except Exception:  # noqa
                    continue
                for a in set(f["hw"]["pci"]) - seen:
                    seen.add(a)
                    out.setdefault(a, []).append({"uuid": d["uuid"], "title": f["title"] or d["name"], "running": run})
        return out

    def sriov_status(self):
        st = sriov.status()
        users = self._pci_users()
        for v in st["vfs"]:
            v["users"] = users.get(v["addr"], [])
        if st.get("pf"):
            st["name"] = next((x["name"] for x in devices.pci_devices() if x["addr"] == st["pf"]), st["pf"])
            st["pf_users"] = [u["title"] for u in users.get(st["pf"], [])]
        st["saved"] = int((self.cfg.get("sriov") or {}).get("vfs") or 0)
        st["error"] = self.sriov_error
        return st

    def set_sriov(self, n):
        """Change the number of VFs. Any change recreates all of them, so no running VM may use one."""
        n = int(n)
        with self.sriov_lock:
            st = self.sriov_status()
            if st.get("pf_users"):
                raise ValueError("核显本身已经直通给「%s」，先从那台虚拟机移除" % "、".join(st["pf_users"]))
            if n != st["num"]:
                live = sorted({u["title"] for v in st["vfs"] for u in v["users"] if u["running"]})
                if live:
                    raise ValueError("「%s」正在使用虚拟核显，请先关机再改数量" % "、".join(live))
                lost = sorted({u["title"] for v in st["vfs"][n:] for u in v["users"]})
                if lost:
                    raise ValueError("减少后「%s」绑定的虚拟核显就没有了，请先解除绑定" % "、".join(lost))
            addrs = sriov.set_vfs(n)
            with self.lock:
                self.cfg["sriov"] = {"vfs": n}
                self.save()
            self.sriov_error = ""
        log.info("sriov vfs=%d %s", n, addrs)
        return {"ok": True, "num": n, "vfs": addrs}

    def sriov_bind(self, uuid):
        """Give the first unused VF to a VM (written to its saved configuration)."""
        virsh.check_uuid(uuid)
        with self.sriov_lock:
            st = self.sriov_status()
            if not st["vfs"]:
                raise ValueError("还没有开启虚拟核显，请先选择数量并开启")
            if any(u["uuid"] == uuid for v in st["vfs"] for u in v["users"]):
                raise ValueError("这台虚拟机已经绑定了虚拟核显")
            free = next((v["addr"] for v in st["vfs"] if not v["users"]), None)
            if free is None:
                raise ValueError("%d 个虚拟核显都已经绑定，请先把数量调大，或从别的虚拟机解除" % len(st["vfs"]))
            r = self.pci_add(uuid, free)
        log.info("sriov bind %s %s", uuid, free)
        return dict(r, addr=free)

    def restore_sriov(self):
        """VFs disappear when the NAS reboots: create them again, then start autostart VMs that needed them."""
        n = int((self.cfg.get("sriov") or {}).get("vfs") or 0)
        if not n:
            return
        try:
            with self.sriov_lock:
                if sriov.status()["num"] == n:
                    return
                addrs = set(sriov.set_vfs(n))
            log.info("sriov restored %d VFs", n)
        except Exception as exc:  # noqa
            self.sriov_error = "%s 绑定了虚拟核显的虚拟机暂时无法开机。" % exc
            log.error("sriov restore: %s", exc)
            return
        try:
            with open("/proc/uptime") as fh:
                if float(fh.read().split()[0]) > 900:
                    return
        except OSError:
            return
        for d in virsh.list_domains():
            try:
                if (d["state"] == "shut off" and virsh.autostart(d["uuid"]) and
                        addrs & set(xmlopt.facts(virsh.dumpxml(d["uuid"], inactive=True))["hw"]["pci"])):
                    virsh.power(d["uuid"], "start")
                    log.info("sriov: started autostart VM %s", d["uuid"])
            except Exception as exc:  # noqa
                log.error("sriov autostart %s: %s", d["uuid"], exc)

    def at_start(self):
        try:
            self.restore_sriov()
        except Exception as exc:  # noqa
            log.exception("sriov restore failed: %s", exc)
        self.boot_sequence()

    def usb(self, uuid, vendor, product, detach=False):
        running = virsh.state(uuid) == "running"
        el = xmlhw.usb_hostdev(vendor, product)
        xml = ET.tostring(el, encoding="unicode")
        virsh.attach_xml(uuid, xml, live=running, config=True, detach=detach)
        log.info("usb %s %s %s:%s live=%s", "detach" if detach else "attach", uuid, vendor, product, running)
        return {"ok": True, "live": running}

    def disk_add(self, uuid, size_gib):
        xml = virsh.dumpxml(uuid, inactive=True)
        path = storage.new_disk_path(xml, uuid)
        first = next((d["source"] for d in xmlopt.facts(xml)["disks"] if d["device"] == "disk"), None)
        storage.create_disk(path, size_gib, like=first)
        doc = xmlopt.Doc(xml)
        bus = xmlhw.disk_bus_for(doc.root)
        tgt = xmlhw.disk_target_free(doc.root, bus)
        el = xmlhw.disk_element(path, tgt, bus, iothread=doc.root.find("iothreads") is not None)
        running = virsh.state(uuid) == "running"
        self.backup(uuid, "disk-add")
        try:
            virsh.attach_xml(uuid, ET.tostring(el, encoding="unicode"), live=running, config=True)
        except virsh.VirshError:
            os.unlink(path)
            raise
        log.info("disk add %s %s %sG live=%s", uuid, path, size_gib, running)
        return {"ok": True, "target": tgt, "path": path, "live": running}

    def disk_grow(self, uuid, target, size_gib):
        running = virsh.state(uuid) == "running"
        r = storage.grow_disk(uuid, target, size_gib, running)
        log.info("disk grow %s %s %s", uuid, target, r)
        r["ok"] = True
        r["note"] = "磁盘已扩大，还需要在虚拟机系统里扩展分区（Windows：磁盘管理 → 扩展卷）。"
        return r

    # ---------------------------------------------------------- create
    def create_options(self):
        topo = host.cpu_topology()
        titles = {}
        for d in virsh.list_domains():
            try:
                titles[d["uuid"]] = xmlopt.facts(virsh.dumpxml(d["uuid"], inactive=True))["title"] or d["name"]
            except Exception:  # noqa
                titles[d["uuid"]] = d["name"]
        use = {}
        for u, prof in self.cfg["profiles"].items():
            if u not in titles:
                continue
            for i, cpus in enumerate(prof.get("vcpus", [])):
                for c in cpus:
                    use.setdefault(str(c), []).append("%s v%d" % (titles[u], i) if len(cpus) == 1 else titles[u])
            for c in prof.get("emulator", []):
                use.setdefault(str(c), []).append("%s 模拟线程" % titles[u])
        use = {k: sorted(set(v)) for k, v in use.items()}
        return create.options(devices.bridges(), os.cpu_count() or 1, host.memory().get("total", 0),
                              {"p": topo["p"], "e": topo["e"], "hybrid": topo["hybrid"]}, use)

    def _create_prepare(self, spec):
        bridges = {b["name"]: b for b in devices.bridges()}
        s = create.validate(spec, os.cpu_count() or 1, set(bridges),
                            lambda p, want_dir: storage.check_vol_path(p, must_exist=True, want_dir=want_dir))
        name = storage._new_name()
        uid = str(uuidlib.uuid4())
        if s["disk_mode"] == "new":
            path, fmt = os.path.join(s["pool"], "%s-%s.qcow2" % (uid, name[:4])), "qcow2"
        else:
            path = s["disk_path"]
            real = os.path.realpath(path)
            for d in virsh.list_domains():
                try:
                    f = xmlopt.facts(virsh.dumpxml(d["uuid"], inactive=True))
                except Exception:  # noqa
                    continue
                if any(x["source"] and os.path.realpath(x["source"]) == real for x in f["disks"]):
                    raise ValueError("这个磁盘已经属于虚拟机「%s」" % (f["title"] or d["name"]))
            fmt = storage.image_info(path).get("format", "raw")
            if fmt not in ("qcow2", "raw"):
                raise ValueError("不支持的磁盘格式：%s" % fmt)
        ovs = bridges[s["bridge"]]["ovs"] if s["bridge"] else True
        xml = create.build_xml(s, name, uid, path, fmt, ovs=ovs)
        return s, name, uid, path, xml

    def create_preview(self, spec):
        s, name, uid, path, xml = self._create_prepare(spec)
        return {"xml": xml, "name": name, "disk": path, "pin": create.pin_profile(s, host.cpu_topology()["e"])}

    def create_vm(self, spec):
        s, name, uid, path, xml = self._create_prepare(spec)
        made = False
        if s["disk_mode"] == "new":
            storage.create_disk(path, s["disk_gib"])
            made = True
        try:
            virsh.define(xml, schema_text=xmlopt.schema_view(xml))
        except Exception:
            if made:
                try:
                    os.unlink(path)
                except OSError:
                    pass
            raise
        log.info("create %s (%s) uuid=%s disk=%s", name, s["title"], uid, path)
        out = {"ok": True, "uuid": uid, "name": name, "disk": path, "started": False}
        prof = create.pin_profile(s, host.cpu_topology()["e"])
        if prof:
            try:
                self.set_profile(uid, prof)
                out["pinned"] = prof
            except Exception as exc:  # noqa
                out["warning"] = "虚拟机已创建，但绑核方案没保存：%s（可以在「绑核」页再设）" % exc
        if s["start"]:
            try:
                virsh.power(uid, "start")
                out["started"] = True
            except virsh.VirshError as exc:
                out["warning"] = "虚拟机已创建，但开机失败：%s" % exc
        return out

    # ---------------------------------------------------------- snapshots / clone / export
    def snapshot(self, op, uuid, body):
        virsh.check_uuid(uuid)
        if op == "list":
            return {"items": self.snaps.list(uuid)}
        if op == "create":
            return self.jobs.start("snapshot", uuid, "创建快照",
                                   lambda job: self.snaps.create(uuid, body.get("name"), body.get("note"), job))
        if op == "revert":
            sid = body["id"]
            return self.jobs.start("revert", uuid, "回滚快照", lambda job: self._revert(uuid, sid, job))
        if op == "delete":
            self.snaps.delete(uuid, body["id"])
            return {"ok": True}
        raise ValueError("unknown op")

    def _revert(self, uuid, sid, job):
        r = self.snaps.revert(uuid, sid, job)
        self.cfg["pending"].pop(uuid, None)
        return r

    def clone(self, uuid, title, keep_hostdev, dest_dir=None):
        title = (title or "").strip()[:60]
        if not title:
            raise ValueError("请填写新虚拟机的名称")
        if dest_dir:
            storage.check_vol_path(dest_dir, must_exist=True, want_dir=True)   # fail now, not inside the job
        return self.jobs.start("clone", uuid, "克隆为「%s」" % title,
                               lambda job: storage.clone(uuid, title, keep_hostdev, job, dest_dir or None))

    def move(self, uuid, dest, fmt, targets=None):
        storage.check_vol_path(dest, must_exist=True, want_dir=True)
        if virsh.state(uuid) != "shut off":
            raise ValueError("移动磁盘需要先关机")
        storage.plan_move(virsh.dumpxml(uuid, inactive=True), os.path.realpath(dest), fmt, targets)  # fail now
        return self.jobs.start("move", uuid, "移动磁盘到 %s" % dest,
                               lambda job: storage.move_disks(uuid, dest, fmt, job, self.backup, targets))

    def memory(self):
        doms = []
        for d in virsh.list_domains():
            if d["state"] != "running":
                continue
            try:
                f = xmlopt.facts(virsh.dumpxml(d["uuid"], inactive=True))
                doms.append((d["name"], f["title"] or d["name"], (f["memory_mib"] or 0) * 1024 ** 2))
            except Exception:  # noqa
                doms.append((d["name"], d["name"], 0))
        return memuse.report(doms)

    def export(self, uuid, dest, compress):
        storage.check_vol_path(dest, must_exist=True, want_dir=True)
        return self.jobs.start("export", uuid, "导出到 %s" % dest,
                               lambda job: storage.export(uuid, dest, compress, job))

    # ---------------------------------------------------------- schedule
    def save_task(self, task):
        t = schedule.validate(task)
        if t["action"] == "export":
            storage.check_vol_path(t["params"]["dest"], must_exist=True, want_dir=True)
        with self.lock:
            self.cfg["tasks"] = [x for x in self.cfg["tasks"] if x["id"] != t["id"]] + [t]
            self.save()
        return {"ok": True, "task": t}

    def delete_task(self, tid):
        with self.lock:
            self.cfg["tasks"] = [x for x in self.cfg["tasks"] if x["id"] != tid]
            self.save()
        return {"ok": True}

    def run_task(self, t):
        uuid, action = t["uuid"], t["action"]
        log.info("task %s %s %s", t["id"], action, uuid)
        if action in ("start", "shutdown", "force_off", "reboot"):
            st = virsh.state(uuid)
            if action == "start" and st == "running":
                return {"skipped": "已在运行"}
            if action != "start" and st != "running":
                return {"skipped": "未运行"}
            return self.power(uuid, action)
        if action == "fstrim":
            if virsh.state(uuid) != "running":
                return {"skipped": "未运行"}
            return self.fstrim(uuid)

        def cold(job):
            was_running = virsh.state(uuid) == "running"
            if was_running:
                job["msg"] = "正在关机"
                virsh.power(uuid, "shutdown")
                if not schedule.wait_state(uuid, "shut off", 300):
                    raise storage.StorageError("5 分钟内没有关机，任务取消（没有强制关机）")
            try:
                if action == "snapshot":
                    r = self.snaps.create(uuid, "定时快照 " + time.strftime("%m-%d %H:%M"), "计划任务", job)
                    keep = t["params"].get("keep") or 0
                    if keep:
                        auto = [s for s in self.snaps.list(uuid) if s.get("note") == "计划任务"]
                        for old in auto[keep:]:
                            try:
                                self.snaps.delete(uuid, old["id"])
                            except Exception as exc:  # noqa
                                log.warning("prune snapshot %s: %s", old["id"], exc)
                else:
                    r = storage.export(uuid, t["params"]["dest"], t["params"].get("compress"), job)
            finally:
                if was_running:
                    job["msg"] = "重新开机"
                    try:
                        virsh.power(uuid, "start")
                    except virsh.VirshError as exc:
                        log.error("restart after task failed: %s", exc)
            return r
        return self.jobs.start(action, uuid, "计划任务：" + schedule.ACTIONS[action], cold)

    def tick_tasks(self):
        now = time.localtime()
        for t in list(self.cfg["tasks"]):
            if schedule.due(t, now):
                t["last"] = time.strftime("%Y-%m-%d %H:%M", now)
                with self.lock:
                    self.save()
                try:
                    self.run_task(t)
                except Exception as exc:  # noqa
                    log.error("task %s failed: %s", t["id"], exc)

    def boot_sequence(self):
        b = self.cfg.get("boot") or {}
        if not b.get("enabled"):
            return
        try:
            with open("/proc/uptime") as fh:
                up = float(fh.read().split()[0])
        except OSError:
            return
        if up > 900:
            return  # only right after the NAS boots, not on every app restart
        for item in b.get("items", []):
            time.sleep(max(0, min(int(item.get("delay") or 0), 600)))
            try:
                if virsh.state(item["uuid"]) == "shut off":
                    virsh.power(item["uuid"], "start")
                    log.info("boot order: started %s", item["uuid"])
            except Exception as exc:  # noqa
                log.error("boot order %s: %s", item.get("uuid"), exc)

    def streaming(self, uuid):
        try:
            name = xmlopt.facts(virsh.dumpxml(virsh.check_uuid(uuid), inactive=True)).get("title") or ""
        except (virsh.VirshError, ValueError, KeyError):
            name = ""
        return dict(streaming.probe(uuid), name=name, moonlight_web=self.cfg.get("moonlight_web") or "")

    def save_moonlight_web(self, url):
        url = streaming.check_url(url)
        with self.lock:
            self.cfg["moonlight_web"] = url
            self.save()
        return {"ok": True, "moonlight_web": url}

    def save_boot(self, body):
        items = []
        for it in body.get("items") or []:
            items.append({"uuid": virsh.check_uuid(it["uuid"]), "delay": max(0, min(int(it.get("delay") or 0), 600))})
        with self.lock:
            self.cfg["boot"] = {"enabled": bool(body.get("enabled")), "items": items}
            self.save()
        return {"ok": True}


def loop(core, interval):
    errors = host.apply_knobs(core.cfg.get("knobs", {}))
    if errors:
        log.warning("knob errors at start: %s", errors)
    threading.Thread(target=core.at_start, daemon=True).start()
    threading.Thread(target=core.monitor.run, daemon=True).start()
    threading.Thread(target=core.watch_events, daemon=True).start()
    last_min = ""
    while True:
        try:
            core.reconcile_all()
        except Exception as exc:  # noqa
            log.exception("reconcile failed: %s", exc)
        m = time.strftime("%H:%M")
        if m != last_min:
            last_min = m
            try:
                core.tick_tasks()
            except Exception as exc:  # noqa
                log.exception("tasks failed: %s", exc)
        time.sleep(interval)


# ====================================================================== http

def access_ok(headers, dev):
    if dev:
        return True, "dev"
    who = (headers.get("X-Trim-Username") or headers.get("X-Trim-Userid") or "").strip()
    if not who:
        return False, "no_gateway_identity"
    if (headers.get("X-Trim-Isadmin") or "").strip().lower() != "true":
        return False, "not_admin"
    return True, who


class Handler(BaseHTTPRequestHandler):
    server_version = "vmtune/" + VERSION
    sys_version = ""
    protocol_version = "HTTP/1.1"

    def address_string(self):
        return "gateway"

    def log_message(self, fmt, *args):
        pass

    @property
    def core(self):
        return self.server.core

    def _path(self):
        path = urlparse(self.path).path
        prefix = self.server.prefix
        if prefix and path.startswith(prefix):
            path = path[len(prefix):]
        return "/" + path.lstrip("/")

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        elif isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.end_headers()
        self.wfile.write(body)

    def _guard(self):
        ok, why = access_ok(self.headers, self.core.dev)
        if not ok:
            self._send(403, {"error": "forbidden", "reason": why})
        return ok

    def do_GET(self):
        if not self._guard():
            return
        path = self._path()
        q = parse_qs(urlparse(self.path).query)
        try:
            if path in ("/", "/index.html"):
                return self._static("index.html")
            if path.startswith("/images/") or path.startswith("/novnc/") or path.startswith("/guac/") or path in ("/vm.js", "/console.html", "/rdp.html", "/style.css"):
                return self._static(path[1:])
            if path == "/api/console":
                return self._console(q.get("uuid", [""])[0])
            if path == "/api/version":
                return self._send(200, {"version": VERSION})
            if path == "/api/rdp":
                return self._rdp(q.get("token", [""])[0])
            if path == "/api/state":
                return self._send(200, self.core.state())
            if path == "/api/history":
                return self._send(200, self.core.monitor.history(virsh.check_uuid(q.get("uuid", [""])[0])))
            if path == "/api/stats":
                u = q.get("uuid", [""])[0]
                return self._send(200, self.core.monitor.get(virsh.check_uuid(u) if u else None))
            if path == "/api/agent":
                return self._send(200, virsh.agent_info(q.get("uuid", [""])[0]))
            if path == "/api/streaming":
                return self._send(200, self.core.streaming(q.get("uuid", [""])[0]))
            if path == "/api/devices":
                return self._send(200, {"usb": devices.usb_devices(), "pci": devices.pci_devices(),
                                        "bridges": devices.bridges()})
            if path == "/api/sriov":
                return self._send(200, self.core.sriov_status())
            if path == "/api/snapshots":
                return self._send(200, self.core.snapshot("list", q.get("uuid", [""])[0], {}))
            if path == "/api/memory":
                return self._send(200, self.core.memory())
            if path == "/api/jobs":
                return self._send(200, {"items": self.core.jobs.list()})
            if path == "/api/tasks":
                return self._send(200, {"tasks": self.core.cfg["tasks"], "boot": self.core.cfg["boot"],
                                        "actions": schedule.ACTIONS})
            if path == "/api/diskinfo":
                u = q.get("uuid", [""])[0]
                out = []
                for d in xmlopt.facts(virsh.dumpxml(u, inactive=True))["disks"]:
                    if d["device"] == "disk" and d["source"].startswith("/"):
                        try:
                            i = storage.image_info(d["source"])
                            d["virtual_gib"] = round(i.get("virtual-size", 0) / 1024 ** 3, 1)
                            d["actual_gib"] = round(i.get("actual-size", 0) / 1024 ** 3, 1)
                            d["snapshots"] = len(i.get("snapshots", []))
                        except Exception as exc:  # noqa
                            d["info_error"] = str(exc)[:200]
                    out.append(d)
                return self._send(200, {"disks": out})
            if path == "/api/create/options":
                return self._send(200, self.core.create_options())
            if path == "/api/recommend":
                return self._send(200, self.core.recommend())
            if path == "/api/backups":
                return self._send(200, {"items": self.core.list_backups(q.get("uuid", [""])[0])})
            if path == "/api/xml":
                uuid = q.get("uuid", [""])[0]
                return self._send(200, {"xml": virsh.dumpxml(uuid, inactive=True)})
            if path == "/api/preview":
                uuid, action = q.get("uuid", [""])[0], q.get("action", [""])[0]
                param = q.get("param", [None])[0]
                old = virsh.dumpxml(uuid, inactive=True)
                return self._send(200, {"old": xmlopt.normalize(old), "new": xmlopt.apply(old, action, param)})
            if path == "/api/log":
                return self._send(200, {"text": _tail(os.path.join(self.core.data, "logs", "vmtune.log"), 200)})
            return self._send(404, {"error": "not found"})
        except Exception as exc:  # noqa
            log.exception("GET %s", path)
            return self._send(500, {"error": str(exc)})

    def do_POST(self):
        if not self._guard():
            return
        if self.headers.get("X-Vmtune") != "1":
            return self._send(400, {"error": "missing X-Vmtune header"})
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_BODY:
            return self._send(413, {"error": "too large"})
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            return self._send(400, {"error": "bad json"})
        path = self._path()
        c = self.core
        try:
            if path == "/api/fix":
                r = c.fix(body["uuid"], body["action"], body.get("param"))
            elif path == "/api/profile":
                r = c.set_profile(body["uuid"], body["profile"])
            elif path == "/api/profile/clear":
                r = c.clear_profile(virsh.check_uuid(body["uuid"]))
            elif path == "/api/knobs":
                r = c.set_knobs(body.get("knobs") or {})
            elif path == "/api/knobs/reset":
                r = c.reset_knobs()
            elif path == "/api/autopin":
                with c.lock:
                    c.cfg["auto_pin"] = bool(body.get("on"))
                    c.save()
                r = {"ok": True}
            elif path == "/api/restore":
                c.restore(body["uuid"], body["name"])
                r = {"ok": True}
            elif path == "/api/power":
                r = c.power(body["uuid"], body["action"])
            elif path == "/api/delete":
                r = c.delete_vm(body["uuid"], body.get("confirm"), bool(body.get("delete_disks")))
            elif path == "/api/isolation":
                r = c.set_isolation(body.get("enabled"), body.get("cpus"))
            elif path == "/api/fstrim":
                r = c.fstrim(body["uuid"])
            elif path == "/api/autostart":
                virsh.set_autostart(body["uuid"], bool(body.get("on")))
                r = {"ok": True}
            elif path == "/api/preview":
                r = c.preview(virsh.check_uuid(body["uuid"]), body["action"], body.get("param"))
            elif path == "/api/xml":
                r = c.save_xml(body["uuid"], body["xml"])
            elif path == "/api/pci":
                if body.get("remove"):
                    r = c.fix(body["uuid"], "pci_remove", {"addr": body["addr"]})
                else:
                    r = c.pci_add(virsh.check_uuid(body["uuid"]), body["addr"], bool(body.get("force")))
            elif path == "/api/sriov":
                r = c.set_sriov(body["vfs"])
            elif path == "/api/sriov/bind":
                r = c.sriov_bind(body["uuid"])
            elif path == "/api/usb":
                r = c.usb(virsh.check_uuid(body["uuid"]), body["vendor"], body["product"], bool(body.get("remove")))
            elif path == "/api/disk/add":
                r = c.disk_add(virsh.check_uuid(body["uuid"]), body["size_gib"])
            elif path == "/api/disk/grow":
                r = c.disk_grow(virsh.check_uuid(body["uuid"]), body["target"], body["size_gib"])
            elif path.startswith("/api/snapshot/"):
                r = c.snapshot(path.rsplit("/", 1)[1], body["uuid"], body)
            elif path == "/api/create/preview":
                r = c.create_preview(body.get("spec") or {})
            elif path == "/api/create":
                r = c.create_vm(body.get("spec") or {})
            elif path == "/api/clone":
                r = c.clone(virsh.check_uuid(body["uuid"]), body.get("title"), bool(body.get("keep_hostdev")),
                            (body.get("dest") or "").strip() or None)
            elif path == "/api/move":
                tg = body.get("targets")
                r = c.move(virsh.check_uuid(body["uuid"]), (body.get("dest") or "").strip(),
                           body.get("format") or "qcow2", [str(x) for x in tg] if isinstance(tg, list) and tg else None)
            elif path == "/api/export":
                r = c.export(virsh.check_uuid(body["uuid"]), body["dest"], bool(body.get("compress")))
            elif path == "/api/tasks/save":
                r = c.save_task(body["task"])
            elif path == "/api/tasks/delete":
                r = c.delete_task(body["id"])
            elif path == "/api/tasks/run":
                t = next((x for x in c.cfg["tasks"] if x["id"] == body["id"]), None)
                if t is None:
                    raise ValueError("任务不存在")
                r = c.run_task(t)
            elif path == "/api/boot":
                r = c.save_boot(body)
            elif path == "/api/rdp/open":
                if body.pop("page", None) != VERSION:  # a page left open since before an update still runs its old code
                    return self._send(409, {"error": "「虚拟机增强」已更新，请刷新这个页面（电脑按 F5）再连接", "stale": True})
                r = rdp.prepare(body, access_ok(self.headers, self.core.dev)[1])
                log.info("rdp login page used for %s", body.get("uuid"))
            elif path == "/api/moonlight-web":
                r = c.save_moonlight_web(body.get("url"))
            else:
                return self._send(404, {"error": "not found"})
            return self._send(200, r)
        except (ValueError, KeyError, virsh.VirshError, storage.StorageError, create.CreateError) as exc:
            log.warning("POST %s failed: %s", path, exc)
            return self._send(400, {"error": str(exc)})
        except Exception as exc:  # noqa
            log.exception("POST %s", path)
            return self._send(500, {"error": str(exc)})

    def _console(self, uuid):
        if (self.headers.get("Upgrade") or "").lower() != "websocket":
            return self._send(400, {"error": "需要 WebSocket"})
        key = self.headers.get("Sec-WebSocket-Key") or ""
        if not key:
            return self._send(400, {"error": "bad websocket key"})
        f = xmlopt.facts(virsh.dumpxml(uuid, inactive=True))
        sock = f["hw"]["graphics_socket"]
        if not sock:
            return self._send(400, {"error": "这台虚拟机没有 VNC 控制台"})
        if virsh.state(uuid) != "running":
            return self._send(400, {"error": "虚拟机没有运行"})
        wsproxy.check_socket(sock)
        self._upgrade(key, "binary")
        log.info("console open %s", uuid)
        try:
            wsproxy.bridge(self.connection, sock)
        except (OSError, ValueError) as exc:
            log.info("console closed %s: %s", uuid, exc)
        self.close_connection = True

    def _upgrade(self, key, protocol):
        self.send_response(101, "Switching Protocols")
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", wsproxy.accept_key(key))
        offered = self.headers.get("Sec-WebSocket-Protocol") or ""
        if protocol in [p.strip() for p in offered.split(",")]:
            self.send_header("Sec-WebSocket-Protocol", protocol)
        self.end_headers()
        self.wfile.flush()

    def _rdp(self, token):
        key = self.headers.get("Sec-WebSocket-Key") or ""
        if (self.headers.get("Upgrade") or "").lower() != "websocket" or not key:
            return self._send(400, {"error": "需要 WebSocket"})
        ticket = rdp.TICKETS.take(token, access_ok(self.headers, self.core.dev)[1])
        if ticket is None:
            return self._send(403, {"error": "连接凭证已失效，请重新连接"})
        self._upgrade(key, "guacamole")
        self.close_connection = True
        log.info("rdp open %s", ticket["uuid"])
        try:
            rdp.serve(self.connection, ticket)
            log.info("rdp closed %s", ticket["uuid"])
        except (OSError, ValueError) as exc:
            log.info("rdp closed %s: %s", ticket["uuid"], exc)

    def _static(self, rel):
        base = os.path.realpath(self.core.ui)
        full = os.path.realpath(os.path.join(base, rel))
        if not full.startswith(base + os.sep) or not os.path.isfile(full):
            return self._send(404, {"error": "not found"})
        ctype = {"html": "text/html; charset=utf-8", "png": "image/png",
                 "js": "text/javascript; charset=utf-8", "css": "text/css; charset=utf-8",
                 "svg": "image/svg+xml", "json": "application/json", "ico": "image/x-icon",
                 "woff2": "font/woff2", "ogg": "audio/ogg", "mp3": "audio/mpeg"}
        with open(full, "rb") as fh:
            data = fh.read()
        if rel == "rdp.html":
            data = data.replace(b"__VERSION__", VERSION.encode())
        return self._send(200, data, ctype.get(full.rsplit(".", 1)[-1], "application/octet-stream"))


def _tail(path, n):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return "".join(fh.readlines()[-n:])
    except OSError:
        return ""


class UnixServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


class TcpServer(socketserver.ThreadingMixIn, HTTPServer):
    daemon_threads = True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--ui", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "ui"))
    ap.add_argument("--sock")
    # 0600: only root (the fnOS gateway runs as root) may connect, so local accounts
    # cannot bypass the gateway and forge X-Trim-* identity headers. chmod also
    # clears the ACL mask on trimacl volumes.
    ap.add_argument("--sock-mode", default="0600")
    ap.add_argument("--tcp", help="host:port, for local development only")
    ap.add_argument("--prefix", default="/app/vmtune")
    ap.add_argument("--interval", type=int, default=10)
    ap.add_argument("--dev", action="store_true", help="skip gateway auth (development only)")
    a = ap.parse_args()

    os.makedirs(os.path.join(a.data, "logs"), exist_ok=True)
    logging.basicConfig(filename=os.path.join(a.data, "logs", "vmtune.log"), level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    core = Core(a.data, a.ui, dev=a.dev)

    def _bye(_sig, _frm):
        # app stopped / upgraded / uninstalled: give the NAS all its cores back
        try:
            core.release_isolation()
        finally:
            os._exit(0)
    signal.signal(signal.SIGTERM, _bye)
    signal.signal(signal.SIGINT, _bye)
    threading.Thread(target=loop, args=(core, a.interval), daemon=True).start()

    if a.sock:
        try:
            os.unlink(a.sock)
        except OSError:
            pass
        srv = UnixServer(a.sock, Handler)
        os.chmod(a.sock, int(a.sock_mode, 8))
    elif a.tcp:
        h, p = a.tcp.rsplit(":", 1)
        if h not in ("127.0.0.1", "localhost"):
            print("refusing non-loopback TCP", file=sys.stderr)
            sys.exit(2)
        srv = TcpServer((h, int(p)), Handler)
    else:
        print("need --sock or --tcp", file=sys.stderr)
        sys.exit(2)
    srv.core = core
    srv.prefix = a.prefix.rstrip("/")
    log.info("vmtune %s listening on %s", VERSION, a.sock or a.tcp)
    srv.serve_forever()


if __name__ == "__main__":
    main()
