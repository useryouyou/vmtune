# -*- coding: utf-8 -*-
"""Run on the NAS: strict libvirt schema check of every create variant (read-only)."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
from core import create, virsh, xmlopt  # noqa: E402

U = "11111111-2222-3333-4444-555555555555"
ok = lambda p, d: p  # noqa: E731
base = {"title": "schema-test", "pool": "/vol1/vm/pool", "iso": "/vol3/1000/iso/a.iso",
        "driver_iso": "/vol3/1000/iso/virtio-win-0.1.302.iso", "bridge": "eth0-ovs"}
variants = {
    "win11": {"preset": "win11"},
    "win10-novlan": {"preset": "win10"},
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
bad = 0
for name, v in variants.items():
    s = dict(base, **v)
    spec = create.validate(s, 14, {"eth0-ovs"}, ok)
    x = create.build_xml(spec, "zzschema", U, "/vol1/vm/pool/%s-zzsc.qcow2" % U, "qcow2", ovs=True)
    errs = virsh._schema_errors(xmlopt.schema_view(x))
    print("%-28s %s" % (name, "OK" if errs == set() else ("NO VALIDATOR" if errs is None else "FAIL " + "; ".join(sorted(errs)))))
    bad += bool(errs)
sys.exit(1 if bad else 0)
