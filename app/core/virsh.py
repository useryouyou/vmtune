# -*- coding: utf-8 -*-
"""Thin wrapper over the virsh CLI. Never uses a shell; every argument is a list item."""

import os
import re
import subprocess
import tempfile

from . import cpuset

VIRSH = os.environ.get("VMTUNE_VIRSH", "virsh")
URI = os.environ.get("VMTUNE_URI", "qemu:///system")
_UUID_RE = re.compile(r"^[0-9a-fA-F-]{36}$")


class VirshError(Exception):
    pass


def run(*args, timeout=30):
    cmd = [VIRSH, "-c", URI] + [str(a) for a in args]
    try:
        env = dict(os.environ, LANG="C", LC_ALL="C")
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        raise VirshError("virsh 超时：%s" % " ".join(args[:2]))
    if p.returncode != 0:
        raise VirshError((p.stderr or p.stdout or "virsh failed").strip())
    return p.stdout


def check_uuid(uuid):
    if not _UUID_RE.match(uuid or ""):
        raise VirshError("非法的虚拟机 UUID")
    return uuid


def list_domains():
    """[{uuid, name, state}] for every defined domain."""
    out = []
    for line in run("list", "--all", "--uuid").splitlines():
        u = line.strip()
        if not u:
            continue
        try:
            name = run("domname", u).strip()
            state = run("domstate", u).strip()
        except VirshError:
            continue
        out.append({"uuid": u, "name": name, "state": state})
    return out


def dumpxml(uuid, inactive=True):
    args = ["dumpxml", check_uuid(uuid)]
    if inactive:
        args += ["--inactive", "--security-info"]
    return run(*args)


def _schema_errors(xml_text):
    """Schema errors for a domain XML, with file names/line numbers stripped so
    two documents can be compared. None if the validator is missing."""
    fd, path = tempfile.mkstemp(prefix="vmtune-v-", suffix=".xml")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(xml_text)
        try:
            p = subprocess.run(["virt-xml-validate", path, "domain"], capture_output=True,
                               text=True, timeout=30, env=dict(os.environ, LANG="C", LC_ALL="C"))
        except (OSError, subprocess.TimeoutExpired):
            return None
        if p.returncode == 0:
            return set()
        out = set()
        for line in (p.stderr + p.stdout).splitlines():
            if "error" not in line.lower() or "fails to validate" in line:
                continue
            line = line.replace(path, "")
            out.add(re.sub(r"^:?\d+:\s*", "", line).strip())
        out.discard("")
        return out
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def define(xml_text, schema_text=None):
    """Define a domain after strict schema validation.

    schema_text is the same XML with fnOS-only extensions stripped
    (xmlopt.schema_view). It must validate cleanly; then the real XML, which
    still carries those extensions, is defined without --validate. libvirt
    parses and checks it fully either way. With no schema_text, or no
    virt-xml-validate on the system, plain `define --validate` is used.
    """
    if schema_text is not None:
        errs = _schema_errors(schema_text)
        if errs:
            raise VirshError("修改后的配置没有通过校验：" + "; ".join(sorted(errs)))
        validated = errs is not None
    else:
        validated = False
    fd, path = tempfile.mkstemp(prefix="vmtune-", suffix=".xml")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(xml_text)
        if validated:
            return run("define", path)
        return run("define", path, "--validate")
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def vcpupin_live(uuid):
    """{vcpu_index: [cpus]} currently in effect."""
    out = {}
    for line in run("vcpupin", check_uuid(uuid), "--live").splitlines():
        m = re.match(r"^\s*(\d+)\s+([\d,\-]+)\s*$", line)
        if m:
            out[int(m.group(1))] = cpuset.parse(m.group(2))
    return out


def emulatorpin_live(uuid):
    for line in run("emulatorpin", check_uuid(uuid), "--live").splitlines():
        m = re.match(r"^\s*\*:\s*([\d,\-]+)\s*$", line)
        if m:
            return cpuset.parse(m.group(1))
    return []


def iothreads_live(uuid):
    out = {}
    try:
        text = run("iothreadinfo", check_uuid(uuid), "--live")
    except VirshError:
        return out
    for line in text.splitlines():
        m = re.match(r"^\s*(\d+)\s+([\d,\-]+)\s*$", line)
        if m:
            out[int(m.group(1))] = cpuset.parse(m.group(2))
    return out


def vcpu_where(uuid):
    """{vcpu_index: host_cpu_now}"""
    out = {}
    cur = None
    for line in run("vcpuinfo", check_uuid(uuid)).splitlines():
        m = re.match(r"^VCPU:\s+(\d+)", line)
        if m:
            cur = int(m.group(1))
            continue
        m = re.match(r"^CPU:\s+(\d+)", line)
        if m and cur is not None:
            out[cur] = int(m.group(1))
    return out


def pin_vcpu(uuid, vcpu, cpus):
    run("vcpupin", check_uuid(uuid), int(vcpu), cpuset.fmt(cpus), "--live")


def pin_emulator(uuid, cpus):
    run("emulatorpin", check_uuid(uuid), cpuset.fmt(cpus), "--live")


def pin_iothread(uuid, tid, cpus):
    run("iothreadpin", check_uuid(uuid), int(tid), cpuset.fmt(cpus), "--live")


# ------------------------------------------------------------ lifecycle

POWER = {
    "start": ("start",),
    "shutdown": ("shutdown", "--mode", "agent,acpi"),
    "shutdown_acpi": ("shutdown", "--mode", "acpi"),
    "reboot": ("reboot", "--mode", "agent,acpi"),
    "destroy": ("destroy", "--graceful"),
    "force_off": ("destroy",),
    "reset": ("reset",),
    "suspend": ("suspend",),
    "resume": ("resume",),
}


def power(uuid, action):
    if action not in POWER:
        raise VirshError("未知的电源操作")
    cmd = POWER[action]
    return run(cmd[0], check_uuid(uuid), *cmd[1:], timeout=60)


def state(uuid):
    try:
        return run("domstate", check_uuid(uuid)).strip()
    except VirshError:
        return "unknown"


def undefine(uuid):
    """Remove the domain definition plus its UEFI vars and TPM state (disks are not touched)."""
    return run("undefine", check_uuid(uuid), "--nvram", "--tpm", "--managed-save",
               "--snapshots-metadata", "--checkpoints-metadata", timeout=60)


_EVENT_RE = re.compile(r"^event 'lifecycle' for domain '?(.+?)'?: (Started|Stopped)\b")


def parse_lifecycle(line):
    """(name, 'Started'|'Stopped') from a `virsh event --event lifecycle` line, else None."""
    m = _EVENT_RE.match((line or "").strip())
    return (m.group(1), m.group(2)) if m else None


def parse_started(line):
    ev = parse_lifecycle(line)
    return ev[0] if ev and ev[1] == "Started" else None


def watch_starts(on_start, on_stop=None):
    """Block: call on_start(name) / on_stop(name) on domain start / stop. Returns when virsh exits."""
    cmd = [VIRSH, "-c", URI, "event", "--event", "lifecycle", "--loop"]
    env = dict(os.environ, LANG="C", LC_ALL="C")
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, env=env)
    try:
        for line in p.stdout:
            ev = parse_lifecycle(line)
            if ev and ev[1] == "Started":
                on_start(ev[0])
            elif ev and on_stop:
                on_stop(ev[0])
    finally:
        p.kill()
        p.wait()


def set_autostart(uuid, on):
    args = ["autostart", check_uuid(uuid)]
    if not on:
        args.append("--disable")
    return run(*args)


def autostart(uuid):
    for line in run("dominfo", check_uuid(uuid)).splitlines():
        if line.lower().startswith("autostart:"):
            return line.split(":", 1)[1].strip() == "enable"
    return False


def domstats():
    """{uuid: {key: value}} from `domstats --raw` for every running domain."""
    text = run("domstats", "--raw", "--state", "--cpu-total", "--balloon", "--vcpu",
               "--interface", "--block", "--list-running", timeout=20)
    out, cur = {}, None
    name_to_uuid = {}
    for line in text.splitlines():
        m = re.match(r"^Domain: '(.+)'$", line.strip())
        if m:
            cur = {}
            out[m.group(1)] = cur
            continue
        if cur is None or "=" not in line:
            continue
        k, v = line.strip().split("=", 1)
        try:
            cur[k] = int(v)
        except ValueError:
            try:
                cur[k] = float(v)
            except ValueError:
                cur[k] = v
    for name in out:
        try:
            name_to_uuid[name] = run("domuuid", name).strip()
        except VirshError:
            pass
    return {name_to_uuid[n]: s for n, s in out.items() if n in name_to_uuid}


def agent_info(uuid):
    """Guest agent: hostname, OS, IPs, filesystems. {} if the agent is absent."""
    uuid = check_uuid(uuid)
    info = {}
    try:
        text = run("guestinfo", uuid, "--os", "--hostname", "--filesystem", "--timezone", timeout=8)
        for line in text.splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                info[k.strip()] = v.strip()
    except VirshError as exc:
        return {"error": str(exc).splitlines()[0]}
    ips = []
    try:
        for line in run("domifaddr", uuid, "--source", "agent", timeout=8).splitlines()[2:]:
            parts = line.split()
            if len(parts) >= 4 and parts[0] != "lo":
                ips.append({"if": parts[0], "mac": parts[1], "addr": parts[3]})
            elif len(parts) == 3 and ips:
                ips.append({"if": ips[-1]["if"], "mac": "", "addr": parts[2]})
    except VirshError:
        pass
    fs = []
    i = 0
    while "fs.%d.mountpoint" % i in info:
        fs.append({"mount": info.get("fs.%d.mountpoint" % i), "type": info.get("fs.%d.fstype" % i),
                   "total": int(info.get("fs.%d.total-bytes" % i, 0) or 0),
                   "used": int(info.get("fs.%d.used-bytes" % i, 0) or 0)})
        i += 1
    return {"hostname": info.get("hostname", ""),
            "os": info.get("os.pretty-name") or info.get("os.name", ""),
            "kernel": info.get("os.kernel-release", ""),
            "timezone": info.get("timezone.name", ""),
            "ips": [x for x in ips if not x["addr"].startswith(("127.", "::1", "fe80"))],
            "fs": fs}


def attach_xml(uuid, xml_text, live, config=True, detach=False):
    fd, path = tempfile.mkstemp(prefix="vmtune-dev-", suffix=".xml")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(xml_text)
        args = ["detach-device" if detach else "attach-device", check_uuid(uuid), path]
        if config:
            args.append("--config")
        if live:
            args.append("--live")
        return run(*args, timeout=60)
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def blockresize(uuid, target, size_bytes):
    return run("blockresize", check_uuid(uuid), target, "%dB" % int(size_bytes), timeout=60)


def eject(uuid, target, live):
    if not re.match(r"^[a-z]{2,3}[a-z0-9]{0,3}$", target or ""):
        raise VirshError("非法的设备名")
    args = ["change-media", check_uuid(uuid), target, "--eject", "--config"]
    if live:
        args.append("--live")
    return run(*args)
