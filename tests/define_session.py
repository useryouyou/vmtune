# -*- coding: utf-8 -*-
"""Run on the NAS as a normal user: real `virsh define` of every create variant
against this user's own qemu:///session libvirt (not the system one), then
undefine. Catches the semantic checks the schema validator does not do."""
import os
import subprocess
import sys
import tempfile

os.environ["VMTUNE_URI"] = "qemu:///session"
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
from core import create, virsh  # noqa: E402

U = "11111111-2222-3333-4444-5555555555%02d"
ok = lambda p, d: p  # noqa: E731
base = {"title": "define-test", "pool": "/vol1/vm/pool", "iso": "/vol3/1000/iso/a.iso",
        "driver_iso": "/vol3/1000/iso/virtio-win-0.1.302.iso", "bridge": "eth0-ovs"}
variants = {
    "win11": {"preset": "win11", "pin_mode": "exclusive", "cores": [0, 1, 2, 3]},
    "win10": {"preset": "win10"},
    "linux-uefi-vlan": {"preset": "linux", "vlan": "20", "driver_iso": ""},
    "other-bios-sata-e1000e": {"preset": "other"},
    "linux-nonet-noiso-noperf": {"preset": "linux", "bridge": "", "iso": "", "driver_iso": "", "perf": False, "agent": False},
    "win11-real-host": {"preset": "win11", "realism": {"enabled": True, "smbios": "host", "disk_vendor": "Samsung",
                                                       "disk_product": "SSD 990 PRO", "mac_vendor": "intel", "hide_kvm": True}},
    "other-real-custom-all": {"preset": "other", "realism": {"enabled": True, "smbios": "custom", "sys_vendor": "Dell Inc.",
                              "product": "OptiPlex 7010", "board_vendor": "Dell Inc.", "board": "0WR7PY", "bios_vendor": "Dell Inc.",
                              "bios_version": "A29", "bios_date": "06/28/2023", "chassis_vendor": "Dell Inc.",
                              "mac_vendor": "realtek", "hide_kvm": True, "hide_hypervisor": True, "no_balloon": True}},
}
V = ["virsh", "-c", "qemu:///session"]
bad = 0
for i, (name, v) in enumerate(variants.items()):
    spec = create.validate(dict(base, **v), 14, {"eth0-ovs"}, ok)
    dn = "vmtdef%02d" % i
    x = create.build_xml(spec, dn, U % i, "/vol1/vm/pool/x-%s.qcow2" % dn, "qcow2", ovs=True)
    # a normal user has no /dev/kvm: test-define as TCG; host-passthrough is KVM-only, so use max
    x = x.replace('<domain type="kvm">', '<domain type="qemu">').replace('mode="host-passthrough"', 'mode="maximum"')
    fd, path = tempfile.mkstemp(suffix=".xml")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(x)
    p = subprocess.run(V + ["define", path], capture_output=True, text=True)
    os.unlink(path)
    if p.returncode == 0:
        back = subprocess.run(V + ["dumpxml", dn], capture_output=True, text=True).stdout
        want = ["customMeta", "powerControl", "guest_agent" if spec["agent"] else "<domain"]
        if spec.get("realism"):
            want += ["<sysinfo", "rotation_rate"]
        keep = all(k in back for k in want)
        try:  # the app's own delete path (nvram + tpm + metadata flags)
            virsh.undefine(U % i)
            gone = ""
        except virsh.VirshError as exc:
            subprocess.run(V + ["undefine", dn, "--nvram"], capture_output=True, text=True)
            gone = "  (app undefine FAILED: %s)" % exc
        print("%-26s OK%s%s" % (name, "" if keep else "  (but metadata/powerControl not kept!)", gone))
        bad += (not keep) + bool(gone)
    else:
        print("%-26s FAIL %s" % (name, (p.stderr or p.stdout).strip()))
        bad += 1
sys.exit(1 if bad else 0)
