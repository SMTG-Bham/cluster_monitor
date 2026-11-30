#!/usr/bin/env python3
"""
hpcjobs：HPC Job Dashboard 的命令行版 / command-line client
============================================================
只用标准库。它是本机 dashboard 服务（app.py）的客户端：读 /api/jobs，在终端里按窗口宽度排版。

    hpcjobs                       # = hpcjobs show：精简总览（每个集群、常用分区、提醒、几个 job）
    hpcjobs show -F               # 全部（收起来的分区、所有 job 组、刚结束的）
    hpcjobs show sulis            # 只看一个集群；后面再跟 QoS 或分区名：hpcjobs show sulis gpulowpri
    hpcjobs status                # 服务在不在跑、各集群连得上吗、上次刷新、自动刷新
    hpcjobs recommend             # 哪里额度没用满、现在交能马上跑；被挂起的怎么放；模型推荐交到哪
    hpcjobs refresh [集群]        # 刷新（全部或一个集群），刷完显示总览
    hpcjobs configure             # 改集群列表（= python3 install.py 的配置模式）
    hpcjobs restart / uninstall   # 重启 / 卸载 dashboard 服务
    hpcjobs web                   # 网页地址（顺便用浏览器打开）

怎么找到 dashboard：--url 或 HPCJOBS_URL；否则读 dashboard 目录（HPCJOBS_HOME，或 install.py 记下的
~/.config/hpcjobs/home，或本文件所在目录）里 config.yaml 的 host / port。
pip install . 只装这一个文件（命令 hpcjobs）；服务本身仍然在仓库目录里跑（python3 install.py 安装）。
"""

import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
import unicodedata
import urllib.error
import urllib.request
import webbrowser
from datetime import datetime, timezone

__version__ = "0.1.0"
SERVICE = "hpc-dashboard"


# ---------------- 找 dashboard ----------------
def home_file():
    base = os.environ.get("APPDATA") if os.name == "nt" else (os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"))
    return os.path.join(base or os.path.expanduser("~"), "hpcjobs", "home")


def app_dir():
    """dashboard 仓库目录（有 app.py 的地方）"""
    cands = [os.environ.get("HPCJOBS_HOME", "")]
    try:
        with open(home_file(), encoding="utf-8") as f:
            cands.append(f.read().strip())
    except OSError:
        pass
    cands.append(os.path.dirname(os.path.realpath(__file__)))
    for d in cands:
        if d and os.path.isfile(os.path.join(d, "app.py")):
            return d
    return None


def config_values(d):
    vals = {"host": "127.0.0.1", "port": "8787", "language": ""}
    try:
        with open(os.path.join(d, "config.yaml"), encoding="utf-8") as f:
            text = f.read()
    except (OSError, TypeError):
        return vals
    for k in vals:
        m = re.search(rf"^{k}:\s*([^\s#]+)", text, re.M)
        if m:
            vals[k] = m.group(1).strip("\"'")
    return vals


APP_DIR = app_dir()
CFG = config_values(APP_DIR)
_lang = (os.environ.get("HPCJOBS_LANG") or CFG["language"] or os.environ.get("LANG", "")).lower()
ZH = _lang.startswith("zh")


def _(zh, en):
    return zh if ZH else en


class Down(Exception):
    pass


BASE = ""


def api(path, body=None, timeout=30):
    req = urllib.request.Request(BASE + path, method="POST" if body is not None else "GET",
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json"} if body is not None else {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read().decode("utf-8", "replace"))
        except ValueError:
            raise Down(f"HTTP {e.code}") from None
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise Down(str(getattr(e, "reason", e))) from None


def tr(x):
    """后端的双语文本 {"zh", "en"} 或普通字符串"""
    if isinstance(x, dict):
        return x.get("zh" if ZH else "en") or x.get("en") or ""
    return "" if x is None else str(x)


# ---------------- 终端：颜色、宽度（中文算 2 格） ----------------
COLOR = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
if COLOR and os.name == "nt":
    os.system("")  # 让 Windows 终端认 ANSI 颜色
ANSI = re.compile(r"\x1b\[[0-9;]*m")


def sty(code):
    return lambda s: f"\x1b[{code}m{s}\x1b[0m" if COLOR else str(s)


bold, dim, green, yellow, red, blue, cyan, gold, purple, orange = (sty(c) for c in ("1", "2", "32", "33", "31", "34", "36", "1;33", "35", "38;5;208"))


def wlen(s):
    return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in ANSI.sub("", s))


def cut(s, w):
    """按显示宽度截断（保留颜色码），超出加 …"""
    if wlen(s) <= w:
        return s
    out, n, i = "", 0, 0
    while i < len(s):
        m = ANSI.match(s, i)
        if m:
            out += m.group()
            i = m.end()
            continue
        cw = 2 if unicodedata.east_asian_width(s[i]) in "WF" else 1
        if n + cw > w - 1:
            break
        out += s[i]
        n += cw
        i += 1
    return out + "…" + ("\x1b[0m" if COLOR else "")


def pad(s, w):
    s = cut(s, w)
    return s + " " * (w - wlen(s))


WIDTH = max(60, min(shutil.get_terminal_size((110, 40)).columns, 200))


def line(s=""):
    print(cut(s, WIDTH))


def fmt_h(h):
    if h is None:
        return "-"
    return "0h" if h < 0.1 else f"{h / 24:.1f}d" if h > 48 else f"{h:.1f}h"


def ts(iso):
    """'2026-11-29T19:54:23...' -> 本地时间 '11-29 19:54'"""
    if not iso:
        return "-"
    try:
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
        if dt.tzinfo:
            dt = dt.astimezone()
        return dt.strftime("%m-%d %H:%M")
    except ValueError:
        return iso[5:16].replace("T", " ")


def ago(iso):
    try:
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
        if not dt.tzinfo:
            dt = dt.astimezone()
        m = (datetime.now(timezone.utc) - dt).total_seconds() / 60
    except (ValueError, AttributeError):
        return ""
    return _(f"{m:.0f} 分钟前", f"{m:.0f} min ago") if m < 90 else _(f"{m / 60:.1f} 小时前", f"{m / 60:.1f} h ago")


# ---------------- 和网页同样的算法（templates/index.html 里的 JS 移植过来） ----------------
ACTIVE = {"RUNNING", "COMPLETING", "CONFIGURING"}
PEND = {"PENDING", "SUSPENDED", "REQUEUED", "REQUEUE_HOLD", "RESV_DEL_HOLD"}
BAD = {"FAILED", "CANCELLED", "TIMEOUT", "NODE_FAIL", "OUT_OF_MEMORY", "PREEMPTED", "BOOT_FAIL", "DEADLINE"}


def n_t(j):
    return j.get("n_tasks") or 1


def queueing(j):
    return j["state"] in PEND and not j.get("dep_wait") and not j.get("never_run")


def disp_state(j):
    if j["state"] not in PEND:
        return j["state"]
    return "HELD" if j.get("held") else "NEVER" if j.get("never_run") else "DEPEND" if j.get("dep_wait") else j["state"]


def tres_gpus(s):
    for seg in re.sub(r"\([^)]*\)", "", str(s or "").lower()).split(","):
        m = re.search(r"gpu[:=](?:[a-z][\w.-]*[:=])?(\d+)", seg)
        if m:
            return int(m.group(1))
    return 0


def _int(v, d=0):
    try:
        return int(v)
    except (TypeError, ValueError):
        return d


def job_gpus(j):
    return _int(j.get("gpus")) if j.get("gpus") is not None else tres_gpus(j.get("tres")) * (_int(j.get("nnodes"), 1) or 1)


def job_res(j, unit):
    v = job_gpus(j) if unit == "gpu" else (_int(j.get("nnodes"), 1) or 1) if unit == "node" else _int(j.get("cpus"))
    return v * (1 if j["state"] in ACTIVE else n_t(j))


def job_cnt(j):
    return 1 if j["state"] in ACTIVE else n_t(j)


def parse_tres(s):
    o = {}
    for kv in str(s or "").split(","):
        m = re.match(r"^(cpu|node|gres/gpu(?::[\w.-]+)?)=(\d+)$", kv.strip())
        if m:
            k = "gpu" if m.group(1).startswith("gres") else m.group(1)
            o[k] = min(o.get(k, math.inf), int(m.group(2)))
    return o


def headroom(c, jobs, qname, pname, unit):
    """按 qname 这个 QoS 往 pname 分区交 job，离个人上限还有多远（短板效应；见网页里的 headroom()）"""
    q = next((x for x in c.get("qos") or [] if x["name"] == qname), {})
    p = ((c.get("overview") or {}).get("partitions") or {}).get(pname, {}) if pname else {}
    mine = [j for j in jobs if j["cluster"] == c["name"] and (j["state"] in ACTIVE or queueing(j))]
    in_part = lambda j: pname in (j.get("partition") or "").split(",")
    cons = []
    later = [j for j in jobs if j["cluster"] == c["name"] and disp_state(j) == "DEPEND"]  # 链后面的迟早也要占额度

    def add(label, lims, js, deps=()):
        run = [j for j in js if j["state"] in ACTIVE]
        wait = [j for j in js if j["state"] not in ACTIVE]
        res = sum(job_res(j, unit) for j in js)
        for uk in [unit] + [k for k in ("cpu", "gpu", "node", "job") if k != unit]:
            lim = lims.get(uk)
            if not lim:
                continue
            f = job_cnt if uk == "job" else (lambda j, uk=uk: job_res(j, uk))
            k = {"label": label, "ukey": uk, "lim": lim, "run": sum(f(j) for j in run), "wait": sum(f(j) for j in wait)}
            # 按这个上限满额跑，把手上的全部跑完至少要多久（小时；用时限算，偏保守）
            k["drain_h"] = (sum(f(j) * max(dur_h(j.get("time_limit"), 24) - dur_h(j.get("time_used"), 0), 0) for j in run)
                            + sum(f(j) * dur_h(j.get("time_limit"), 24) for j in list(wait) + list(deps))) / lim
            tot = sum(f(j) for j in js)
            k["free"] = max(lim - k["run"], 0) * (1 if uk == unit else (res / tot if tot else math.inf))
            cons.append(k)

    qjobs = [j for j in mine if j.get("qos") == qname]
    lims = lambda x: {**parse_tres(x.get("max_tres_pu")), "job": _int(x.get("max_jobs_pu"))}
    label = f"{c.get('qos_label') or 'QoS'} {qname}"
    add(label, lims(q), qjobs, [j for j in later if j.get("qos") == qname])
    if pname and p.get("part_qos_limits"):
        add(p.get("part_qos"), lims(p["part_qos_limits"]), [j for j in mine if in_part(j)], [j for j in later if in_part(j)])
    here = [j for j in qjobs if in_part(j)] if pname else qjobs
    if not cons:
        return {"label": label, "unlimited": True, "ukey": unit, "lim": math.inf, "free": math.inf, "gold": True,
                "run": sum(job_res(j, unit) for j in here if j["state"] in ACTIVE),
                "wait": sum(job_res(j, unit) for j in here if j["state"] not in ACTIVE), "n_mine": len(here)}
    prio = lambda k: 3 if k["ukey"] == unit else 2 if k["ukey"] == "job" else 1 if k["ukey"] == "node" else 0
    frac = lambda k: (k["run"] + k["wait"]) / k["lim"]
    b = max(cons, key=lambda k: (frac(k), prio(k)))
    return {**b, "unlimited": False, "free": min(k["free"] for k in cons),
            "gold": all(k["run"] + k["wait"] < k["lim"] for k in cons), "n_mine": len(qjobs),
            "drain_h": max(k["drain_h"] for k in cons)}


def dur_h(s, default=0.0):
    """Slurm 时长 '1-02:03:04' / '02:03:04' / '03:04' -> 小时"""
    m = re.fullmatch(r"(?:(\d+)-)?(?:(\d+):)?(\d+):(\d+)", (s or "").strip())
    if not m:
        return default
    d, h, mi, se = (int(x) if x else 0 for x in m.groups())
    return d * 24 + h + mi / 60 + se / 3600


def drain_rgb(h, warn_days=3, bad_days=10):
    """额度满了时按"跑完要几天"在对数刻度上连续变色：≤ 1 天橙 → warn 天红 → ≥ bad 天紫"""
    stops = [(1, (230, 126, 34)), (warn_days, (231, 76, 60)), (bad_days, (142, 68, 173))]
    x = math.log(max((h.get("drain_h") or 0) / 24, 1e-3))
    if x <= math.log(stops[0][0]):
        return stops[0][1]
    for (d0, c0), (d1, c1) in zip(stops, stops[1:]):
        if x <= math.log(d1):
            f = (x - math.log(d0)) / (math.log(d1) - math.log(d0))
            return tuple(round(a + f * (b - a)) for a, b in zip(c0, c1))
    return stops[-1][1]


def hr_level(h, warn_days=3, bad_days=10):
    """额度颜色：gold（没用满）/ full（满了，< 3 天能跑完，显示橙色）/ red（≥ 3 天）/ purple（≥ 10 天）"""
    if not h or h["gold"]:
        return "gold"
    d = (h.get("drain_h") or 0) / 24
    return "purple" if d >= bad_days else "red" if d >= warn_days else "full"


def unit_label(uk):
    return {"cpu": "CPU", "gpu": "GPU", "node": _("节点", "nodes"), "job": _("个 job", "jobs")}.get(uk, uk)


def hr_short(h):
    """终端里用的短备注"""
    u = unit_label(h["ukey"])
    if h["gold"]:
        return _("无上限", "no limit") if h["unlimited"] else _(f"余 {h['lim'] - h['run'] - h['wait']:g} {u}", f"{h['lim'] - h['run'] - h['wait']:g} {u} left")
    return _(f"已满 {h['lim']} {u}", f"full: {h['lim']} {u}") if h["run"] >= h["lim"] else _(f"排满 {h['lim']} {u}", f"queue fills {h['lim']} {u}")


def hr_note(h):
    if h["gold"]:
        return _("没有上限", "no limit") if h["unlimited"] else _(f"还能再用 {h['lim'] - h['run'] - h['wait']} {unit_label(h['ukey'])}",
                                                               f"{h['lim'] - h['run'] - h['wait']} {unit_label(h['ukey'])} left")
    if h["run"] >= h["lim"]:
        return _(f"已用满上限 {h['lim']} {unit_label(h['ukey'])}", f"at limit {h['lim']} {unit_label(h['ukey'])}")
    return _(f"加上排队的会超过上限 {h['lim']} {unit_label(h['ukey'])}", f"with queued jobs, over limit {h['lim']} {unit_label(h['ukey'])}")


def partitions(c, jobs):
    """每个分区一条：和网页饼图卡片同样的数（单位、占用、额度、显示还是收起）"""
    ov = c.get("overview") or {}
    parts = {}
    for g in ov.get("groups") or []:
        for ch in g.get("children") or []:
            if ch.get("hidden"):
                continue
            a = parts.setdefault(ch["name"], {"r": 0, "p": 0, "d": 0, "h": 0, "nv": 0, "ml": None, "qos": []})
            a["r"] += ch.get("mine_running") or 0
            a["p"] += ch.get("mine_pending") or 0
            a["d"] += ch.get("mine_dep") or 0
            a["h"] += ch.get("mine_held") or 0
            a["nv"] += ch.get("mine_never") or 0
            a["qos"].append(g["qos"])
            if ch.get("ml") and (not a["ml"] or ch["ml"]["wait"][1] < a["ml"]["wait"][1]):
                a["ml"] = ch["ml"]
    mine_use = {}
    for j in jobs:
        if j["cluster"] == c["name"] and j["state"] in ACTIVE and j.get("partition"):
            u = mine_use.setdefault(j["partition"], {"cpu": 0, "node": 0, "gpu": 0})
            for k in u:
                u[k] += job_res(j, k)
    bl = c.get("backlog") or {}
    pools = bl.get("pools") or [] if bl.get("ok") else []
    used = set(c.get("used_partitions") or [])
    pin_show, pin_fold = set(c.get("show_partitions") or []), set(c.get("fold_partitions") or [])
    out = []
    for name, a in parts.items():
        p = (ov.get("partitions") or {}).get(name, {})
        gpu_part = ((p.get("gpus") or {}).get("total") or any(name in pl.get("partitions", []) for pl in pools)
                    or any(j["cluster"] == c["name"] and name in (j.get("partition") or "").split(",") and job_gpus(j) > 0 for j in jobs))
        if (p.get("gpus") or {}).get("total"):
            n, unit = p["gpus"], "gpu"
        elif gpu_part:
            n, unit = None, "gpu"
        elif (p.get("cpus") or {}).get("idle") is not None:
            n, unit = p["cpus"], "cpu"
        elif (p.get("nodes") or {}).get("idle") is not None:
            n, unit = p["nodes"], "node"
        else:
            n, unit = None, "cpu"
        cands = [headroom(c, jobs, q, name, unit) for q in a["qos"]]
        h = max(cands, key=lambda x: (x["gold"], x["free"], x["n_mine"])) if cands else None
        mine = (mine_use.get(name) or {}).get(unit, 0)
        avail = min(n["idle"], h["free"]) if n and h else 0
        shown = True if name in pin_show else False if name in pin_fold else (not used or name in used)
        out.append({"name": name, "p": p, "a": a, "n": n, "unit": unit, "h": h, "mine": mine, "avail": avail,
                    "shown": shown, "pd": a["p"] - a["d"] - a["h"] - a["nv"]})
    return out


# ---------------- 显示 ----------------
def visible_clusters(d, want=None):
    cs = d.get("clusters") or []
    if want:
        return [c for c in cs if c["name"] == want]
    return [c for c in cs if c.get("visible") is not False]


def visible_jobs(d, c, qos=None, part=None):
    hidden = set(c.get("hidden_qos") or []) if not qos else set()
    return [j for j in d.get("jobs") or [] if j["cluster"] == c["name"] and j.get("qos") not in hidden
            and (not qos or j.get("qos") == qos) and (not part or part in (j.get("partition") or "").split(","))]


def cluster_head(c, js):
    dot = green("●") if c.get("ok") else yellow("●") if c.get("need_input") else red("●")
    run = sum(job_cnt(j) for j in js if j["state"] in ACTIVE)
    q = sum(job_cnt(j) for j in js if queueing(j))
    dep = sum(job_cnt(j) for j in js if j["state"] in PEND and j.get("dep_wait") and not j.get("never_run"))
    held = sum(job_cnt(j) for j in js if j.get("held") and j["state"] in PEND)
    nv = sum(job_cnt(j) for j in js if j.get("never_run") and not j.get("held") and j["state"] in PEND)
    bits = [green(f"{run}") + _(" 运行", " running"), yellow(f"{q}") + _(" 排队", " queued")]
    if dep:
        bits.append(purple(f"{dep}") + _(" 等依赖", " on deps"))
    if held:
        bits.append(blue(f"{held}") + _(" 挂起", " held"))
    if nv:
        bits.append(red(f"{nv}") + _(" 不会开始", " won't start"))
    when = ts(c.get("at"))
    if c.get("stale_since") or not c.get("ok"):
        when = red(_(f"连不上：{tr(c.get('error'))[:50]}（{when} 的旧数据）", f"unreachable: {tr(c.get('error'))[:50]} (data from {when})"))
    head = f"{dot} {bold(c['name'])}  " + " · ".join(bits)
    return head + " " * max(2, WIDTH - wlen(head) - wlen(when)) + dim(when) if wlen(head) + wlen(when) + 2 <= WIDTH else head + "  " + dim(when)


def part_line(t):
    """  cpu       ★ QoS freecpu 没有上限    在跑 1120 · 排队 200 CPU   在用 18880/19040 · 空闲可用 160   ~2.3h"""
    h, n, ul = t["h"], t["n"], unit_label(t["unit"])
    name = pad("  " + t["name"], 18)
    if h:
        lv = hr_level(h)
        col = gold if lv == "gold" else sty("38;2;%d;%d;%d" % drain_rgb(h))  # 满了：橙 → 红 → 紫按天数对数渐变
        tag = col(("★ " if lv == "gold" else "· ") + h["label"]) + " " + col(hr_short(h) + (f" ≥{h['drain_h'] / 24:.1f}d" if lv in ("red", "purple") else ""))
        if h["unlimited"]:
            use = f"{_('在跑', 'run')} {bold(h['run'])} · {_('排队', 'wait')} {bold(h['wait'])} {ul}"
        else:
            cmp_ = "<" if h["run"] + h["wait"] < h["lim"] else "≥"
            use = f"{_('在跑', 'run')} {bold(h['run'])} · {_('排队', 'wait')} {bold(h['wait'])} {cmp_} {bold(h['lim'])} {unit_label(h['ukey'])}"
    else:
        tag, use = "", ""
    if n:
        occ = f"{_('在用', 'used')} {n['alloc']}/{n['total']} {ul}" + (red(f" · {_('宕机', 'down')} {n['other']}") if n.get("other") else "")
        if t["avail"] > 0:
            occ += " · " + gold(_(f"可用 {t['avail']:g}", f"{t['avail']:g} free for you"))
    else:
        occ = dim(_("看不到占用", "usage not visible"))
    wait = f"~{fmt_h(t['a']['ml']['wait'][1])}" if t["a"].get("ml") else ""
    # 列宽按终端宽度分：窄的时候不显示占用那一列
    if WIDTH >= 120:
        rest = WIDTH - 18 - 30 - 8
        cols = [(name, 18), (tag, rest * 4 // 9), (use, 30), (occ, rest - rest * 4 // 9), (wait, 7)]
    else:
        cols = [(name, 18), (tag, (WIDTH - 18 - 8) // 2), (use, WIDTH - 18 - 8 - (WIDTH - 18 - 8) // 2), (wait, 7)]
    return "".join(pad(s, w) for s, w in cols).rstrip()


def group_jobs(js):
    groups = {}
    for j in js:
        groups.setdefault((j["cluster"], j["name"]), []).append(j)
    return groups


def job_row(j, w_name):
    st = disp_state(j)
    col = {"RUNNING": green, "PENDING": yellow, "DEPEND": purple, "HELD": blue, "NEVER": red}.get(st, red if st in BAD else dim)
    short = {"RUNNING": "R", "PENDING": "PD", "DEPEND": "DEP", "HELD": "H", "NEVER": "NR", "COMPLETED": "CD", "FAILED": "F",
             "CANCELLED": "CA", "TIMEOUT": "TO", "OUT_OF_MEMORY": "OOM"}.get(st, st[:3])
    cnt = f"×{n_t(j)}" if n_t(j) > 1 else ""
    if j["state"] in ACTIVE:
        info = f"{j.get('time_used') or ''}/{j.get('time_limit') or '-'}  {j.get('nodelist') or ''}"
    elif j["state"] in PEND:
        ml = j.get("ml_est") or {}
        info = (j.get("reason") or "") + (f"  {_('预计', 'est')} {ts(ml['start'][1])}" if ml.get("start") and not j.get("never_run") else "")
    else:
        info = f"{_('结束', 'ended')} {ts(j.get('end'))}  exit {j.get('exit_code') or ''}"
    return f"  {col(pad(short, 4))}{pad(j['cluster'], 9)}{pad(j['id'], 12)}{pad(j['name'] + (' ' + dim(cnt) if cnt else ''), w_name)} {dim(info)}"


def jobs_block(js, full, limit_run=5, limit_q=5):
    w_name = max(20, min(44, WIDTH - 60))
    run = sorted([j for j in js if j["state"] in ACTIVE], key=lambda j: j.get("start") or "")
    pend = [j for j in js if j["state"] in PEND]
    # 排队的按名字合并成组：每组一行（代表 + 共几个），按预计开始排
    groups = group_jobs(pend)
    reps = []
    for (cl, nm), g in groups.items():
        rep = next((j for j in g if queueing(j)), g[0])
        reps.append(((rep.get("ml_est") or {}).get("start", [None, "9999"])[1] or "9999", rep, sum(n_t(x) for x in g)))
    reps = [(k, {**r, "n_tasks": n}) for k, r, n in sorted(reps, key=lambda x: (disp_state(x[1]) in ("HELD", "NEVER"), x[0]))]
    if run:
        line(bold(_(f"在跑（{len(run)}）", f"Running ({len(run)})")))
        for j in run if full else run[:limit_run]:
            line(job_row(j, w_name))
        if not full and len(run) > limit_run:
            line(dim(_(f"  … 还有 {len(run) - limit_run} 个（hpcjobs show -F）", f"  … {len(run) - limit_run} more (hpcjobs show -F)")))
    if reps:
        line(bold(_(f"排队 / 等待（{len(reps)} 组，{len(pend)} 条）", f"Queued / waiting ({len(reps)} groups, {len(pend)} entries)")))
        for _k, j in reps if full else reps[:limit_q]:
            line(job_row(j, w_name))
        if not full and len(reps) > limit_q:
            line(dim(_(f"  … 还有 {len(reps) - limit_q} 组（hpcjobs show -F）", f"  … {len(reps) - limit_q} more groups (hpcjobs show -F)")))


def header(d):
    upd = d.get("updated_at")
    pr = d.get("progress") or {}
    s = bold("hpcjobs") + "  " + dim(_(f"数据更新于 {ts(upd)}（{ago(upd)}）", f"data from {ts(upd)} ({ago(upd)})"))
    if pr.get("busy"):
        s += "  " + cyan(_("后台：", "busy: ") + tr(pr.get("label")))
    line(s)


def cmd_show(a, d):
    want_c = a.target[0] if a.target else None
    want_sub = a.target[1] if len(a.target or []) > 1 else None
    cs = visible_clusters(d, want_c)
    if want_c and not cs:
        sys.exit(_(f"没有叫 {want_c} 的集群（有：{', '.join(c['name'] for c in d.get('clusters') or [])}）",
                   f"No cluster called {want_c} (have: {', '.join(c['name'] for c in d.get('clusters') or [])})"))
    header(d)
    full = a.full or bool(want_c)
    all_js = []
    for c in cs:
        qnames = {q["name"] for q in c.get("qos") or []}
        qos = want_sub if want_sub in qnames else None
        part = want_sub if want_sub and not qos else None
        js = visible_jobs(d, c, qos, part)
        all_js += js
        line()
        line(cluster_head(c, js))
        tiles = [t for t in partitions(c, d.get("jobs") or [])
                 if (not qos or qos in t["a"]["qos"]) and (not part or t["name"] == part)
                 and not set(t["a"]["qos"]) <= set(c.get("hidden_qos") or [])]
        if want_sub and not tiles and not js:
            line(dim(_(f"  {c['name']} 里没有叫 {want_sub} 的 QoS / 分区", f"  no QoS / partition called {want_sub} in {c['name']}")))
        shown = [t for t in tiles if t["shown"] or full or want_sub]
        for t in shown:
            line(part_line(t))
        folded = [t["name"] for t in tiles if t not in shown]
        if folded:
            line(dim(_(f"  更多：{', '.join(folded)}（-F 显示）", f"  more: {', '.join(folded)} (-F to show)")))
        if not tiles and c.get("qos"):  # 看不到分区占用（比如 bluebear 的表格视图）：按 QoS 一行
            for q in c["qos"]:
                if q["name"] in (c.get("hidden_qos") or []) or (qos and q["name"] != qos):
                    continue
                uk = "gpu" if "gpu" in parse_tres(q.get("max_tres_pu")) else "cpu"
                h = headroom(c, d.get("jobs") or [], q["name"], None, uk)
                if not (h["run"] or h["wait"]) and not full:
                    continue
                note = (gold if h["gold"] else dim)(hr_note(h))
                line(f"  {pad(q['name'], 16)}{note}   {_('在跑', 'run')} {bold(h['run'])} · {_('排队', 'wait')} {bold(h['wait'])} {unit_label(h['ukey'])}")
    al = [x for x in d.get("alerts") or [] if not x.get("cluster") or x["cluster"] in {c["name"] for c in cs}]
    if al:
        line()
        line(bold(_(f"提醒（{len(al)}）", f"Alerts ({len(al)})")))
        for x in al if full else al[:4]:
            line("  " + alert_text(x))
        if not full and len(al) > 4:
            line(dim(_(f"  … 还有 {len(al) - 4} 条", f"  … {len(al) - 4} more")))
    line()
    jobs_block(all_js, full)
    if full:
        gone = [g for c in cs for g in ((c.get("just_done") or {}).get("gone") or [])]
        if gone:
            line(bold(_(f"上次刷新以来结束（{len(gone)}）", f"Finished since last refresh ({len(gone)})")))
            for j in gone[:40]:
                line(job_row(j, max(20, min(44, WIDTH - 60))))
    if not full:
        line(dim(_("hpcjobs show -F 看全部 · hpcjobs show <集群> [QoS/分区] · hpcjobs recommend 看建议",
                   "hpcjobs show -F for everything · hpcjobs show <cluster> [QoS/partition] · hpcjobs recommend for advice")))


def alert_text(x):
    t = x.get("type")
    jobs = x.get("jobs") or []
    ids = " ".join(jobs[:4]) + (f" … ({len(jobs)})" if len(jobs) > 4 else "")
    if t == "never_run":
        k = blue(_("挂起", "HELD")) if x.get("held") else red(_("不会开始", "WON'T START"))
        return f"{k} {x['cluster']} {x.get('reason')}: {ids}" + (dim("  → hpcjobs recommend") if x.get("release") else "")
    if t == "same_dir":
        return f"{yellow(_('同一目录', 'same folder'))} {x['cluster']} {ids}  {dim(x.get('dir', ''))}"
    if t in ("big_dir", "many_files"):
        return f"{yellow(_('目录太大', 'big folder') if t == 'big_dir' else _('文件太多', 'many files'))} {x['cluster']} {ids}  {dim(x.get('dir', ''))}"
    return f"{yellow(t)} {x.get('cluster', '')} {ids}"


def service_state():
    if sys.platform == "darwin":
        r = subprocess.run(["launchctl", "list"], capture_output=True, text=True)
        return ("running" if f"local.{SERVICE}" in r.stdout else "not installed"), "launchd"
    if os.name == "nt":
        p = os.path.join(os.environ.get("APPDATA", ""), r"Microsoft\Windows\Start Menu\Programs\Startup", f"{SERVICE}.cmd")
        return ("installed" if os.path.exists(p) else "not installed"), _("启动文件夹", "Startup folder")
    try:
        if os.path.exists(os.path.expanduser(f"~/.config/systemd/user/{SERVICE}.service")):  # 用户服务
            r = subprocess.run(["systemctl", "--user", "is-active", SERVICE], capture_output=True, text=True, timeout=5)
            return r.stdout.strip() or "unknown", "systemd --user"
        r = subprocess.run(["systemctl", "is-active", SERVICE], capture_output=True, text=True, timeout=5)
        st = r.stdout.strip() or "unknown"
        if st in ("inactive", "unknown") and not os.path.exists(f"/etc/systemd/system/{SERVICE}.service"):
            st = "not installed"
        return st, "systemd"
    except (OSError, subprocess.TimeoutExpired):
        return "unknown", "systemd"


def cmd_status(a):
    st, kind = service_state()
    col = green if st in ("active", "running", "installed") else red
    kv = lambda k, v: line(pad(bold(k), 10) + v)
    kv(_('服务', 'service'), f"{SERVICE} ({kind}): {col(st)}")
    kv(_('目录', 'folder'), f"{APP_DIR or red(_('没找到（设 HPCJOBS_HOME 或运行 install.py）', 'not found (set HPCJOBS_HOME or run install.py)'))}")
    kv(_('网页', 'web'), f"{BASE}/")
    try:
        d = api("/api/jobs")
    except Down as e:
        line(red(_(f"连不上 dashboard：{e}", f"can't reach the dashboard: {e}")))
        if st != "active":
            line(dim(_("启动：sudo systemctl start hpc-dashboard，或 python3 install.py", "start it: sudo systemctl start hpc-dashboard, or python3 install.py")))
        sys.exit(1)
    pr, au = d.get("progress") or {}, d.get("auto_refresh") or {}
    kv(_('上次刷新', 'refreshed'), f"{ts(d.get('updated_at'))}（{ago(d.get('updated_at'))}）" + (
        "  " + cyan(_("后台：", "busy: ") + tr(pr.get("label"))) if pr.get("busy") else ""))
    kv(_('自动刷新', 'auto'), (_(f"每 {au['minutes']} 分钟，下次 {ts(au.get('next'))}", f"every {au['minutes']} min, next {ts(au.get('next'))}")
                                              if au.get("minutes") else _("关（hpcjobs refresh 手动刷新）", "off (hpcjobs refresh to refresh)")))
    md = d.get("model") or {}
    kv(_('排队模型', 'model'), (green(_("已训练", "trained")) if md.get("meta") else dim(_("还没训练", "not trained")))
         + (cyan(_(" · 训练中", " · training")) if md.get("training") else ""))
    line()
    for c in d.get("clusters") or []:
        dot = green("●") if c.get("ok") else yellow("●") if c.get("need_input") else red("●")
        state = _("正常", "ok") if c.get("ok") else _("需要 2FA", "needs 2FA") if c.get("need_input") else _("连不上", "unreachable")
        extra = [] if c.get("visible") is not False else [dim(_("网页上隐藏", "hidden on the page"))]
        ssh = c.get("ssh") or {}
        if ssh.get("fail_streak"):
            extra.append(red(_(f"ssh 连续失败 {ssh['fail_streak']} 次", f"ssh failed {ssh['fail_streak']}× in a row")))
        if ssh.get("tries_24h"):
            extra.append(dim(_(f"24h ssh {ssh.get('fails_24h', 0)}/{ssh['tries_24h']} 失败", f"24h ssh {ssh.get('fails_24h', 0)}/{ssh['tries_24h']} failed")))
        if not c.get("ok") and c.get("error"):
            extra.append(dim(tr(c["error"])[:70]))
        line(f"  {dot} {pad(c['name'], 12)}{pad(state, 10)}{pad(_('数据 ', 'data ') + ts(c.get('at')), 18)}{' · '.join(extra)}")
    names = tuple(c["name"] + ":" for c in d.get("clusters") or [])
    for e in [e for e in d.get("errors") or [] if not tr(e).startswith(names)][:5]:  # 各集群自己的错误上面已经有了
        line(red("  ! " + tr(e)[:WIDTH - 6]))


def cmd_recommend(a, d):
    jobs = d.get("jobs") or []
    cs = visible_clusters(d, a.cluster)
    header(d)
    # 1) 额度没用满、而且旁边有空闲：现在交能马上开始
    go, blocked = [], []
    for c in cs:
        for t in partitions(c, jobs):
            if set(t["a"]["qos"]) <= set(c.get("hidden_qos") or []) or (not t["shown"] and not a.full):
                continue  # 隐藏的 QoS、收进"更多"的分区（-F 才看）
            if t["h"] and t["h"]["gold"] and t["avail"] > 0:
                go.append((c, t))
            elif t["h"] and not t["h"]["gold"] and (t["a"]["r"] or t["pd"]):
                blocked.append((c, t))
    line()
    line(bold(_("现在交能马上用上空闲资源（额度没用满）", "Idle resources you could use right now (limit not reached)")))
    if not go:
        line(dim(_("  暂时没有：看得到占用的分区要么满了，要么你的额度已经用满", "  none right now: partitions with visible usage are full, or your limits are used up")))
    for c, t in sorted(go, key=lambda x: -(x[1]["avail"] if x[1]["avail"] != math.inf else 1e9)):
        h = t["h"]
        left = _("没有上限", "no limit") if h["unlimited"] else _(f"额度还剩 {h['lim'] - h['run'] - h['wait']} {unit_label(h['ukey'])}",
                                                                f"{h['lim'] - h['run'] - h['wait']} {unit_label(h['ukey'])} of limit left")
        wait = f" · {_('模型预计等', 'model wait')} ~{fmt_h(t['a']['ml']['wait'][1])}" if t["a"].get("ml") else ""
        line(f"  {gold('★')} {bold(c['name'])} {t['name']}  " + gold(_(f"空闲 {t['avail']:g} {unit_label(t['unit'])} 你能用", f"{t['avail']:g} idle {unit_label(t['unit'])} usable"))
             + f" · {h['label']} {left}{wait}")
    if blocked:
        line()
        line(bold(_("额度卡住了（再交只会排队）", "Limit reached (more jobs will just wait)")))
        for c, t in blocked:
            line(f"  {dim('·')} {bold(c['name'])} {t['name']}  {t['h']['label']}: {hr_note(t['h'])}")
    # 2) 被挂起的 / 不会开始的
    al = [x for x in d.get("alerts") or [] if x.get("type") == "never_run" and x["cluster"] in {c["name"] for c in cs}]
    if al:
        line()
        line(bold(_("排着但不会自己开始的", "Queued but won't start by themselves")))
        for x in al:
            n = len(x.get("jobs") or [])
            if x.get("held"):
                line(f"  {blue(_('挂起', 'held'))} {bold(x['cluster'])} {x['reason']} ×{n}  " + dim(_("release 一下就能排队，在集群上跑：", "release them to queue again; run on the cluster:")))
                if x.get("release"):
                    cmd = x["release"]
                    print("    " + (cmd if a.full or len(cmd) < WIDTH - 6 else cmd[:WIDTH - 12] + " …"))
            else:
                line(f"  {red(_('不会开始', 'won’t start'))} {bold(x['cluster'])} {x['reason']} ×{n}  " + dim(_("要改参数或重交", "fix or resubmit")))
    # 3) 模型：现在交一个这样的 job 去哪最快
    body = {"cpus": a.cpus, "time_h": a.time}
    if a.gpus:
        body["gpus"] = a.gpus
    if a.cluster:
        body["cluster"] = a.cluster
    try:
        r = api("/api/model/suggest", body)
    except Down:
        r = {"ok": False}
    items = r.get("items") or [] if r.get("ok") else []
    line()
    line(bold(_(f"模型：现在交一个 {a.cpus} 核{f' {a.gpus} GPU' if a.gpus else ''} · {a.time:g}h 的 job，最快的地方",
                f"Model: fastest places for a {a.cpus}-core{f' {a.gpus}-GPU' if a.gpus else ''} {a.time:g}h job now")))
    if not items:
        line(dim(_("  没有结果（模型还没训练，或者没有合适的分区）", "  nothing (model not trained yet, or no partition fits)")))
    for i in items[:3 if not a.full else 20]:
        few = dim(_(" 数据少", " little data")) if i.get("n_seen", 0) < 3 else ""
        line(f"  {pad(i['cluster'], 10)}{pad(i['qos'] + '/' + i['partition'], 30)}~{bold(fmt_h(i['wait'][1]))} "
             + dim(f"[{fmt_h(i['wait'][0])} – {fmt_h(i['wait'][2])}]") + few)
    line(dim(_("改参数：hpcjobs recommend --cpus 128 --time 48 [--gpus 1] [-c 集群]", "other sizes: hpcjobs recommend --cpus 128 --time 48 [--gpus 1] [-c cluster]")))


def cmd_refresh(a):
    r = api("/api/refresh", {"cluster": a.cluster} if a.cluster else {})
    if not r.get("ok"):
        sys.exit(tr(r.get("error")) or "refresh failed")
    if a.no_wait:
        line(_("已经放进后台刷新队列。", "Queued in the background."))
        return
    print(_("刷新中（Ctrl-C 不影响后台刷新）…", "Refreshing (Ctrl-C doesn't stop it)…"), file=sys.stderr, flush=True)
    t0 = time.time()
    while time.time() - t0 < 600:
        time.sleep(1.5)
        pr = api("/api/status").get("progress") or {}
        if COLOR and sys.stderr.isatty():
            print("\r\x1b[K" + tr(pr.get("label")), end="", file=sys.stderr, flush=True)
        if not pr.get("refresh_queued"):  # 这次刷新任务整个结束了
            break
    if COLOR and sys.stderr.isatty():
        print("\r\x1b[K", end="", file=sys.stderr)
    a.target, a.full = [a.cluster] if a.cluster else [], False
    cmd_show(a, api("/api/jobs"))


def run_install(*args):
    if not APP_DIR:
        sys.exit(_("没找到 dashboard 目录：设 HPCJOBS_HOME=仓库目录", "Dashboard folder not found: set HPCJOBS_HOME to the repository folder"))
    sys.exit(subprocess.call([sys.executable, os.path.join(APP_DIR, "install.py"), *args], cwd=APP_DIR))


def main(argv=None):
    global BASE
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except (ValueError, OSError):
            pass
    p = argparse.ArgumentParser(prog="hpcjobs", description=_("HPC Job Dashboard 命令行版", "HPC Job Dashboard on the command line"))
    p.add_argument("--url", help=_("dashboard 地址，例如 http://127.0.0.1:8787", "dashboard address, e.g. http://127.0.0.1:8787"))
    p.add_argument("--version", action="version", version=f"hpcjobs {__version__}")
    sub = p.add_subparsers(dest="cmd")
    sh = sub.add_parser("show", help=_("显示（默认）", "show (default)"))
    sh.add_argument("target", nargs="*", help=_("[集群 [QoS 或分区]]", "[cluster [QoS or partition]]"))
    sh.add_argument("-F", "--full", action="store_true", help=_("全部", "everything"))
    sub.add_parser("status", help=_("服务和各集群的状态", "service and cluster status"))
    rc = sub.add_parser("recommend", help=_("建议：哪里能马上跑、怎么放出挂起的、交到哪最快", "advice: where you can run now, held jobs, fastest place"))
    rc.add_argument("-c", "--cluster")
    rc.add_argument("--cpus", type=int, default=64)
    rc.add_argument("--gpus", type=int, default=0)
    rc.add_argument("--time", type=float, default=24.0, help=_("小时", "hours"))
    rc.add_argument("-F", "--full", action="store_true")
    rf = sub.add_parser("refresh", help=_("刷新（全部或一个集群）", "refresh (all or one cluster)"))
    rf.add_argument("cluster", nargs="?")
    rf.add_argument("--no-wait", action="store_true")
    sub.add_parser("configure", help=_("改集群列表（install.py 的配置模式）", "edit the cluster list (install.py configuration mode)"))
    sub.add_parser("restart", help=_("重启 dashboard 服务", "restart the dashboard service"))
    sub.add_parser("uninstall", help=_("卸载 dashboard 服务", "uninstall the dashboard service"))
    sub.add_parser("web", help=_("网页地址", "web page address"))
    a = p.parse_args(argv)
    host = "127.0.0.1" if CFG["host"] in ("0.0.0.0", "::", "") else CFG["host"]
    BASE = (a.url or os.environ.get("HPCJOBS_URL") or f"http://{host}:{CFG['port']}").rstrip("/")
    cmd = a.cmd or "show"
    if cmd == "show" and not a.cmd:
        a.target, a.full = [], False
    try:
        if cmd == "show":
            cmd_show(a, api("/api/jobs"))
        elif cmd == "status":
            cmd_status(a)
        elif cmd == "recommend":
            cmd_recommend(a, api("/api/jobs"))
        elif cmd == "refresh":
            cmd_refresh(a)
        elif cmd == "configure":
            run_install()
        elif cmd == "restart":
            run_install("--restart")
        elif cmd == "uninstall":
            run_install("--uninstall")
        elif cmd == "web":
            print(BASE + "/")
            try:
                webbrowser.open(BASE + "/")
            except webbrowser.Error:
                pass
    except Down as e:
        sys.exit(_(f"hpcjobs：连不上 dashboard（{BASE}）：{e}\n先启动它（hpcjobs status 看看），地址不对就用 --url 或 HPCJOBS_URL",
                   f"hpcjobs: can't reach the dashboard ({BASE}): {e}\nStart it first (see hpcjobs status); use --url or HPCJOBS_URL if the address differs"))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print()
        sys.exit(130)
    except BrokenPipeError:  # hpcjobs show | head
        sys.exit(0)
