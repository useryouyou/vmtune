# -*- coding: utf-8 -*-
"""CPU list helpers: parse and format strings like "0-5,8,10-11"."""


def parse(text):
    out = []
    text = (text or "").strip()
    if not text:
        return out
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            a, b = int(a), int(b)
            if a > b or a < 0:
                raise ValueError("bad cpu range: %s" % part)
            out.extend(range(a, b + 1))
        else:
            v = int(part)
            if v < 0:
                raise ValueError("bad cpu: %s" % part)
            out.append(v)
    return sorted(set(out))


def fmt(cpus):
    cpus = sorted(set(int(c) for c in cpus))
    if not cpus:
        return ""
    ranges = []
    start = prev = cpus[0]
    for c in cpus[1:]:
        if c == prev + 1:
            prev = c
            continue
        ranges.append((start, prev))
        start = prev = c
    ranges.append((start, prev))
    return ",".join(str(a) if a == b else "%d-%d" % (a, b) for a, b in ranges)
