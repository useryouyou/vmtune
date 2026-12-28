# -*- coding: utf-8 -*-
"""NAS, normal user: how many PCIe root ports stay free after libvirt places the devices."""
import os
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
from core import create  # noqa: E402

V = ["virsh", "-c", "qemu:///session"]
for preset in ("win11", "linux"):
    s = create.validate({"title": "ports", "preset": preset, "pool": "/vol1/vm/pool", "bridge": "eth0-ovs",
                         "iso": "/vol3/1000/a.iso", "driver_iso": "/vol3/1000/b.iso"}, 14, {"eth0-ovs"}, lambda p, d: p)
    x = create.build_xml(s, "vmtports", "11111111-2222-3333-4444-555555555599", "/vol1/vm/pool/x.qcow2", "qcow2")
    x = x.replace('<domain type="kvm">', '<domain type="qemu">').replace('mode="host-passthrough"', 'mode="maximum"')
    fd, path = tempfile.mkstemp(suffix=".xml")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(x)
    subprocess.run(V + ["define", path], capture_output=True, check=True)
    os.unlink(path)
    back = subprocess.run(V + ["dumpxml", "vmtports"], capture_output=True, text=True).stdout
    subprocess.run(V + ["undefine", "vmtports", "--nvram"], capture_output=True)
    ports = set(re.findall(r"<controller type='pci' index='(\d+)' model='pcie-root-port'", back))
    used = set(str(int(b, 16)) for b in re.findall(r"<address type='pci' domain='0x0000' bus='(0x[0-9a-f]+)'", back))
    print("%-6s root ports %d, used by devices %d, free %d" % (preset, len(ports), len(ports & used), len(ports - used)))
