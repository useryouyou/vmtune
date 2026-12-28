# -*- coding: utf-8 -*-
"""Snapshots, clone, export and disk files, using qemu-img.

Snapshots are *offline* qcow2 internal snapshots: the VM must be shut off.
libvirt refuses internal snapshots for UEFI (pflash) guests and live ones for
VFIO guests, so we take them with qemu-img on each disk and keep the domain
XML and the UEFI NVRAM file alongside, under data/snapshots/<uuid>/<id>/.
qemu-img's image locking refuses to touch a disk that a running QEMU holds,
which is a second guard on top of our own state check.
"""

import json
import os
import re
import shutil
import subprocess
import threading
import time
import uuid as uuidlib

from . import virsh, xmlhw, xmlopt

QEMU_IMG = os.environ.get("VMTUNE_QEMU_IMG", "qemu-img")
SWTPM_DIR = "/var/lib/libvirt/swtpm"
_ID_RE = re.compile(r"^[0-9]{8}-[0-9]{6}$")
_VOL_RE = re.compile(r"^/vol[0-9]+/(?!@)[^\x00]+$")


class StorageError(Exception):
    pass


def _qimg(*args, timeout=600):
    env = dict(os.environ, LANG="C", LC_ALL="C")
    p = subprocess.run([QEMU_IMG] + [str(a) for a in args], capture_output=True, text=True,
                       timeout=timeout, env=env)
    if p.returncode != 0:
        raise StorageError((p.stderr or p.stdout or "qemu-img failed").strip())
    return p.stdout


def image_info(path):
    return json.loads(_qimg("info", "-U", "--output=json", path, timeout=30))


def check_vol_path(path, must_exist=True, want_dir=False):
    """Paths we write to must be on a data volume (/volN/...), not in the
    fnOS @-system folders, and (if they exist) resolve to the same place."""
    if not path or not _VOL_RE.match(path) or "/../" in path or path.endswith("/.."):
        raise StorageError("只能使用存储空间里的路径（/volN/...），不能用系统目录")
    real = os.path.realpath(path)
    if not _VOL_RE.match(real):
        raise StorageError("路径解析到了存储空间以外")
    if must_exist:
        if want_dir and not os.path.isdir(real):
            raise StorageError("目录不存在：%s" % path)
        if not want_dir and not os.path.isfile(real):
            raise StorageError("文件不存在：%s" % path)
    return real


def _need_off(uuid):
    st = virsh.state(uuid)
    if st != "shut off":
        raise StorageError("这台虚拟机需要先关机（当前：%s）" % st)


def _disks(xml):
    """Writable file disks of a domain: [(target, path, format)]."""
    out = []
    for d in xmlopt.facts(xml)["disks"]:
        if d["device"] == "disk" and d["source"].startswith("/"):
            out.append((d["target"], d["source"], d["format"] or "raw"))
    return out


# ================================================================== jobs

class Jobs(object):
    """One heavy job at a time per VM; progress is reported for the UI."""

    def __init__(self):
        self.lock = threading.Lock()
        self.items = {}

    def start(self, kind, uuid, title, fn):
        with self.lock:
            for j in self.items.values():
                if j["uuid"] == uuid and j["status"] == "running":
                    raise StorageError("这台虚拟机已经有一个任务在进行：%s" % j["title"])
            jid = "%d" % (time.time() * 1000)
            job = {"id": jid, "kind": kind, "uuid": uuid, "title": title, "status": "running",
                   "progress": 0.0, "msg": "", "started": int(time.time()), "ended": None, "result": None}
            self.items[jid] = job
            # keep the last 30
            for old in sorted(self.items)[:-30]:
                if self.items[old]["status"] != "running":
                    self.items.pop(old)

        def runner():
            try:
                job["result"] = fn(job)
                job["status"] = "done"
                job["progress"] = 100.0
            except Exception as exc:  # noqa
                job["status"] = "failed"
                job["msg"] = str(exc)
            job["ended"] = int(time.time())

        threading.Thread(target=runner, daemon=True).start()
        return job

    def list(self):
        with self.lock:
            return sorted(self.items.values(), key=lambda j: j["id"], reverse=True)


def _convert(src, dst, job, base, span, compress=False, fmt="qcow2"):
    """qemu-img convert with progress mapped into job['progress'] [base, base+span]."""
    args = [QEMU_IMG, "convert", "-p", "-O", fmt]
    if compress:
        args.append("-c")
    args += [src, dst]
    p = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                         env=dict(os.environ, LANG="C", LC_ALL="C"))
    buf = ""
    while True:
        ch = p.stdout.read(1)
        if not ch:
            break
        if ch in "\r\n":
            m = re.search(r"\(([\d.]+)/100%\)", buf)
            if m:
                job["progress"] = base + span * float(m.group(1)) / 100.0
            buf = ""
        else:
            buf += ch
    err = p.stderr.read()
    if p.wait() != 0:
        raise StorageError(err.strip() or "qemu-img convert failed")


# ============================================================= snapshots

class Snapshots(object):
    def __init__(self, data_dir, backup_fn):
        self.root = os.path.join(data_dir, "snapshots")
        self.backup_fn = backup_fn

    def _dir(self, uuid, sid=None):
        d = os.path.join(self.root, virsh.check_uuid(uuid))
        if sid is not None:
            if not _ID_RE.match(sid):
                raise StorageError("非法的快照 ID")
            d = os.path.join(d, sid)
        return d

    def list(self, uuid):
        d = self._dir(uuid)
        out = []
        try:
            names = sorted(os.listdir(d), reverse=True)
        except OSError:
            return out
        for sid in names:
            try:
                with open(os.path.join(d, sid, "meta.json"), encoding="utf-8") as fh:
                    out.append(json.load(fh))
            except (OSError, ValueError):
                continue
        return out

    def create(self, uuid, name, note, job=None):
        _need_off(uuid)
        xml = virsh.dumpxml(uuid, inactive=True)
        disks = _disks(xml)
        if not disks:
            raise StorageError("这台虚拟机没有可以做快照的磁盘")
        bad = [p for _t, p, fmt in disks if fmt != "qcow2"]
        if bad:
            raise StorageError("只有 qcow2 磁盘支持快照：%s" % ", ".join(bad))
        sid = time.strftime("%Y%m%d-%H%M%S")
        d = self._dir(uuid, sid)
        os.makedirs(d, exist_ok=False)
        tag = "vmtune-" + sid
        done = []
        try:
            for i, (_t, path, _f) in enumerate(disks):
                _qimg("snapshot", "-c", tag, path, timeout=900)
                done.append(path)
                if job:
                    job["progress"] = 90.0 * (i + 1) / len(disks)
            with open(os.path.join(d, "domain.xml"), "w", encoding="utf-8") as fh:
                fh.write(xml)
            nv = xmlhw.facts(xmlopt.Doc(xml).root)["nvram"]
            if nv and os.path.isfile(nv):
                shutil.copy2(nv, os.path.join(d, "nvram.fd"))
            tpm = os.path.join(SWTPM_DIR, uuid)
            if os.path.isdir(tpm):
                shutil.copytree(tpm, os.path.join(d, "swtpm"), symlinks=True)
            meta = {"id": sid, "tag": tag, "name": (name or "").strip()[:60] or sid,
                    "note": (note or "").strip()[:300], "created": int(time.time()),
                    "disks": [{"target": t, "path": p} for t, p, _f in disks],
                    "nvram": nv if nv and os.path.isfile(nv) else ""}
            with open(os.path.join(d, "meta.json"), "w", encoding="utf-8") as fh:
                json.dump(meta, fh, ensure_ascii=False, indent=1)
            return meta
        except Exception:
            for path in done:
                try:
                    _qimg("snapshot", "-d", tag, path)
                except StorageError:
                    pass
            shutil.rmtree(d, ignore_errors=True)
            raise

    def revert(self, uuid, sid, job=None):
        _need_off(uuid)
        d = self._dir(uuid, sid)
        with open(os.path.join(d, "meta.json"), encoding="utf-8") as fh:
            meta = json.load(fh)
        cur_paths = {p for _t, p, _f in _disks(virsh.dumpxml(uuid, inactive=True))}
        for disk in meta["disks"]:
            if disk["path"] not in cur_paths:
                raise StorageError("磁盘 %s 已经不在这台虚拟机上，不能回滚" % disk["path"])
        self.backup_fn(uuid, "before-revert-" + sid)
        for i, disk in enumerate(meta["disks"]):
            _qimg("snapshot", "-a", meta["tag"], disk["path"], timeout=900)
            if job:
                job["progress"] = 80.0 * (i + 1) / len(meta["disks"])
        nvsrc = os.path.join(d, "nvram.fd")
        if meta.get("nvram") and os.path.isfile(nvsrc):
            shutil.copy2(nvsrc, meta["nvram"])
        tpmsrc = os.path.join(d, "swtpm")
        if os.path.isdir(tpmsrc):
            tpm = os.path.join(SWTPM_DIR, uuid)
            shutil.rmtree(tpm, ignore_errors=True)
            shutil.copytree(tpmsrc, tpm, symlinks=True)
        with open(os.path.join(d, "domain.xml"), encoding="utf-8") as fh:
            xml = fh.read()
        virsh.define(xml, schema_text=xmlopt.schema_view(xml))
        return meta

    def delete(self, uuid, sid):
        d = self._dir(uuid, sid)
        with open(os.path.join(d, "meta.json"), encoding="utf-8") as fh:
            meta = json.load(fh)
        if virsh.state(uuid) != "shut off":
            raise StorageError("删除快照也需要先关机（qemu-img 要独占磁盘文件）")
        errs = []
        for disk in meta["disks"]:
            try:
                _qimg("snapshot", "-d", meta["tag"], disk["path"], timeout=900)
            except StorageError as exc:
                if "not found" not in str(exc).lower():
                    errs.append(str(exc))
        if errs:
            raise StorageError("; ".join(errs))
        shutil.rmtree(d, ignore_errors=True)


# ================================================================== clone

def _new_name():
    import random
    rnd = random.SystemRandom()
    existing = {d["name"] for d in virsh.list_domains()}
    while True:
        n = "".join(rnd.choice("abcdefghijklmnopqrstuvwxyz0123456789") for _ in range(8))
        if n not in existing and not n.isdigit():
            return n


def clone(uuid, new_title, keep_hostdev, job, dest_dir=None):
    """Full copy of a VM. dest_dir (optional) puts the new disks in another folder, e.g. a faster drive."""
    _need_off(uuid)
    xml = virsh.dumpxml(uuid, inactive=True)
    disks = _disks(xml)
    if dest_dir:
        dest_dir = check_vol_path(dest_dir, must_exist=True, want_dir=True)
        need = sum(os.stat(s).st_blocks * 512 for _t, s, _f in disks if os.path.isfile(s))
        st = os.statvfs(dest_dir)
        if st.f_bavail * st.f_frsize < need * 1.05 + 1024 ** 3:
            raise StorageError("目标位置空间不够：需要约 %.0f GB，剩余 %.0f GB"
                               % (need / 1024 ** 3, st.f_bavail * st.f_frsize / 1024 ** 3))
    new_uuid = str(uuidlib.uuid4())
    name = _new_name()
    dmap, created = {}, []
    try:
        for i, (_t, src, _f) in enumerate(disks):
            base = dest_dir or os.path.dirname(src)
            dst = os.path.join(base, "%s-%s.qcow2" % (new_uuid, name[:4]))
            if os.path.exists(dst):
                raise StorageError("目标文件已存在：%s" % dst)
            job["msg"] = "复制磁盘 %d/%d" % (i + 1, len(disks))
            _convert(src, dst, job, 90.0 * i / len(disks), 90.0 / len(disks))
            created.append(dst)
            dmap[src] = dst
            try:
                st = os.stat(src)
                os.chown(dst, st.st_uid, st.st_gid)
                os.chmod(dst, st.st_mode & 0o777)
            except OSError:
                pass
        doc = xmlopt.Doc(xml)
        nv_old = xmlhw.facts(doc.root)["nvram"]
        nv_new = ""
        if nv_old:
            nv_new = os.path.join(os.path.dirname(nv_old), "%s_VARS.fd" % name)
            if os.path.isfile(nv_old):
                shutil.copy2(nv_old, nv_new)
                created.append(nv_new)
        xmlhw.clone_rewrite(doc.root, name, new_uuid, new_title, dmap, nv_new, keep_hostdev)
        new_xml = doc.tostring()
        virsh.define(new_xml, schema_text=xmlopt.schema_view(new_xml))
        return {"uuid": new_uuid, "name": name}
    except Exception:
        for p in created:
            try:
                os.unlink(p)
            except OSError:
                pass
        raise


def plan_move(xml, dest_dir, fmt, targets=None):
    """Which disks move where. Returns [(target, src, dst, size_on_disk)]; raises on problems."""
    if fmt not in ("raw", "qcow2"):
        raise StorageError("格式只能是 raw 或 qcow2")
    real_dest = os.path.realpath(dest_dir)
    plan = []
    for t, src, _f in _disks(xml):
        if targets and t not in targets:
            continue
        if os.path.dirname(os.path.realpath(src)) == real_dest:
            continue
        stem = os.path.splitext(os.path.basename(src))[0]
        dst = os.path.join(dest_dir, stem + "." + fmt)
        if os.path.exists(dst):
            raise StorageError("目标文件已存在：%s" % dst)
        try:
            used = os.stat(src).st_blocks * 512
        except OSError:
            raise StorageError("找不到磁盘文件：%s" % src)
        plan.append((t, src, dst, used))
    if not plan:
        raise StorageError("没有需要移动的磁盘（已经都在目标位置了）")
    return plan


def rewrite_disk_paths(xml, dmap, fmt):
    """Point <disk><source file=...> at the new files and set the driver type."""
    doc = xmlopt.Doc(xml)
    for disk in doc.root.findall("devices/disk"):
        src = disk.find("source")
        if src is None or src.get("file") not in dmap:
            continue
        src.set("file", dmap[src.get("file")])
        drv = disk.find("driver")
        if drv is not None:
            drv.set("type", fmt)
    return doc.tostring()


def move_disks(uuid, dest_dir, fmt, job, backup_fn, targets=None):
    """Copy a shut-off VM's disks to dest_dir, then point the VM at the copies.
    The old files are kept, so restoring the backed-up XML undoes it."""
    _need_off(uuid)
    dest_dir = check_vol_path(dest_dir, must_exist=True, want_dir=True)
    xml = virsh.dumpxml(uuid, inactive=True)
    plan = plan_move(xml, dest_dir, fmt, targets)
    for _t, src, _d, _u in plan:
        try:
            if image_info(src).get("snapshots"):
                raise StorageError("磁盘 %s 里有快照，复制时快照不会带过去。请先在「快照与备份」里删除快照再移动。"
                                   % os.path.basename(src))
        except StorageError:
            raise
        except Exception:  # noqa: unreadable info is not a reason to refuse
            pass
    need = sum(u for *_x, u in plan)
    st = os.statvfs(dest_dir)
    if st.f_bavail * st.f_frsize < need * 1.05 + 1024 ** 3:
        raise StorageError("目标位置空间不够：需要约 %.0f GB，剩余 %.0f GB"
                           % (need / 1024 ** 3, st.f_bavail * st.f_frsize / 1024 ** 3))
    created, dmap = [], {}
    try:
        for i, (_t, src, dst, _u) in enumerate(plan):
            job["msg"] = "复制磁盘 %d/%d：%s" % (i + 1, len(plan), os.path.basename(src))
            _convert(src, dst, job, 95.0 * i / len(plan), 95.0 / len(plan), fmt=fmt)
            created.append(dst)
            dmap[src] = dst
            try:
                s = os.stat(src)
                os.chown(dst, s.st_uid, s.st_gid)
                os.chmod(dst, s.st_mode & 0o777)
            except OSError:
                pass
        _need_off(uuid)   # nobody started it while we copied
        new_xml = rewrite_disk_paths(xml, dmap, fmt)
        bk = backup_fn(uuid, "move")
        virsh.define(new_xml, schema_text=xmlopt.schema_view(new_xml))
        return {"moved": [{"from": s, "to": d} for s, d in dmap.items()], "backup": bk}
    except Exception:
        for p in created:
            try:
                os.unlink(p)
            except OSError:
                pass
        raise


def export(uuid, dest_dir, compress, job):
    _need_off(uuid)
    real = check_vol_path(dest_dir, must_exist=True, want_dir=True)
    xml = virsh.dumpxml(uuid, inactive=True)
    f = xmlopt.facts(xml)
    folder = os.path.join(real, "%s-%s" % (re.sub(r"[^\w.-]+", "_", f["title"])[:40] or f["name"],
                                          time.strftime("%Y%m%d-%H%M%S")))
    os.makedirs(folder)
    disks = _disks(xml)
    for i, (t, src, _f) in enumerate(disks):
        job["msg"] = "导出磁盘 %d/%d" % (i + 1, len(disks))
        _convert(src, os.path.join(folder, "%s.qcow2" % t), job, 95.0 * i / len(disks),
                 95.0 / len(disks), compress=compress)
    with open(os.path.join(folder, "domain.xml"), "w", encoding="utf-8") as fh:
        fh.write(xml)
    nv = f["hw"]["nvram"]
    if nv and os.path.isfile(nv):
        shutil.copy2(nv, os.path.join(folder, "nvram.fd"))
    with open(os.path.join(folder, "README.txt"), "w", encoding="utf-8") as fh:
        fh.write("由「虚拟机调优」导出于 %s\n虚拟机：%s (%s)\n磁盘：%s\n"
                 "恢复：把 qcow2 放回存储空间，按 domain.xml 修改磁盘路径后 virsh define。\n"
                 % (time.strftime("%Y-%m-%d %H:%M:%S"), f["title"], uuid,
                    ", ".join("%s <- %s" % (t, s) for t, s, _ in disks)))
    return {"folder": folder}


# ================================================================== disks

def new_disk_path(xml, uuid):
    disks = _disks(xml)
    base = os.path.dirname(disks[0][1]) if disks else None
    if not base:
        raise StorageError("找不到这台虚拟机的磁盘目录")
    import random
    for _ in range(20):
        suffix = "".join(random.choice("abcdefghijklmnopqrstuvwxyz0123456789") for _ in range(4))
        p = os.path.join(base, "%s-%s.qcow2" % (uuid, suffix))
        if not os.path.exists(p):
            return p
    raise StorageError("无法生成磁盘文件名")


def create_disk(path, size_gib, like=None):
    size_gib = int(size_gib)
    if not 1 <= size_gib <= 16384:
        raise StorageError("容量范围 1-16384 GB")
    check_vol_path(os.path.dirname(path), must_exist=True, want_dir=True)
    if os.path.exists(path):
        raise StorageError("文件已存在")
    _qimg("create", "-f", "qcow2", "-o", "cluster_size=65536,lazy_refcounts=on", path, "%dG" % size_gib)
    if like and os.path.exists(like):
        st = os.stat(like)
        try:
            os.chown(path, st.st_uid, st.st_gid)
            os.chmod(path, st.st_mode & 0o777)
        except OSError:
            pass


def grow_disk(uuid, target, size_gib, running):
    xml = virsh.dumpxml(uuid, inactive=True)
    path = next((p for t, p, _f in _disks(xml) if t == target), None)
    if not path:
        raise StorageError("找不到磁盘 %s" % target)
    cur = image_info(path)["virtual-size"]
    new = int(size_gib) * 1024 ** 3
    if new <= cur:
        raise StorageError("只能扩大（当前 %.1f GB）" % (cur / 1024 ** 3))
    if running:
        virsh.blockresize(uuid, target, new)
    else:
        _qimg("resize", path, str(new))
    return {"old_gib": round(cur / 1024 ** 3, 1), "new_gib": int(size_gib)}
