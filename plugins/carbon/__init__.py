"""
碳足迹（Green Algorithms 的算法）
=================================
按过去的 job 估计用电和碳排放，给"插件报告"那一块（网页）和 8786 的 /report?plugin=carbon。不 ssh，只用已有的数据：
waitlog/jobs.csv 里每个 job 的核数、卡数、内存、开始 / 结束时间、状态，加上 sacct 给的 CPU 使用率（最近结束的 job 才有）。

公式（Lannelongue, Grealey & Inouye, "Green Algorithms: Quantifying the Carbon Footprint of Computation",
Adv. Sci. 2021, 8, 2100707, https://doi.org/10.1002/advs.202100707, CC BY 4.0；https://www.green-algorithms.org）：
    能耗 kWh = 用时 h × (核数 × 每核功率 W × CPU 使用率 + 卡数 × 每卡功率 W + 申请的内存 GB × 0.3725 W/GB) × PUE / 1000
开了超线程的集群（threads_per_core_by），Slurm 的 CPU 是线程：功率按物理核算，
在忙的物理核 = min(分到的 CPU / 每核线程数, CPU 时间 / 用时)。
    碳排放 g  = 能耗 kWh × 电网碳强度 gCO2e/kWh
和 GreenAlgorithms4HPC 一样：CPU 用"实际 CPU 时间"（sacct TotalCPU = 使用率 × 用时 × 核数）算，拿不到就当满载；
GPU 当满载；内存按申请的算；失败 / 取消的 job 也算进总数，另外单列"可能白费的"。和 GreenAlgorithms4HPC 不同的一点：
到时限（TIMEOUT）的 job 如果有后面的 job 依赖它（接力续算），算正常，不算白费。
这里是按公开的公式自己实现的（GreenAlgorithms4HPC 是 GPL，没有拷它的代码）；功率用厂商公布的 TDP。

都是粗估：TDP 不是实际功耗，PUE 和碳强度用的是平均值。
"""

import fnmatch
import re
from datetime import datetime, timedelta

from pluginapi import L

MANIFEST = {
    "name": "carbon",
    "displayName": "Carbon footprint",
    "version": "1.0.0",
    "description": "Energy and carbon footprint of your past jobs with the Green Algorithms method (Lannelongue et al. 2021): "
                   "cores x power per core x CPU usage + GPUs x TDP + requested memory x 0.3725 W/GB, x PUE, x grid carbon intensity. "
                   "Rough estimate; set per-cluster CPU power and PUE in the settings.",
    "author": "cluster_monitor",
    "category": "general",
    "tags": ["carbon", "co2", "energy", "green algorithms", "sustainability", "footprint", "kwh"],
    "kind": "jobs",
    "report": {"title": "Carbon footprint", "title_zh": "碳足迹"},
    "settings": {
        "carbon_intensity": {"type": "number", "default": 144,
                             "description": "grid carbon intensity, gCO2e/kWh. Default: UK government (DESNZ) 2026 conversion factor, "
                                            "electricity generated + transmission & distribution (143.95; 2024 data). World average 475"},
        "pue": {"type": "number", "default": 1.56,
                "description": "data-centre PUE when the cluster is not in pue_by_cluster (1.56 = Uptime Institute 2024 average, as used by Green Algorithms)"},
        "pue_by_cluster": {"type": "string", "default": "",
                           "description": "per cluster, e.g. 'sulis=1.12, bluebear=1.2'"},
        "core_watts": {"type": "number", "default": 7.5,
                       "description": "W per CPU core when nothing in core_watts_by matches (CPU TDP / cores; Green Algorithms' average CPU is about 7.5)"},
        "core_watts_by": {"type": "string", "default": "",
                          "description": "W per core by cluster or cluster/partition (glob), e.g. 'bluebear/icelake*=6.94, sulis=3.52'. "
                                         "Find the CPU model in your cluster's docs: TDP / cores per socket"},
        "threads_per_core_by": {"type": "string", "default": "",
                                "description": "where Slurm's CPUs are hyperthreads: threads per physical core by cluster or cluster/partition, "
                                               "e.g. 'young/cpu*=2, young/hbm*=2' (sinfo -o '%P %X %Y %Z' shows sockets / cores / threads). Default 1"},
        "gpu_watts": {"type": "number", "default": 250, "description": "W per GPU when the model is unknown"},
        "gpu_watts_by": {"type": "string", "default": "",
                         "description": "W per GPU, overrides the built-in table (A100 PCIe 250, A100 80GB 300, L40 300, H100 PCIe 350 ...): "
                                        "'model-substring=W' or 'cluster/model-glob=W', e.g. 'a100=400, young/*=250'"},
        "mem_watts_per_gb": {"type": "number", "default": 0.3725, "description": "W per GB of requested memory (Green Algorithms)"},
        "cpu_usage_default": {"type": "number", "default": 1.0,
                              "description": "CPU usage when sacct's TotalCPU is not known (older jobs): 1 = fully used, the conservative choice"},
        "top_n": {"type": "number", "default": 15, "description": "how many of the biggest jobs to list"},
    },
}

# 厂商公布的整卡 TDP（W）。按顺序找第一个出现在 GPU 型号里的（先长后短：a100_80 在 a100 前面）
GPU_TDP = [
    ("h100_sxm", 700), ("h100", 350), ("a100_80", 300), ("a100-80", 300), ("a100_sxm", 400), ("a100", 250),
    ("l40s", 350), ("l40", 300), ("a40", 300), ("a30", 165), ("a10", 150), ("v100", 250), ("p100", 250),
    ("t4", 70), ("rtx_6000", 300), ("rtx6000", 300), ("1080", 180), ("1070", 150), ("2080", 250), ("3090", 350), ("4090", 450),
]
MEM_UNITS = {"K": 1e-6, "M": 1e-3, "G": 1.0, "T": 1e3}
OK_STATES = {"COMPLETED", "CD"}
DEP_ID = re.compile(r"(?::|hold_jid\s+)(\d+(?:_\d+)?)")  # 'afterany:123(unfulfilled),afterok:4:5_6' -> 123, 4, 5_6；SGE 'hold_jid 789' 
TREE_MONTH_G = 917     # 一棵树一个月吸收的 CO2（Green Algorithms：11 kg / 年）
CAR_G_PER_KM = 175     # 一辆普通汽车每公里（欧洲平均，Green Algorithms）
FLIGHT_PARIS_LONDON_G = 50000


def pairs(text):
    """'a=1, b/c*=2' -> [("a", 1.0), ("b/c*", 2.0)]，写错的项跳过"""
    out = []
    for part in re.split(r"[,;\n]", str(text or "")):
        k, _, v = part.partition("=")
        try:
            out.append((k.strip().lower(), float(v)))
        except ValueError:
            continue
    return [(k, v) for k, v in out if k]


def match_cluster(rules, cluster, thing):
    """rules 里第一个匹配 'cluster/thing' 的值：键里没有 / 的当作集群名"""
    s = f"{cluster}/{thing}".lower()
    for k, v in rules:
        if fnmatch.fnmatchcase(s, k if "/" in k else f"{k}/*"):
            return v
    return None


def gpu_watts(rules, cluster, gtype, default):
    gtype = (gtype or "").lower()
    s = f"{cluster}/{gtype}".lower()
    for k, v in rules:
        if ("/" in k and fnmatch.fnmatchcase(s, k)) or ("/" not in k and k and k in gtype):
            return v
    for k, v in GPU_TDP:
        if k in gtype:
            return v
    return default


def mem_gb(mem, cpus, nodes):
    """Slurm 的内存写法：'480G'、'4000M'、'4000Mc'（每核）、'16Gn'（每节点）-> GB"""
    m = re.match(r"^\s*([\d.]+)\s*([KMGT]?)([cn]?)", str(mem or ""), re.I)
    if not m:
        return 0.0
    gb = float(m.group(1)) * MEM_UNITS.get(m.group(2).upper() or "M", 1e-3)
    per = m.group(3).lower()
    return gb * (cpus if per == "c" else nodes if per == "n" else 1)


def num(v, default=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def ts(v):
    try:
        return datetime.fromisoformat(str(v)[:19])
    except (TypeError, ValueError):
        return None


def fmt_kg(g):
    return f"{g / 1000:.1f} kg" if g >= 1000 else f"{g:.0f} g"


def report(ctx):
    o = ctx["options"]
    ci = num(o.get("carbon_intensity"), 144)
    pue_rules, core_rules, gpu_rules = pairs(o.get("pue_by_cluster")), pairs(o.get("core_watts_by")), pairs(o.get("gpu_watts_by"))
    smt_rules = pairs(o.get("threads_per_core_by"))
    core_default, gpu_default = num(o.get("core_watts"), 7.5), num(o.get("gpu_watts"), 250)
    mem_w, usage_default = num(o.get("mem_watts_per_gb"), 0.3725), num(o.get("cpu_usage_default"), 1.0)
    days = ctx.get("days")
    since = ctx["now"] - timedelta(days=days) if days else None

    # 最近结束的 job（缓存里的 sacct 结果）有 CPU 使用率 / 申请的内存，比 jobs.csv 准
    recent = {(j.get("cluster"), str(j.get("id"))): j for j in ctx.get("jobs") or []}
    # 被别的 job 依赖的（afterany:123 / afterok:123_4 ...）：到时限后有人接着跑，不算白费
    followed = {(r.get("cluster", ""), m) for r in ctx.get("history") or [] for m in DEP_ID.findall(r.get("dependency") or "")}
    followed |= {(j.get("cluster"), str(d.get("id"))) for j in ctx.get("jobs") or [] for d in j.get("deps") or []}
    jobs = []
    for r in ctx.get("history") or []:
        start, end = ts(r.get("start")), ts(r.get("end"))
        if not start or not end or end <= start or (since and end < since):
            continue  # 没跑过（排队时取消）、还在跑、或者不在时间范围里
        cluster, jid = r.get("cluster", ""), str(r.get("jobid", ""))
        sj = recent.get((cluster, jid)) or {}
        hours = (end - start).total_seconds() / 3600
        cpus, gpus, nodes = num(r.get("cpus")), num(r.get("gpus")), max(num(r.get("nodes"), 1), 1)
        part = r.get("run_partition") or r.get("partition") or ""
        usage = num(sj.get("cpu_eff"), None) if sj.get("cpu_eff") is not None else num(r.get("cpu_eff"), None)
        measured = usage is not None
        usage = min(usage, 1.0) if measured else usage_default
        p0 = part.split(",")[0]
        w_core = match_cluster(core_rules, cluster, p0) or core_default
        tpc = max(match_cluster(smt_rules, cluster, p0) or 1, 1)
        busy = min(cpus / tpc, cpus * usage) if measured else cpus / tpc * usage  # 在忙的物理核
        w_gpu = gpu_watts(gpu_rules, cluster, r.get("gpu_type"), gpu_default) if gpus else 0
        gb = num(sj.get("mem_req_mb")) / 1000 if sj.get("mem_req_mb") else mem_gb(r.get("mem"), cpus, nodes)
        pue = match_cluster(pue_rules, cluster, "") or num(o.get("pue"), 1.56)
        kwh = hours * (busy * w_core + gpus * w_gpu + gb * mem_w) * pue / 1000
        state = ((r.get("state") or "").split() or [""])[0].upper()
        cont = state == "TIMEOUT" and ((cluster, jid) in followed or (cluster, jid.split("_")[0]) in followed)
        jobs.append({"cluster": cluster, "id": jid, "name": r.get("name") or "", "end": end, "hours": hours, "cpus": cpus,
                     "gpus": gpus, "kwh": kwh, "g": kwh * ci, "ok": state in OK_STATES or cont, "state": L(state + "（有后续 job）", state + " (continued)") if cont else state,
                     "measured": measured, "core_h": hours * cpus, "gpu_h": hours * gpus, "timeout": state == "TIMEOUT"})
    if not jobs:
        return {"period": L("这段时间没有跑完的 job", "No finished jobs in this period"), "cards": [], "tables": [], "notes": []}

    tot_g, tot_kwh = sum(j["g"] for j in jobs), sum(j["kwh"] for j in jobs)
    bad_g = sum(j["g"] for j in jobs if not j["ok"])
    first, last = min(j["end"] for j in jobs), max(j["end"] for j in jobs)
    n_meas = sum(j["measured"] for j in jobs)
    cards = [
        {"label": L("碳排放 CO2e", "Carbon (CO2e)"), "value": fmt_kg(tot_g)},
        {"label": L("用电", "Energy"), "value": f"{tot_kwh:,.0f} kWh" if tot_kwh >= 10 else f"{tot_kwh:.2f} kWh"},
        {"label": L("跑完的 job", "Finished jobs"), "value": f"{len(jobs)}"},
        {"label": L("其中可能白费的", "Of which possibly wasted"),
         "value": f"{fmt_kg(bad_g)} ({100 * bad_g / tot_g:.0f}%)" if tot_g else "-",
         "tip": L("失败、取消、内存不够、节点故障，以及到时限后没有 job 接着跑的。到时限但有后续 job 依赖它（接力续算）的不算",
                  "Failed, cancelled, out of memory, node failure, and jobs that hit the time limit with no job continuing them. "
                  "A timed-out job that a later job depends on (a restart chain) does not count")},
        {"label": L("相当于树要吸收几个月", "Tree-months to absorb it"), "value": f"{tot_g / TREE_MONTH_G:,.0f}",
         "tip": L("一棵树一年吸收约 11 kg CO2（Green Algorithms）", "A tree absorbs about 11 kg CO2 a year (Green Algorithms)")},
        {"label": L("相当于开车", "Like driving"), "value": f"{tot_g / CAR_G_PER_KM:,.0f} km",
         "tip": L(f"普通汽车每公里 {CAR_G_PER_KM} g；巴黎—伦敦航班一次约 50 kg，相当于 {tot_g / FLIGHT_PARIS_LONDON_G:.1f} 次",
                  f"An average car emits {CAR_G_PER_KM} g/km; one Paris-London flight is about 50 kg, i.e. {tot_g / FLIGHT_PARIS_LONDON_G:.1f} flights")},
    ]

    def group(key):
        out = {}
        for j in jobs:
            g = out.setdefault(key(j), {"n": 0, "core_h": 0.0, "gpu_h": 0.0, "kwh": 0.0, "g": 0.0, "bad": 0.0})
            g["n"] += 1
            g["core_h"] += j["core_h"]
            g["gpu_h"] += j["gpu_h"]
            g["kwh"] += j["kwh"]
            g["g"] += j["g"]
            g["bad"] += 0 if j["ok"] else j["g"]
        return out

    cols = [L("任务数", "jobs"), L("核时", "core_h"), L("卡时", "gpu_h"), "kWh", "kgCO2e", L("白费 kg", "wasted_kg")]
    row = lambda k, g: [k, g["n"], round(g["core_h"]), round(g["gpu_h"]), round(g["kwh"], 1), round(g["g"] / 1000, 2), round(g["bad"] / 1000, 2)]
    by_c = sorted(group(lambda j: j["cluster"]).items(), key=lambda x: -x[1]["g"])
    by_m = sorted(group(lambda j: j["end"].strftime("%Y-%m")).items())
    top = sorted(jobs, key=lambda j: -j["g"])[:int(num(o.get("top_n"), 15))]
    tables = [
        {"title": L("按集群", "By cluster"), "columns": [L("集群", "cluster")] + cols, "rows": [row(k, g) for k, g in by_c]},
        {"title": L("按月份（结束时间）", "By month (end time)"), "columns": [L("月份", "month")] + cols, "rows": [row(k, g) for k, g in by_m]},
        {"title": L("最大的几个 job", "Biggest jobs"),
         "columns": [L("集群", "cluster"), "jobid", L("名字", "name"), L("状态", "state"), L("用时 h", "hours"), "CPU", "GPU", "kWh", "kgCO2e",
                     L("CPU 使用率", "cpu_usage")],
         "rows": [[j["cluster"], j["id"], j["name"], j["state"], round(j["hours"], 1), int(j["cpus"]), int(j["gpus"]), round(j["kwh"], 1),
                   round(j["g"] / 1000, 2), L("实测", "measured") if j["measured"] else L(f"按 {usage_default:g} 算", f"assumed {usage_default:g}")]
                  for j in top]},
    ]
    notes = [
        L("粗估：功率用的是 CPU / GPU 的 TDP，不是实测；PUE 和电网碳强度是平均值。",
          "Rough estimate: power is the CPU / GPU TDP, not measured; PUE and grid carbon intensity are averages."),
        L(f"碳强度 {ci:g} gCO2e/kWh；默认 PUE {num(o.get('pue'), 1.56):g}；没设的集群每核 {core_default:g} W。在插件中心按集群改。",
          f"Carbon intensity {ci:g} gCO2e/kWh; default PUE {num(o.get('pue'), 1.56):g}; {core_default:g} W per core for clusters not set. Change them per cluster in the plugin center."),
        L(f"{n_meas} / {len(jobs)} 个 job 有 sacct 实测的 CPU 使用率，其余按 {usage_default:g} 算（偏高）；GPU 按满载算；内存按申请的算。",
          f"{n_meas} of {len(jobs)} jobs have the CPU usage measured by sacct; the rest assume {usage_default:g} (an overestimate); GPUs count as fully used; memory counts as requested."),
        L("方法：Lannelongue, Grealey & Inouye, Adv. Sci. 2021, 8, 2100707（Green Algorithms，green-algorithms.org）。",
          "Method: Lannelongue, Grealey & Inouye, Adv. Sci. 2021, 8, 2100707 (Green Algorithms, green-algorithms.org)."),
    ]
    period = L(f"{first:%Y-%m-%d} 到 {last:%Y-%m-%d} 结束的 job（集群本地时间）",
               f"Jobs that ended {first:%Y-%m-%d} to {last:%Y-%m-%d} (cluster local time)")
    return {"period": period, "cards": cards, "tables": tables, "notes": notes}
