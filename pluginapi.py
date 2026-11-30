"""
给插件用的小工具（插件里 `from pluginapi import ...`）
=====================================================
插件是 plugins/ 下的一个 Python 子包（plugins/<名字>/__init__.py），模块里写 MANIFEST 字典和几个函数，
详见 plugins/README.md。这里放几个常用的东西，免得每个插件自己再写一遍。
"""

import re

ACTIVE = {"RUNNING", "COMPLETING", "CONFIGURING"}
PENDING = {"PENDING", "SUSPENDED", "REQUEUED", "REQUEUE_HOLD", "RESV_DEL_HOLD"}
LEVELS = ("error", "warn", "info")


def duration_s(s):
    """Slurm 时长 '1-02:03:04' / '02:03:04' / '03:04' -> 秒；UNLIMITED / 看不懂 -> None"""
    m = re.fullmatch(r"(?:(\d+)-)?(?:(\d+):)?(\d+):(\d+)", (s or "").strip())
    if not m:
        return None
    d, h, mi, se = (int(x) if x else 0 for x in m.groups())
    return ((d * 24 + h) * 60 + mi) * 60 + se


def base_jid(jid):
    """'123_4' / '123_[5-9]' -> '123'"""
    return str(jid).split("_")[0]


def finding(level, message, action=None):
    """插件 analyze() 返回的一条问题"""
    return {"level": level if level in LEVELS else "info", "message": message, "action": action}


def kv_lines(text, prefix=None):
    """'key value' 一行一个 -> [(key, value)]；prefix 给了只要以它开头的行（比如 remote 输出里自己加的标记）"""
    out = []
    for line in text.splitlines():
        if prefix and not line.startswith(prefix):
            continue
        k, _, v = (line[len(prefix):] if prefix else line).strip().partition(" ")
        if k:
            out.append((k, v.strip()))
    return out


def grep_catalog(lines, catalog):
    """catalog = [(正则, 级别, 说明, 建议)]：在若干行里找，同一条只报一次 -> [finding]"""
    out, seen = [], set()
    for pat, level, msg, hint in catalog:
        rx = re.compile(pat)
        for ln in lines:
            if rx.search(ln) and msg not in seen:
                seen.add(msg)
                out.append(finding(level, msg, hint))
                break
    return out
