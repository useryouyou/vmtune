# -*- coding: utf-8 -*-
"""Run on the NAS: apply the disk and memreclaim fixes to every real VM's XML in
memory (read-only dump; nothing is defined) and strictly schema-validate the result."""
import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
from core import xmlopt  # noqa: E402

V = ["virsh", "-r", "-c", "qemu:///system"]
bad = 0
for u in subprocess.run(V + ["list", "--all", "--uuid"], capture_output=True, text=True).stdout.split():
    xml = subprocess.run(V + ["dumpxml", "--inactive", u], capture_output=True, text=True).stdout
    title = xmlopt.facts(xml)["title"]
    for action in ("disk", "memreclaim"):
        try:
            new = xmlopt.apply(xml, action)
        except ValueError as exc:
            print("%-14s %-10s skipped: %s" % (title, action, exc))
            continue
        fd, path = tempfile.mkstemp(suffix=".xml")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(xmlopt.schema_view(new))
        p = subprocess.run(["virt-xml-validate", path, "domain"], capture_output=True, text=True)
        os.unlink(path)
        ok = p.returncode == 0
        bad += not ok
        print("%-14s %-10s %s" % (title, action, "valid" if ok else "INVALID " + (p.stderr or p.stdout).strip()[:200]))
    print("%-14s issues now: %s" % (title, [i["id"] for i in xmlopt.check(xml)]))
sys.exit(1 if bad else 0)
