# -*- coding: utf-8 -*-
"""CPU pinning profiles: recommend, validate, and keep running domains in line.

Profiles live in our own data dir, not in the domain XML, so editing a VM in
the fnOS UI cannot wipe them. A background loop re-applies them live (virsh
vcpupin/emulatorpin --live) whenever a domain starts or drifts.
"""


def validate(profile, online):
    online = set(online)
    vcpus = profile.get("vcpus") or []
    if not isinstance(vcpus, list) or not vcpus:
        raise ValueError("vcpus 不能为空")
    clean = {"vcpus": [], "emulator": [], "iothread": []}
    for cpus in vcpus:
        cpus = sorted({int(c) for c in cpus})
        if not cpus or not set(cpus) <= online:
            raise ValueError("核心编号超出宿主机范围")
        clean["vcpus"].append(cpus)
    for key in ("emulator", "iothread"):
        cpus = sorted({int(c) for c in (profile.get(key) or [])})
        if cpus and not set(cpus) <= online:
            raise ValueError("核心编号超出宿主机范围")
        clean[key] = cpus
    return clean


def recommend(topo, doms):
    """doms: [{uuid, title, vcpus, has_gpu, running}] -> {uuid: profile}, notes.

    Strategy for a hybrid CPU:
      * the "main" VM (GPU passthrough, else the most vCPUs) gets the P-cores,
        one vCPU per core; vCPUs beyond the P-core count spill onto E-cores;
      * QEMU's emulator and IO threads share the first two E-cores;
      * every other VM floats over the remaining E-cores;
      * the NAS itself keeps whatever is idle (nothing is isolated from it).
    """
    P, E = list(topo["p"]), list(topo["e"])
    notes = []
    if not topo.get("hybrid") or not E:
        notes.append("这颗 CPU 没有性能核/能效核之分，只做 1:1 绑定，不区分核心类型。")
        allc = P + E
        housekeeping = allc[:1]
        pool = allc[1:] or allc
        P, E = pool, housekeeping
    run = [d for d in doms if d.get("running")]
    if not run:
        return {}, ["没有正在运行的虚拟机。"]
    main = sorted(run, key=lambda d: (not d.get("has_gpu"), -int(d.get("vcpus") or 0)))[0]
    emu = E[:2] if len(E) >= 4 else E[:1]
    spare_e = [c for c in E if c not in emu]

    out = {}
    n = int(main["vcpus"])
    vc = []
    spill = list(spare_e)
    for i in range(n):
        if i < len(P):
            vc.append([P[i]])
        elif spill:
            vc.append([spill.pop(0)])
        else:
            vc.append(list(P))
    out[main["uuid"]] = {"vcpus": vc, "emulator": emu, "iothread": emu}
    used_by_main = {c for cpus in vc for c in cpus if c in spare_e}
    pool = [c for c in spare_e if c not in used_by_main] or spare_e or E
    if n > len(P):
        notes.append("「%s」有 %d 个 vCPU，多出性能核数量（%d）的 %d 个会落在能效核上；"
                     "玩游戏、远程串流更看重单核响应，可以考虑把 vCPU 改成 %d。"
                     % (main["title"], n, len(P), n - len(P), len(P)))
    for d in run:
        if d["uuid"] == main["uuid"]:
            continue
        out[d["uuid"]] = {"vcpus": [list(pool) for _ in range(int(d["vcpus"]) or 1)],
                          "emulator": emu, "iothread": emu}
    return out, notes


def plan(profile, live_vcpus, live_emu, live_io):
    """Return the list of (kind, index, cpus) changes needed to match profile."""
    changes = []
    vcpus = profile["vcpus"]
    union = sorted({c for cpus in vcpus for c in cpus})
    for i in sorted(live_vcpus):
        want = vcpus[i] if i < len(vcpus) else union
        if sorted(live_vcpus[i]) != want:
            changes.append(("vcpu", i, want))
    emu = profile.get("emulator") or []
    if emu and sorted(live_emu) != emu:
        changes.append(("emulator", 0, emu))
    io = profile.get("iothread") or []
    if io:
        for tid in sorted(live_io):
            if sorted(live_io[tid]) != io:
                changes.append(("iothread", tid, io))
    return changes
