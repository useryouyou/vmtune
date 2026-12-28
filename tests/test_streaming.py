import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
from core import streaming  # noqa: E402

AGENT = """ Name       MAC address          Protocol     Address
-------------------------------------------------------------------------------
 lo         00:00:00:00:00:00    ipv4         127.0.0.1/8
 -          -                    ipv6         ::1/128
 Ethernet   52:54:00:11:22:33    ipv4         169.254.10.2/16
 Ethernet 2 52:54:00:aa:bb:cc    ipv4         10.0.0.150/24
 -          -                    ipv6         fe80::1/64
"""
ARP = """ Name       MAC address          Protocol     Address
-------------------------------------------------------------------------------
 vnet3      52:54:00:aa:bb:cc    ipv4         10.0.0.150/0
"""


class Parse(unittest.TestCase):
    def test_agent_skips_loopback_and_link_local(self):
        # loopback and 169.254 dropped; "Ethernet 2" (name with a space) still parsed
        self.assertEqual(streaming.parse_domifaddr(AGENT), [("52:54:00:aa:bb:cc", "10.0.0.150")])

    def test_arp(self):
        self.assertEqual(streaming.parse_domifaddr(ARP), [("52:54:00:aa:bb:cc", "10.0.0.150")])

    def test_proc_arp(self):
        text = ("IP address       HW type     Flags       HW address            Mask     Device\n"
                "10.0.0.88     0x1         0x2         52:54:00:00:00:01     *        eth0-ovs\n"
                "10.0.0.236    0x1         0x0         00:00:00:00:00:00     *        eth0-ovs\n"
                "10.0.0.34     0x1         0x2         52:54:00:00:00:02     *        eth0-ovs\n")
        self.assertEqual(streaming.parse_proc_arp(text, {"52:54:00:00:00:01"}), ["10.0.0.88"])

    def test_empty(self):
        self.assertEqual(streaming.parse_domifaddr(""), [])


class Cache(unittest.TestCase):
    def test_cached_ips(self):
        calls = []
        orig = streaming.vm_ips
        streaming.vm_ips = lambda u: calls.append(u) or {"source": "arp", "ips": ["10.0.0.5"] if len(calls) > 1 else []}
        streaming._IP_CACHE.clear()
        try:
            streaming.cached_ips("u", now=0)            # empty result: short ttl (15 s)
            streaming.cached_ips("u", now=10)
            self.assertEqual(len(calls), 1)
            self.assertEqual(streaming.cached_ips("u", now=20)["ips"], ["10.0.0.5"])
            streaming.cached_ips("u", now=70)           # found: full ttl (60 s)
            self.assertEqual(len(calls), 2)
            streaming.cached_ips("u", now=81)
            self.assertEqual(len(calls), 3)
        finally:
            streaming.vm_ips = orig
            streaming._IP_CACHE.clear()


class Links(unittest.TestCase):
    def test_check_url(self):
        for good in ("https://moonlight.example.com", "http://10.0.0.2:8080/", "https://a.b/x?y=1"):
            self.assertEqual(streaming.check_url("  %s " % good), good)
        self.assertEqual(streaming.check_url(""), "")
        self.assertEqual(streaming.check_url(None), "")
        for bad in ("javascript:alert(1)", "moonlight.example.com", "https://", "https://u:p@h/", "http://h:99999/",
                    'https://h/"onclick=x', "https://h/<b>", "https://h/a b", "ftp://h/", "https://h/" + "a" * 300):
            with self.assertRaises(ValueError, msg=bad):
                streaming.check_url(bad)


if __name__ == "__main__":
    unittest.main()
