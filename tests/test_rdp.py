# -*- coding: utf-8 -*-
import os
import socket
import struct
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app"))
from core import rdp  # noqa: E402


def client_frame(text, op=0x1, fin=True):
    data, mask = text.encode("utf-8"), b"\x01\x02\x03\x04"
    head = struct.pack("!B", (0x80 if fin else 0) | op)
    head += struct.pack("!B", 0x80 | len(data)) if len(data) < 126 else struct.pack("!BH", 0x80 | 126, len(data))
    return head + mask + bytes(c ^ mask[i % 4] for i, c in enumerate(data))


class ServerFrames(object):
    """Read server->client frames from a socket."""

    def __init__(self, sock):
        self.f = sock.makefile("rb")

    def next(self):
        b0, b1 = self.f.read(2)
        n = b1 & 0x7F
        if n == 126:
            n = struct.unpack("!H", self.f.read(2))[0]
        elif n == 127:
            n = struct.unpack("!Q", self.f.read(8))[0]
        return b0 & 0x0F, self.f.read(n).decode("utf-8")


class Protocol(unittest.TestCase):
    def test_encode(self):
        self.assertEqual(rdp.encode("select", "rdp"), "6.select,3.rdp;")
        self.assertEqual(rdp.encode("x", "中文", ""), "1.x,2.中文,0.;")
        self.assertEqual(rdp.decode("1.x,2.中文,0.;"), ["x", "中文", ""])

    def test_split_every_cut(self):
        items = [rdp.encode("name", "电脑;1,2.3"), rdp.encode("", "ping", "12"), rdp.encode("nop")]
        data = "".join(items).encode("utf-8")
        for cut in range(len(data) + 1):
            sp = rdp.Splitter()
            got = sp.feed(data[:cut]) + sp.feed(data[cut:])
            self.assertEqual(got, list(zip(items, ["name", "", "nop"])), cut)

    def test_split_bad(self):
        for bad in (b"hello world, no length", b"99999999999.x;", b"3.abcX", b"9999999999.a;"):
            with self.assertRaises(ValueError, msg=bad):
                rdp.Splitter().feed(bad)


class Ticket(unittest.TestCase):
    def test_once_owner_expiry(self):
        t = rdp.Tickets()
        a = t.add("u1", {"n": 1}, now=0)
        self.assertEqual(t.take(a, "u1", now=1), {"n": 1})
        self.assertIsNone(t.take(a, "u1", now=1))
        b = t.add("u1", {}, now=0)
        self.assertIsNone(t.take(b, "u2", now=1))
        c = t.add("u1", {}, now=0)
        self.assertIsNone(t.take(c, "u1", now=rdp.TICKET_TTL + 1))
        t.add("u1", {}, now=0)
        t.add("u1", {}, now=1000)
        self.assertEqual(len(t._items), 1)

    def test_params(self):
        p = rdp.rdp_params("10.0.0.5", "PC\\me", "x")
        self.assertEqual((p["domain"], p["username"]), ("PC", "me"))
        self.assertNotIn("resize-method", p)      # see rdp_params: resizing can crash guacd 1.6.0
        self.assertEqual(rdp._num("99999", 1, 100, 5), 100)
        self.assertEqual(rdp._num(None, 1, 100, 5), 5)

    def test_run_args(self):
        a = " ".join(rdp.run_args(True))
        self.assertIn("-b 127.0.0.1 -l 14822", a)
        for p in ("RootDirectory=" + rdp.GUACD_DIR, "CapabilityBoundingSet= ", "NoNewPrivileges=yes", "DynamicUser=yes"):
            self.assertIn(p, a)
        self.assertNotIn("--user", a)
        self.assertIn("--user", rdp.run_args(False))

    def test_ensure_guacd(self):
        calls, active = [], [3]

        def run(cmd):
            calls.append(cmd[0])
            return (active[0], "") if cmd[0] == "systemctl" else (0, "")
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.object(rdp, "_run", run), mock.patch.object(rdp, "GUACD_DIR", d):
                self.assertRaises(rdp.RdpError, rdp.ensure_guacd)      # package without the component
                os.makedirs(d + "/opt/guacamole/sbin")
                open(d + "/opt/guacamole/sbin/guacd", "w").close()
                rdp.ensure_guacd()
                self.assertEqual(calls[-1], "systemd-run")
                active[0] = 0
                rdp.ensure_guacd()
                self.assertEqual(calls[-1], "systemctl")               # already running: not started twice

class FakeGuacd(object):
    def __init__(self, script):
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(5)
        self.addr = self.srv.getsockname()
        self.error = None
        self.t = threading.Thread(target=self._run, args=(script,), daemon=True)
        self.t.start()

    def _run(self, script):
        try:
            script(self.srv)
        except Exception as exc:  # noqa
            self.error = exc

    @staticmethod
    def read_until(conn, name):
        sp, seen = rdp.Splitter(), []
        while True:
            for raw, _op in sp.feed(conn.recv(65536)):
                seen.append(rdp.decode(raw))
            if seen and seen[-1][0] == name:
                return seen


class Session(unittest.TestCase):
    def ticket(self):
        return {"uuid": "u", "params": rdp.rdp_params("10.0.0.5", "me", "pä;ss"), "width": 1280, "height": 720, "dpi": 96}

    def run_session(self, fake):
        a, b = socket.socketpair()
        a.settimeout(10)
        t = threading.Thread(target=rdp.serve, args=(b, self.ticket(), fake.addr), daemon=True)
        t.start()
        return a, ServerFrames(a), t

    def test_full(self):
        seen, forwarded = {}, []

        def script(srv):
            srv.accept()[0].close()          # guacd not ready yet: must be retried
            c = srv.accept()[0]
            FakeGuacd.read_until(c, "select")
            c.sendall(rdp.encode("args", "VERSION_1_5_0", "hostname", "port", "username", "password", "unknown").encode())
            for ins in FakeGuacd.read_until(c, "connect"):
                seen[ins[0]] = ins[1:]
            # ready and the first drawing instruction arrive together, the next one in two pieces
            c.sendall((rdp.encode("ready", "$id") + rdp.encode("size", "0", "1280", "720")).encode())
            name = rdp.encode("name", "电脑").encode("utf-8")
            c.sendall(name[:9])
            forwarded.append(rdp.Splitter().feed(c.recv(65536)))
            c.sendall(name[9:])
            c.close()

        fake = FakeGuacd(script)
        a, fr, t = self.run_session(fake)
        self.assertEqual(rdp.decode(fr.next()[1])[0], "")                  # tunnel id
        self.assertEqual(fr.next()[1], rdp.encode("size", "0", "1280", "720"))
        ping = rdp.encode("", "ping", "123")
        a.sendall(client_frame(ping))
        self.assertEqual(fr.next()[1], ping)                               # answered here
        mouse = rdp.encode("mouse", "1", "2", "0")
        a.sendall(client_frame(mouse[:6], fin=False) + client_frame(mouse[6:], op=0x0))
        self.assertEqual(fr.next()[1], rdp.encode("name", "电脑"))
        self.assertEqual(fr.next()[0], 0x8)
        t.join(5)
        self.assertFalse(t.is_alive())
        self.assertIsNone(fake.error)
        self.assertEqual(forwarded, [[(mouse, "mouse")]])                  # and the ping was not forwarded
        self.assertEqual(seen["connect"], ["VERSION_1_5_0", "10.0.0.5", "3389", "me", "pä;ss", ""])
        self.assertEqual(seen["size"], ["1280", "720", "96"])

    def test_guacd_disconnect_ends_session(self):
        hold = threading.Event()

        def script(srv):
            c = srv.accept()[0]
            FakeGuacd.read_until(c, "select")
            c.sendall(rdp.encode("args", "hostname").encode())
            FakeGuacd.read_until(c, "connect")
            c.sendall((rdp.encode("ready", "$id") + rdp.encode("nop")).encode())
            c.sendall(rdp.encode("disconnect").encode())
            hold.wait(10)                    # the TCP side stays open
        _a, fr, t = self.run_session(FakeGuacd(script))
        while fr.next()[0] != 0x8:
            pass
        t.join(3)
        hold.set()
        self.assertFalse(t.is_alive())

    def test_error_reaches_page(self):
        def script(srv):
            c = srv.accept()[0]
            FakeGuacd.read_until(c, "select")
            c.sendall(rdp.encode("error", "nope", "519").encode())
        a, fr, _t = self.run_session(FakeGuacd(script))
        fr.next()
        self.assertEqual(rdp.decode(fr.next()[1]), ["error", "nope", "519"])
        self.assertEqual(fr.next()[0], 0x8)


if __name__ == "__main__":
    unittest.main()
