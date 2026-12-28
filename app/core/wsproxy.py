# -*- coding: utf-8 -*-
"""Minimal RFC 6455 WebSocket <-> Unix socket bridge, for the VNC console.

fnOS gives every VM a VNC server on /var/run/vms/<name>.vnc.sock. The browser
console (noVNC) speaks WebSocket; we upgrade the HTTP request in place and
pump bytes both ways. Binary frames only; no extensions.
"""

import base64
import hashlib
import os
import select
import socket
import struct

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
ALLOWED_DIRS = ("/var/run/vms/", "/run/vms/")


def accept_key(key):
    return base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()


def frame(payload, opcode=0x2):
    n = len(payload)
    if n < 126:
        head = struct.pack("!BB", 0x80 | opcode, n)
    elif n < 65536:
        head = struct.pack("!BBH", 0x80 | opcode, 126, n)
    else:
        head = struct.pack("!BBQ", 0x80 | opcode, 127, n)
    return head + payload


class FrameReader(object):
    """Incremental parser for client->server (masked) frames."""

    def __init__(self):
        self.buf = b""

    def feed(self, data):
        self.buf += data
        out = []
        while True:
            b = self.buf
            if len(b) < 2:
                break
            op = b[0] & 0x0F
            masked = b[1] & 0x80
            n = b[1] & 0x7F
            i = 2
            if n == 126:
                if len(b) < 4:
                    break
                n = struct.unpack("!H", b[2:4])[0]
                i = 4
            elif n == 127:
                if len(b) < 10:
                    break
                n = struct.unpack("!Q", b[2:10])[0]
                i = 10
            if n > 16 * 1024 * 1024:
                raise ValueError("frame too large")
            mask = b""
            if masked:
                if len(b) < i + 4:
                    break
                mask = b[i:i + 4]
                i += 4
            if len(b) < i + n:
                break
            data = b[i:i + n]
            if masked:
                data = bytes(c ^ mask[k % 4] for k, c in enumerate(data))
            self.buf = b[i + n:]
            out.append((op, data))
        return out


def check_socket(path):
    real = os.path.realpath(path or "")
    if not real.startswith(ALLOWED_DIRS) or not real.endswith(".vnc.sock"):
        raise ValueError("非法的控制台路径")
    return real


def bridge(conn, sock_path):
    """conn: the client socket (already upgraded). Blocks until either side closes."""
    up = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    up.connect(check_socket(sock_path))
    reader = FrameReader()
    conn.setblocking(True)
    try:
        while True:
            r, _, _ = select.select([conn, up], [], [], 60)
            if not r:
                conn.sendall(frame(b"", 0x9))  # ping keeps proxies from timing out
                continue
            if up in r:
                data = up.recv(65536)
                if not data:
                    break
                conn.sendall(frame(data))
            if conn in r:
                data = conn.recv(65536)
                if not data:
                    break
                for op, payload in reader.feed(data):
                    if op == 0x8:
                        conn.sendall(frame(b"", 0x8))
                        return
                    if op == 0x9:
                        conn.sendall(frame(payload, 0xA))
                    elif op in (0x0, 0x1, 0x2):
                        up.sendall(payload)
    finally:
        try:
            up.close()
        except OSError:
            pass
