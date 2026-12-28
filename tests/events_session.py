# -*- coding: utf-8 -*-
"""Run on the NAS as a normal user: start a tiny diskless TCG domain in this
user's own qemu:///session libvirt and check that virsh.watch_starts reports it."""
import os
import subprocess
import sys
import tempfile
import threading
import time

os.environ["VMTUNE_URI"] = "qemu:///session"
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
from core import virsh  # noqa: E402

NAME, UUID = "vmtevt", "11111111-2222-3333-4444-666666666666"
XML = """<domain type="qemu"><name>%s</name><uuid>%s</uuid><memory unit="MiB">64</memory><vcpu>1</vcpu>
<os><type arch="x86_64" machine="q35">hvm</type></os><devices><graphics type="vnc" autoport="yes"/></devices></domain>""" % (NAME, UUID)

seen = []
threading.Thread(target=virsh.watch_starts, args=(seen.append,), daemon=True).start()
time.sleep(1.5)
fd, path = tempfile.mkstemp(suffix=".xml")
with os.fdopen(fd, "w") as fh:
    fh.write(XML)
try:
    virsh.run("define", path)
    virsh.run("start", NAME)
    for _ in range(20):
        if seen:
            break
        time.sleep(0.25)
finally:
    os.unlink(path)
    subprocess.run(["virsh", "-c", "qemu:///session", "destroy", NAME], capture_output=True)
    subprocess.run(["virsh", "-c", "qemu:///session", "undefine", NAME], capture_output=True)
print("started events:", seen)
sys.exit(0 if seen == [NAME] else 1)
