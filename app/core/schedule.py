# -*- coding: utf-8 -*-
"""Scheduled tasks and boot order.

Tasks live in the app config: {id, uuid, action, time "HH:MM", days [0..6]
(0 = Monday), enabled, params, last}. Checked once a minute by the main loop.
Actions: start, shutdown, force_off, reboot, snapshot (cold: shut down ->
snapshot -> start again if it was running), export (cold, same pattern).
"""

import re
import time

from . import virsh

ACTIONS = {"start": "开机", "shutdown": "关机", "force_off": "强制关机", "reboot": "重启",
           "snapshot": "冷快照", "export": "冷备份导出", "fstrim": "回收磁盘空间"}
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def validate(task):
    t = dict(task)
    virsh.check_uuid(t.get("uuid"))
    if t.get("action") not in ACTIONS:
        raise ValueError("未知的任务类型")
    if not _TIME_RE.match(t.get("time") or ""):
        raise ValueError("时间格式应为 HH:MM")
    days = sorted({int(d) for d in (t.get("days") or [])})
    if not days or any(d < 0 or d > 6 for d in days):
        raise ValueError("至少选一天")
    keep = int((t.get("params") or {}).get("keep") or 0)
    params = {"keep": max(0, min(keep, 50))}
    if t["action"] == "export":
        params["dest"] = (t.get("params") or {}).get("dest") or ""
        params["compress"] = bool((t.get("params") or {}).get("compress"))
        if not params["dest"]:
            raise ValueError("导出任务需要目标目录")
    return {"id": t.get("id") or str(int(time.time() * 1000)), "uuid": t["uuid"], "action": t["action"],
            "time": t["time"], "days": days, "enabled": bool(t.get("enabled", True)),
            "params": params, "last": t.get("last") or ""}


def due(task, now=None):
    now = now or time.localtime()
    if not task.get("enabled"):
        return False
    if now.tm_wday not in task["days"]:
        return False
    if time.strftime("%H:%M", now) != task["time"]:
        return False
    return task.get("last") != time.strftime("%Y-%m-%d %H:%M", now)


def wait_state(uuid, want, timeout):
    end = time.time() + timeout
    while time.time() < end:
        if virsh.state(uuid) == want:
            return True
        time.sleep(5)
    return virsh.state(uuid) == want
