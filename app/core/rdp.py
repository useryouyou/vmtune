# -*- coding: utf-8 -*-
"""Built-in web RDP: browser <-WebSocket-> here <-TCP-> guacd <-RDP-> virtual machine.

guacd (Apache Guacamole) comes with the app as a small file tree. systemd runs it unprivileged,
locked into that tree, on loopback only, from the first time somebody connects. The page POSTs the Windows login once and gets a
single-use ticket for the WebSocket, so the password is never in a URL, a log or a file.
"""

import codecs
import os
import re
import secrets
import select
import socket
import subprocess
import threading
import time

from . import streaming, virsh, wsproxy

UNIT = "vmtune-guacd.service"
GUACD_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "guacd")
ADDR = ("127.0.0.1", 14822)
RDP_PORT = 3389
TICKET_TTL = 30
MAX_INSTRUCTION = 8 * 1024 * 1024
AUDIO = ("audio/L8", "audio/L16")
IMAGES = ("image/png", "image/jpeg", "image/webp")


class RdpError(ValueError):
    """status: a Guacamole status code, understood by the page."""

    def __init__(self, message, status=512):
        ValueError.__init__(self, message)
        self.status = status


# ------------------------------------------------------------- protocol
def encode(*elements):
    return ",".join("%d.%s" % (len(e), e) for e in map(str, elements)) + ";"


class Splitter(object):
    """Cut a byte stream into complete instructions: [(raw text, opcode)].

    Element lengths count characters, not bytes, so the stream is decoded first."""

    def __init__(self):
        self._dec = codecs.getincrementaldecoder("utf-8")()
        self._buf = ""

    def feed(self, data):
        self._buf += self._dec.decode(data)
        buf, start, out = self._buf, 0, []
        while start < len(buf):
            pos, opcode = start, None
            while True:
                dot = buf.find(".", pos, pos + 12)
                if dot < 0:
                    if len(buf) - pos >= 12:
                        raise ValueError("bad instruction")
                    pos = -1
                    break
                n = int(buf[pos:dot])
                if n < 0 or n > MAX_INSTRUCTION:
                    raise ValueError("instruction too large")
                end = dot + 1 + n
                if end >= len(buf):
                    pos = -1
                    break
                if opcode is None:
                    opcode = buf[dot + 1:end]
                pos = end + 1
                if buf[end] == ";":
                    break
                if buf[end] != ",":
                    raise ValueError("bad instruction")
            if pos < 0:
                break
            out.append((buf[start:pos], opcode))
            start = pos
        self._buf = buf[start:]
        return out


def decode(raw):
    """Elements of one complete instruction."""
    out, pos = [], 0
    while pos < len(raw):
        dot = raw.index(".", pos)
        end = dot + 1 + int(raw[pos:dot])
        out.append(raw[dot + 1:end])
        pos = end + 1
    return out


def handshake(up, params, width, height, dpi, timeout=20):
    """Log in to guacd. Returns (connection id, splitter, instructions that came right after)."""
    up.settimeout(timeout)
    sp = Splitter()
    pending = []

    def expect(name):
        while True:
            while pending:
                raw, op = pending.pop(0)
                if op == name:
                    return decode(raw)[1:]
                if op == "error":
                    e = decode(raw)
                    raise RdpError(e[1] if len(e) > 1 else "guacd error", int(e[2]) if len(e) > 2 else 512)
            data = up.recv(65536)
            if not data:
                raise ConnectionError("guacd closed the connection")
            pending.extend(sp.feed(data))

    up.sendall(encode("select", "rdp").encode("utf-8"))
    names = expect("args")
    values = [n if n.startswith("VERSION_") else str(params.get(n, "")) for n in names]
    up.sendall((encode("size", width, height, dpi) + encode("audio", *AUDIO) + encode("video") +
                encode("image", *IMAGES) + encode("timezone", "Asia/Shanghai") +
                encode("connect", *values)).encode("utf-8"))
    cid = expect("ready")[0]
    up.settimeout(None)
    return cid, sp, pending


# ------------------------------------------------------------- guacd service
def run_args(root):
    """Transient systemd unit: guacd sees only its own small file tree and has no privileges."""
    props = ["RootDirectory=" + GUACD_DIR, "ProtectSystem=strict", "PrivateDevices=yes",
             "TemporaryFileSystem=/data:size=64m,mode=1777",
             "NoNewPrivileges=yes", "CapabilityBoundingSet=", "UMask=0077", "LimitCORE=0",
             "ProtectProc=invisible", "ProtectKernelTunables=yes", "ProtectKernelModules=yes",
             "ProtectKernelLogs=yes", "ProtectControlGroups=yes", "ProtectClock=yes", "ProtectHostname=yes",
             "RestrictNamespaces=yes", "RestrictRealtime=yes", "RestrictSUIDSGID=yes", "LockPersonality=yes",
             "RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX", "MemoryDenyWriteExecute=yes",
             "SystemCallArchitectures=native", "SystemCallFilter=@system-service", "SystemCallErrorNumber=EPERM",
             "MemoryMax=1G", "TasksMax=256", "TimeoutStopSec=3"]
    props.append("DynamicUser=yes" if root else "PrivateUsers=yes")
    cmd = ["systemd-run", "--quiet", "--collect", "--service-type=exec", "--unit", UNIT] + ([] if root else ["--user"])
    for p in props:
        cmd += ["-p", p]
    return cmd + ["-E", "HOME=/data", "-E", "LC_ALL=C.UTF-8",
                  "/opt/guacamole/sbin/guacd", "-f", "-b", ADDR[0], "-l", str(ADDR[1]), "-L", "info"]


def _run(cmd):
    try:
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=20)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RdpError("连接组件启动失败：%s" % exc)
    return p.returncode, p.stdout.decode("utf-8", "replace").strip()


_guacd_lock = threading.Lock()


def ensure_guacd():
    root = os.geteuid() == 0
    with _guacd_lock:
        if _run(["systemctl"] + ([] if root else ["--user"]) + ["is-active", "--quiet", UNIT])[0] == 0:
            return
        if not os.path.isfile(GUACD_DIR + "/opt/guacamole/sbin/guacd"):
            raise RdpError("安装包里缺少远程桌面组件，请重新安装虚拟机增强")
        rc, out = _run(run_args(root))
        if rc:
            raise RdpError("连接组件启动失败：" + out[-200:])

def open_guacd(params, width, height, dpi, addr=None, tries=20):
    """Connect and log in. guacd may still be starting, so retry early failures."""
    last = None
    for _ in range(tries):
        up = None
        try:
            up = socket.create_connection(addr or ADDR, timeout=3)
            up.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            return (up,) + handshake(up, params, width, height, dpi)
        except RdpError:
            up.close()
            raise
        except OSError as exc:
            last = exc
            if up is not None:
                up.close()
            time.sleep(0.3)
    raise RdpError("连不上连接组件：%s" % last)


# ------------------------------------------------------------- tickets
def rdp_params(ip, user, password):
    domain = ""
    if "\\" in user:
        domain, user = user.split("\\", 1)
    return {"hostname": ip, "port": RDP_PORT, "username": user, "password": password, "domain": domain,
            # no resize-method: guacd 1.6.0 can abort in guac_rdp_gdi_desktop_resize() when the desktop
            # changes size during login, so the page picks a size once and only scales afterwards
            "security": "any", "ignore-cert": "true",
            "enable-font-smoothing": "true", "enable-wallpaper": "true", "enable-theming": "true",
            "client-name": "vmtune", "timezone": "Asia/Shanghai"}


def _num(v, lo, hi, default):
    try:
        return max(lo, min(int(float(v)), hi))
    except (TypeError, ValueError):
        return default


class Tickets(object):
    def __init__(self):
        self._items = {}
        self._lock = threading.Lock()

    def add(self, who, data, now=None):
        now = time.time() if now is None else now
        token = secrets.token_urlsafe(32)
        with self._lock:
            self._items = {k: v for k, v in self._items.items() if v[0] > now}
            self._items[token] = (now + TICKET_TTL, who, data)
        return token

    def take(self, token, who, now=None):
        """The ticket's data, once; None if unknown, expired or issued to somebody else."""
        now = time.time() if now is None else now
        with self._lock:
            item = self._items.pop(token, None)
        if not item or item[0] <= now or item[1] != who:
            return None
        return item[2]


TICKETS = Tickets()


def find_ip(uuid):
    ips = streaming.vm_ips(uuid)["ips"]
    if not ips:
        raise RdpError("没找到虚拟机的 IP。等它启动完，或让它先访问一下 NAS 再试")
    for ip in ips:
        if streaming._open(ip, RDP_PORT, 1.5):
            return ip
    raise RdpError("虚拟机没有开启远程桌面，或防火墙没有放行 NAS（端口 3389）")


def prepare(body, who):
    """Check the request, start guacd and hand out a ticket."""
    uuid = virsh.check_uuid(body.get("uuid"))
    user, password = str(body.get("user") or "").strip(), str(body.get("password") or "")
    if not user or len(user) > 256 or len(password) > 512 or re.search(r"[\x00-\x1f]", user + password):
        raise RdpError("请填写 Windows 用户名和密码")
    if not password:
        raise RdpError("请填写密码。Windows 默认不允许空密码的账户远程登录")
    if virsh.state(uuid) != "running":
        raise RdpError("虚拟机没有运行")
    ip = find_ip(uuid)
    ensure_guacd()
    return {"token": TICKETS.add(who, {
        "uuid": uuid, "params": rdp_params(ip, user, password),
        "width": _num(body.get("width"), 640, 7680, 1280), "height": _num(body.get("height"), 480, 4320, 720),
        "dpi": _num(body.get("dpi"), 96, 384, 96)}), "ip": ip}


# ------------------------------------------------------------- WebSocket side
def bridge(conn, up, splitter, pending):
    """conn: upgraded client socket. Whole instructions per text frame, as the page expects."""
    reader, client = wsproxy.FrameReader(), Splitter()
    conn.setblocking(True)
    if pending:
        conn.sendall(wsproxy.frame("".join(r for r, _ in pending).encode("utf-8"), 0x1))
    while True:
        r, _, _ = select.select([conn, up], [], [], 60)
        if up in r:
            data = up.recv(262144)
            if not data:
                return
            got = splitter.feed(data)
            if got:
                conn.sendall(wsproxy.frame("".join(raw for raw, _op in got).encode("utf-8"), 0x1))
            if any(op == "disconnect" for _raw, op in got):
                return   # guacd can keep the TCP side open after it has finished
        if conn in r:
            data = conn.recv(65536)
            if not data:
                return
            for op, payload in reader.feed(data):
                if op == 0x8:
                    return
                if op == 0x9:
                    conn.sendall(wsproxy.frame(payload, 0xA))
                elif op in (0x0, 0x1, 0x2):
                    fwd = []
                    for raw, code in client.feed(payload):
                        if code == "":        # tunnel-internal keep-alive: answer it, not for guacd
                            conn.sendall(wsproxy.frame(raw.encode("utf-8"), 0x1))
                        else:
                            fwd.append(raw)
                    if fwd:
                        up.sendall("".join(fwd).encode("utf-8"))


def serve(conn, ticket, addr=None):
    """Run one session on an upgraded socket; problems reach the page as an error instruction."""
    up = None
    # the tunnel counts as open once it has an id
    conn.sendall(wsproxy.frame(encode("", secrets.token_hex(16)).encode("utf-8"), 0x1))
    try:
        up, _cid, sp, pending = open_guacd(ticket["params"], ticket["width"], ticket["height"], ticket["dpi"], addr)
        ticket["params"] = None
        bridge(conn, up, sp, pending)
    except RdpError as exc:
        conn.sendall(wsproxy.frame(encode("error", str(exc), exc.status).encode("utf-8"), 0x1))
    finally:
        if up is not None:
            up.close()
        try:
            conn.sendall(wsproxy.frame(b"", 0x8))
        except OSError:
            pass
