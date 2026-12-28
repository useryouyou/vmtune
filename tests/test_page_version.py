"""An open remote-desktop page from before an update must not keep running its old code."""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request

APP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app")
sys.path.insert(0, APP)
import server  # noqa: E402


class PageVersion(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        cls.base = "http://127.0.0.1:%d" % port
        cls.p = subprocess.Popen(
            [sys.executable, "-B", os.path.join(APP, "server.py"), "--data", tempfile.mkdtemp(), "--tcp", "127.0.0.1:%d" % port, "--dev"],
            env=dict(os.environ, VMTUNE_VIRSH="/bin/true"), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(60):
            try:
                urllib.request.urlopen(cls.base + "/api/version", timeout=2).read()
                return
            except OSError:
                time.sleep(0.2)
        cls.p.kill()
        raise RuntimeError("server did not start")

    @classmethod
    def tearDownClass(cls):
        cls.p.terminate()
        cls.p.wait(10)

    def post(self, body):
        r = urllib.request.Request(self.base + "/api/rdp/open", json.dumps(body).encode(),
                                   {"Content-Type": "application/json", "X-Vmtune": "1"})
        try:
            with urllib.request.urlopen(r, timeout=15) as x:
                return x.status, json.load(x)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)

    def test_page_carries_the_version(self):
        h = urllib.request.urlopen(self.base + "/rdp.html", timeout=5).read().decode()
        self.assertIn('const PAGE="%s"' % server.VERSION, h)
        self.assertNotIn("__VERSION__", h)

    def test_mouse_opens_the_toolbar_only_when_chosen(self):
        h = urllib.request.urlopen(self.base + "/rdp.html", timeout=5).read().decode()
        self.assertIn('hover=pref("bar","click")==="hover"', h)  # off unless the user picks it
        self.assertEqual(h.count('addEventListener("mousemove"'), 1)
        self.assertIn("if(!hover||!isFull()", h)

    def test_old_pages_are_told_to_refresh(self):
        for page in ({}, {"page": "1.2.0"}):
            code, j = self.post(dict({"uuid": "x", "user": "u", "password": "p"}, **page))
            self.assertEqual((code, j["stale"]), (409, True))
            self.assertIn("刷新", j["error"])

    def test_current_page_gets_past_the_check(self):
        code, j = self.post({"uuid": "x", "user": "u", "password": "p", "page": server.VERSION})
        self.assertEqual(code, 400)
        self.assertNotIn("stale", j)


if __name__ == "__main__":
    unittest.main()