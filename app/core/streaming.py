"""Find a VM's IP addresses and which remote-desktop services answer on them.

VNC only sees QEMU's emulated display, so for VMs with a passed-through GPU the
console page points people at Sunshine / RustDesk / RDP instead."""
import ipaddress
import re
import socket
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

from . import virsh

# name -> (port, label); a TCP connect is enough to tell whether something listens
SERVICES = {
    "sunshine": (47989, "Sunshine（Moonlight 串流）"),
    "sunshine_web": (47990, "Sunshine 管理页"),
    "rustdesk": (21118, "RustDesk 直连"),
    "rdp": (3389, "远程桌面 RDP"),
}
def check_url(text):
    """A plain http(s) address for a link button, or "" to clear it. Raises ValueError."""
    text = str(text or "").strip()
    if not text:
        return ""
    if len(text) > 300 or re.search(r"[\s<>\"'\\]", text):
        raise ValueError("地址里有不允许的字符，或者太长")
    try:
        u = urlsplit(text)
        host, _port = u.hostname, u.port
    except ValueError:
        raise ValueError("地址格式不对")
    if u.scheme not in ("http", "https") or not host:
        raise ValueError("地址要以 http:// 或 https:// 开头")
    if u.username is not None or u.password is not None:
        raise ValueError("地址里不要带用户名或密码")
    return text


# interface names may contain spaces ("Ethernet 2"), so match from the MAC onwards
_ADDR_RE = re.compile(r"([0-9a-f]{2}(?::[0-9a-f]{2}){5})\s+ipv4\s+([0-9.]+)/\d+")


def parse_domifaddr(text):
    """[(mac, ip)] from `virsh domifaddr` output (IPv4 only, no loopback / link-local)."""
    out = []
    for mac, ip in _ADDR_RE.findall(text):
        a = ipaddress.ip_address(ip)
        if a.is_loopback or a.is_link_local:
            continue
        out.append((mac, ip))
    return out


_MAC_RE = re.compile(r"\b([0-9a-f]{2}(?::[0-9a-f]{2}){5})\b")


def parse_proc_arp(text, macs):
    """IPs from /proc/net/arp whose MAC is one of macs (complete entries only)."""
    out = []
    for line in text.splitlines()[1:]:
        f = line.split()
        if len(f) >= 4 and f[3].lower() in macs and f[2] != "0x0":
            out.append(f[0])
    return out


def vm_ips(uuid):
    """IPv4 addresses of the VM: guest agent, then libvirt's ARP lookup, then the NAS's own ARP
    table (libvirt finds nothing there for VMs on an OVS bridge)."""
    uuid = virsh.check_uuid(uuid)
    for source in ("agent", "arp"):
        try:
            found = parse_domifaddr(virsh.run("domifaddr", uuid, "--source", source, timeout=8))
        except virsh.VirshError:
            continue
        if found:
            return {"source": source, "ips": sorted({ip for _mac, ip in found})}
    try:
        macs = set(_MAC_RE.findall(virsh.run("domiflist", uuid, timeout=8).lower()))
        with open("/proc/net/arp") as f:
            ips = parse_proc_arp(f.read(), macs)
        if ips:
            return {"source": "arp", "ips": sorted(set(ips))}
    except (virsh.VirshError, OSError):
        pass
    return {"source": None, "ips": []}


_IP_CACHE = {}   # uuid -> (time, info); the list page refreshes every few seconds


def cached_ips(uuid, ttl=60, now=None):
    """vm_ips with a short cache, so the state endpoint stays cheap."""
    import time
    now = time.time() if now is None else now
    hit = _IP_CACHE.get(uuid)
    if hit and now - hit[0] < (ttl if hit[1]["ips"] else ttl / 4):
        return hit[1]
    info = vm_ips(uuid)
    _IP_CACHE[uuid] = (now, info)
    return info


def _open(ip, port, timeout=0.6):
    try:
        with socket.create_connection((ip, port), timeout=timeout):
            return True
    except OSError:
        return False


def probe(uuid):
    info = vm_ips(uuid)
    jobs = [(ip, k, port) for ip in info["ips"] for k, (port, _l) in SERVICES.items()]
    with ThreadPoolExecutor(max_workers=8) as ex:
        res = list(ex.map(lambda j: _open(j[0], j[2]), jobs))
    services = {}
    for (ip, k, _p), ok in zip(jobs, res):
        if ok and k not in services:
            services[k] = ip
    info["services"] = services
    info["labels"] = {k: v[1] for k, v in SERVICES.items()}
    return info
