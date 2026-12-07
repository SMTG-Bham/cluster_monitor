"""Slurm：squeue / sacct / sacctmgr / sinfo"""

import math
import re
from bisect import bisect_left

import backlog

from .base import ACTIVE, PENDING, Scheduler, clean_time, parse_lines, sort_jobid

SQUEUE_FIELDS = [
    "jobid",
    "partition",
    "name",
    "user",
    "state",
    "time",
    "timelimit",
    "nnodes",
    "nodelist_reason",
    "qos",
    "submit",
    "start",
    "cpus",
    "tres",
    "workdir",
    "priority",
    "dependency",
    "min_memory",
]
SQUEUE_FORMAT = "%i|%P|%j|%u|%T|%M|%l|%D|%R|%q|%V|%S|%C|%b|%Z|%Q|%E|%m"

SACCT_FIELDS = [
    "jobid",
    "name",
    "state",
    "partition",
    "qos",
    "nodelist",
    "elapsed",
    "timelimit",
    "submit",
    "start",
    "end",
    "req_tres",
    "eligible",
    "workdir",
    "exitcode",
]
SACCT_FORMAT = (
    "JobID,JobName,State,Partition,QOS,NodeList,Elapsed,Timelimit,Submit,Start,End,"
    "ReqTRES,Eligible,WorkDir,ExitCode"
)

SSHARE_FIELDS = ["account", "user", "raw_shares", "norm_shares", "raw_usage", "norm_usage", "eff_usage",
                 "fairshare", "level_fs"]
SSHARE_FORMAT = "Account,User,RawShares,NormShares,RawUsage,NormUsage,EffectvUsage,FairShare,LevelFS"
# sprio 的各项都是"已乘权重"的分数，加起来就是 priority
PRIO_FACTORS = ["age", "assoc", "fairshare", "jobsize", "partition", "qos", "site"]
SPRIO_FIELDS = ["jobid", "pname", "user", "priority"] + PRIO_FACTORS + ["qos_name"]  # pname：分区名（partition 是分区因子）
SPRIO_FORMAT = "%i|%r|%u|%Y|%A|%B|%F|%J|%P|%Q|%S|%n"
SPRIO_W_FORMAT = "%A|%B|%F|%J|%P|%Q|%S"

# 新写法从哪个版本开始有（版本不知道或更老时用后面的老写法，所有版本都能跑）
SINCE = {
    "squeue_me": (20, 11),    # squeue --me（老写法：-u $(id -un)）
    "fmt_suffix": (20, 11),   # sinfo -O 'Field:0|'：宽度 0 = 不截断，| 作分隔符（老写法：定宽 + awk 换成 |）
}
PGPU_FIELDS = ["NodeList", "Partition", "Gres", "GresUsed", "StateCompact", "CPUsState"]

NO_ACCOUNTING = re.compile(r"accounting storage is disabled|accounting_storage/none", re.I)
NO_MULTIFACTOR = re.compile(r"not running a supported priority plugin|priority/basic", re.I)

QOS_LIMIT_FIELDS = ["name", "max_jobs_pu", "max_submit_pu", "max_wall", "max_tres_pu"]
QOS_LIMIT_FORMAT = "Name,MaxJobsPU,MaxSubmitPU,MaxWall,MaxTRESPU"


class Slurm(Scheduler):
    kind = "slurm"
    qos_label = "QoS"
    # BadConstraints：要的节点 / 特性暂时没有（下线、维护）时 Slurm 会把优先级设成 0，节点回来也不会自己恢复
    RELEASABLE = ("BadConstraints", "JobHeldUser", "JobHoldMaxRequeue")
    RELEASE_COMMAND = "scontrol release {ids_csv}"
    HISTORY_SECTION = "SACCT"
    PARTITION_LOAD = True
    FEATURES = frozenset({"history", "cluster_load", "qos_info", "backlog", "est_start",
                          "partition_info", "fairshare"})

    def steps(self, want):
        me = "--me" if self.at_least(*SINCE["squeue_me"]) else "-u $(id -un)"
        steps = [("VERSION", "sinfo --version"),
                 ("SQUEUE", f"squeue {me} -h -o '{SQUEUE_FORMAT}'")]
        if self.has("history"):
            # 起始时间写成集群本地的绝对时间：now-48hours 这种写法老版本（19.05）不认
            since = f'"$(date -d "{int(want["history_hours"])} hours ago" +%Y-%m-%dT%H:%M:%S)"'
            steps.append(("SACCT", f"sacct -X --starttime={since} "
                                   f"-o {SACCT_FORMAT} --parsable2 --noheader"))
            # 资源效率：TotalCPU 在 job 那一行，内存峰值 MaxRSS 只在 .batch 等 step 行里，所以这条不加 -X
            steps.append(("SACCT_EFF", f"sacct --starttime={since} "
                                       "-o JobID,TotalCPU,MaxRSS,AllocCPUS --parsable2 --noheader"))
        if want.get("load"):
            # 全集群（所有用户）每个 QoS × 分区的 running/pending 数，用来判断哪里比较空。
            # -r：排队中的 array 每个 task 一行（不加的话 123_[1-1000] 只算 1 个）
            steps.append(("LOAD", "squeue -r -h -t RUNNING,PENDING -o '%q|%P|%T' | sort | uniq -c"))
        if want.get("partition_info"):
            # 分区|可用|时限|节点 已用/空闲/其他/总数|CPU 已用/空闲/其他/总数
            steps.append(("PART", "sinfo -h -o '%P|%a|%l|%F|%C'"))
            # 每个分区允许哪些 QoS、分区自己的 QoS、总节点/核数（有的集群不让 sinfo，但让 scontrol）
            steps.append(("PINFO", "scontrol show partition -o"))
            # 每个节点的 GPU 总数 / 已用 / 状态（饼图里 GPU 分区按卡数算）；':0|' = 不截断、用 | 分隔
            steps.append(("PGPU", self.pgpu_cmd()))
            # 调度器：回填每轮测到第几个 job、队列多长（排得太后面的 job 回填根本轮不到）
            steps.append(("SDIAG", "sdiag 2>/dev/null | grep -E 'Last depth cycle|Last queue length'"))
        if want.get("qos_info"):
            steps.append(("ASSOC", "sacctmgr -nP show assoc user=$USER format=qos"))
            steps.append(("QOS", f"sacctmgr -nP show qos format={QOS_LIMIT_FORMAT}"))
        if want.get("fairshare"):
            steps.append(("SSHARE", f"sshare -U -P -n -o {SSHARE_FORMAT}"))
            steps.append(("SPRIO_W", f"sprio -w -o '{SPRIO_W_FORMAT}'"))
            # 所有人排队中的 job 的优先级（每个候选分区一行），和排队原因（等依赖 / 被 hold 的不算在前面）
            steps.append(("SPRIO", f"sprio -h -o '{SPRIO_FORMAT}'"))
            steps.append(("PDREASON", "squeue --all -h -t PENDING -o '%A|%r'"))
        if want.get("backlog"):
            steps.append(("ME", "id -un"))
            steps.extend(backlog.COMMANDS)
        return steps

    def pgpu_cmd(self):
        if self.at_least(*SINCE["fmt_suffix"]):
            return "sinfo -h -N -O '" + ",".join(f"{f}:0|" for f in PGPU_FIELDS[:-1]) + f",{PGPU_FIELDS[-1]}:0'"
        # 老版本不认 | 后缀：每列给足宽度（这几列的值里都没有空格），再把空白换成 |
        return ("sinfo -h -N -O '" + ",".join(f"{f}:300" for f in PGPU_FIELDS) + "'"
                " | awk -v OFS='|' '{$1=$1; print}'")

    def parse_version(self, sections):
        m = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", " ".join(sections.get("VERSION", [])))
        return tuple(int(x) for x in m.groups() if x is not None) if m else None

    def required_sections(self):
        return {"SQUEUE", "SACCT"} if self.has("history") else {"SQUEUE"}

    def optional_sections(self):
        # 比如 bluebear：sinfo 报 slurm_load_node: Access/permission denied
        return {"VERSION", "PART", "PINFO", "PGPU", "SDIAG", "SACCT_EFF", "SSHARE", "SPRIO_W", "SPRIO", "PDREASON"}

    def unavailable(self, stderr, failed):
        # 没装 slurmdbd（AccountingStorageType=accounting_storage/none，比如工作站上的单机 Slurm）：
        #   sacct: "Slurm accounting storage is disabled"
        #   sacctmgr / sshare: "not running a supported accounting_storage plugin (accounting_storage/none)"
        # 只认这种明确的"没开"，"Unable to connect to slurmdbd" 这类可能是临时故障，不算
        off = {}
        if failed & {"SACCT", "ASSOC", "QOS"} and NO_ACCOUNTING.search(stderr):
            why = ("没开作业记账（没有 slurmdbd）：看不到已结束作业的结果和 QoS 限额，"
                   "从队列里消失的作业只能记为状态未知",
                   "job accounting is off (no slurmdbd): no results for finished jobs and no QoS limits; "
                   "jobs that leave the queue are shown as state unknown")
            off.update({"history": why, "qos_info": why})
        if failed & {"SPRIO", "SPRIO_W"} and NO_MULTIFACTOR.search(stderr):
            off["fairshare"] = ("优先级插件是 priority/basic（先到先得），没有 fairshare / 优先级分项",
                                "priority plugin is priority/basic (first come, first served): "
                                "no fairshare or priority factors")
        return off

    def parse_jobs(self, sections, prev_jobs):
        name = self.cluster["name"]
        hist = parse_sacct(sections.get("SACCT", []), name)
        active = parse_squeue(sections.get("SQUEUE", []), name)
        jobs = {}
        if active or "SQUEUE" in sections:
            # sacct 里排队中的 array 合并记录（123_[5-100]）范围可能和 squeue 的写法 / 时刻对不上，
            # 现在在队列里的以 squeue 为准
            hist = {k: v for k, v in hist.items() if "[" not in k or k in active}
        for jid in list(hist) + [j for j in active if j not in hist]:
            rec = dict(hist.get(jid, {}))
            # squeue(活跃)覆盖 sacct(历史)，但不拿空值覆盖（比如 sacct 才有的 end）
            rec.update({k: v for k, v in active.get(jid, {}).items() if v not in ("", [])})
            rec["live"] = jid in active
            rec.setdefault("deps", [])
            jobs[jid] = rec
        apply_efficiency(jobs, sections.get("SACCT_EFF", []))
        return jobs

    def parse_sched_stats(self, sections):
        """sdiag：{"bf_depth": 回填上一轮测了几个 job, "bf_depth_try": ..., "queue_len": 队列长度}"""
        out, seen_bf = {}, False
        for line in sections.get("SDIAG", []):
            m = re.search(r"Last (depth cycle(?: \(try sched\))?|queue length):\s*(\d+)", line)
            if not m:
                continue
            k = {"depth cycle": "bf_depth", "depth cycle (try sched)": "bf_depth_try"}.get(m.group(1), "queue_len")
            if k == "queue_len" and "queue_len" in out:
                k = "bf_queue_len"  # 第二个 queue length 在 Backfilling stats 里
            out[k] = int(m.group(2))
        return out or None

    def parse_load(self, sections):
        """'  3506 freecpu|cpu|PENDING' -> {"freecpu": {"running": 0, "pending": 3506}}"""
        return parse_load(sections.get("LOAD", []), by="qos")

    def parse_combo_load(self, sections):
        return parse_load(sections.get("LOAD", []), by="combo")

    def parse_partitions(self, sections):
        """scontrol（规则、总数，顺序以它为准）+ sinfo（已用 / 空闲）；两个都拿不到返回 None"""
        rows = {}
        for line in sections.get("PINFO", []):
            kv = dict(tok.split("=", 1) for tok in line.split() if "=" in tok)
            name = kv.get("PartitionName")
            if not name:
                continue
            allow = kv.get("AllowQos", "ALL")
            rows[name] = {
                "name": name, "default": kv.get("Default") == "YES",
                "avail": kv.get("State", "").lower(),
                "time_limit": "infinite" if kv.get("MaxTime") == "UNLIMITED" else kv.get("MaxTime", ""),
                "nodes": {"total": int(kv["TotalNodes"])} if kv.get("TotalNodes", "").isdigit() else None,
                "cpus": {"total": int(kv["TotalCPUs"])} if kv.get("TotalCPUs", "").isdigit() else None,
                "allow_qos": None if allow in ("ALL", "") else allow.split(","),
                "allow_accounts": None if kv.get("AllowAccounts", "ALL") in ("ALL", "") else kv["AllowAccounts"].split(","),
                "deny_qos": [] if kv.get("DenyQos", "") in ("", "(null)") else kv["DenyQos"].split(","),
                "part_qos": "" if kv.get("QoS", "N/A") == "N/A" else kv["QoS"],
            }
            # GPU 总数（TRES=...,gres/gpu=44）：不让用 sinfo 的集群（bluebear）只有这个；有 sinfo 每节点数据时下面会覆盖
            m = re.search(r"(?:^|,)gres/gpu=(\d+)", kv.get("TRES", ""))
            if m and int(m.group(1)):
                rows[name]["gpus"] = {"total": int(m.group(1))}
        for line in sections.get("PART", []):
            parts = line.split("|")
            if len(parts) != 5:
                continue
            name, avail, limit, nodes, cpus = parts
            name, default = name.rstrip("*"), name.endswith("*")
            row = rows.setdefault(name, {"name": name, "allow_qos": None, "deny_qos": [], "part_qos": ""})
            row.update({"default": default or row.get("default", False), "avail": avail,
                        "time_limit": limit or row.get("time_limit", "")})
            # sinfo 有已用 / 空闲就用 sinfo 的，没有就保留 scontrol 的总数
            row["nodes"] = split_counts(nodes) or row.get("nodes")
            row["cpus"] = split_counts(cpus) or row.get("cpus")
        # 有每节点的数据：节点 / 核数按每节点重算（维护中、留给别人的不算空闲）
        for name, e in cpu_counts(sections.get("PGPU", [])).items():
            if name in rows and rows[name].get("cpus") is not None and e["cpus"]["total"]:
                rows[name].update(e)
        for name, g in gpu_counts(sections.get("PGPU", [])).items():
            if name in rows:
                rows[name]["gpus"] = g
        for name, k in node_kinds(sections.get("PGPU", [])).items():
            if name in rows:
                rows[name]["kinds"] = k
        return list(rows.values()) or None

    def parse_qos_info(self, sections):
        return {"assoc": parse_assoc(sections.get("ASSOC", [])),
                "limits": parse_qos_limits(sections.get("QOS", []))}

    def parse_fairshare(self, sections, jobs):
        return parse_fairshare(sections, jobs)

    def analyze_backlog(self, sections):
        me = (sections.get("ME") or [""])[0]
        return backlog.analyze(sections, me)

    def estimate_job(self, job, model):
        return backlog.estimate_job(job, model)

    def add_worst_case(self, fairshare, model):
        """每个分区的排位 -> 最坏开始时间（backlog.worst_case），画排位条下面的刻度"""
        for p, order in fairshare.get("order", {}).items():
            hours = backlog.worst_case(model, order, p)
            if hours and p in fairshare["partitions"]:
                fairshare["partitions"][p]["worst_h"] = hours


def parse_dependency(dep_raw):
    """squeue 的 %E 字段形如 'afterok:12345(unfulfilled),afterany:12346_*' 或 '(null)'。
    返回 [{"type": "afterok", "id": "12345", "status": "unfulfilled"}, ...]"""
    if not dep_raw or dep_raw.strip() in ("(null)", "", "N/A"):
        return []
    deps = []
    for item in re.split(r"[,?]", dep_raw):
        m = re.match(r"(\w+)(?::(.+?))?(?:\((\w+)\))?$", item.strip())
        if not m:
            continue
        dep_type, ids_str, status = m.group(1), m.group(2) or "", m.group(3) or ""
        ids_str = re.sub(r"\+\d+", "", ids_str)  # after:123+60 里的 +60 是分钟数
        # 123_* / 123 = 整个 array，123_5 = 其中一个 task
        for dep_id in dict.fromkeys(m2.group(1) + (m2.group(2) or "") for m2 in
                                    re.finditer(r"(\d+)(?:(_\d+)|_\*)?", ids_str)):
            deps.append({"type": dep_type, "id": dep_id, "status": status})
        if not ids_str:  # singleton 之类不带 id 的
            deps.append({"type": dep_type, "id": "", "status": status})
    return deps


def bogus_nodes(nnodes, cpus):
    """老版本（19.05）排队中 / 被 hold 的 job 的节点数可能是没意义的数（实测 58253）：比 CPU 数还多就当不知道"""
    try:
        return int(nnodes) > max(int(cpus), 1)
    except (TypeError, ValueError):
        return False


def parse_squeue(lines, cluster_name):
    jobs = {}
    for rec in parse_lines(lines, SQUEUE_FIELDS):
        state = rec["state"]
        jobs[rec["jobid"]] = {
            "id": rec["jobid"],
            "cluster": cluster_name,
            "name": rec["name"],
            "partition": rec["partition"],
            # 没开记账的 Slurm 没有 QoS（squeue 给 (null)）：记成 "-"，概览照样按它分组，8786 里 - 本来就表示空
            "qos": "-" if rec["qos"] in ("", "(null)") else rec["qos"],
            "state": state,
            "time_used": rec["time"],
            "time_limit": rec["timelimit"],
            "nnodes": "" if bogus_nodes(rec["nnodes"], rec["cpus"]) else rec["nnodes"],
            "nodelist": rec["nodelist_reason"] if state in ACTIVE else "",
            "reason": rec["nodelist_reason"].strip("()") if state not in ACTIVE else "",
            "submit": clean_time(rec["submit"]),
            "start": clean_time(rec["start"]),  # PENDING 时是 Slurm 预计的开始时间
            "end": "",
            "cpus": rec["cpus"],
            # GPU 卡数：%b 是每个节点要的（gres/gpu:a100:1），乘节点数
            "gpus": backlog.parse_gpu(rec["tres"])[1] * (int(rec["nnodes"]) if rec["nnodes"].isdigit() else 1),
            "tres": rec["tres"] if rec["tres"] not in ("N/A", "(null)") else "",
            "mem": rec["min_memory"] if rec["min_memory"] not in ("0", "N/A", "") else "",  # 每节点（或每 CPU，带 c）申请的内存
            "workdir": rec["workdir"],
            "priority": rec["priority"],
            "dependency_raw": rec["dependency"] if rec["dependency"] != "(null)" else "",
            "deps": parse_dependency(rec["dependency"]),
            "source": "squeue",
        }
    return jobs


def parse_sacct(lines, cluster_name):
    jobs = {}
    for rec in parse_lines(lines, SACCT_FIELDS):
        jobid = rec["jobid"]
        if "." in jobid:  # 保险起见再过滤一次 step（正常 -X 已经排除）
            continue
        state = rec["state"].split(" ")[0]  # "CANCELLED by 12345" -> "CANCELLED"
        jobs[jobid] = {
            "id": jobid,
            "cluster": cluster_name,
            "name": rec["name"],
            "partition": rec["partition"],
            "qos": rec["qos"],
            "state": state,
            "time_used": rec["elapsed"],
            "time_limit": rec["timelimit"],
            "nnodes": "",
            "nodelist": rec["nodelist"] if rec["nodelist"] != "None assigned" else "",
            "reason": "",
            "submit": clean_time(rec["submit"]),
            "start": clean_time(rec["start"]),
            "end": clean_time(rec["end"]),
            "workdir": rec["workdir"],
            "req_tres": rec["req_tres"],
            "eligible": clean_time(rec["eligible"]),
            "dependency_raw": "",
            "deps": [],
            "source": "sacct",
            "exit_code": rec["exitcode"],  # "退出码:信号"，比如 1:0
        }
    return jobs


def parse_load(lines, by="qos"):
    """'  3506 freecpu|cpu|PENDING' -> 按 QoS（by="qos"）或按 (QoS, 分区)（by="combo"）数 running/pending。
    排队中的 job 的分区可能是 'a,b,c'（哪个先有空位就去哪），按分区数时每个都算一次"""
    load = {}
    for line in lines:
        m = re.match(r"(\d+)\s+(.*)\|(.*)\|(\w+)$", line)
        if not m:
            continue
        count, qos, parts, state = int(m.group(1)), m.group(2), m.group(3), m.group(4)
        for key in ([qos] if by == "qos" else [(qos, p) for p in parts.split(",") if p]):
            entry = load.setdefault(key, {"running": 0, "pending": 0})
            if state == "RUNNING":
                entry["running"] += count
            elif state == "PENDING":
                entry["pending"] += count
    return load


# 节点状态（去掉 * ~ # $ - 之类的后缀）：这些状态的节点新 job 用不了
UNAVAILABLE = {"down", "drain", "drained", "drng", "draining", "fail", "failg", "failing", "maint",
               "inval", "resv", "reserved", "unk", "unknown", "npc", "boot", "futr", "future"}


def node_avail(state):
    """sinfo 的节点状态 -> "down"（用不了：宕机 / drain / 维护 / 预约，带 $ = 在维护预约里）、
    "planned"（机器是好的，但 Slurm 已经把它留给优先级更高的排队 job：后缀 - 或 plnd，23.02 起才有）、"ok"
    """
    s = state.strip().lower()
    base = re.sub(r"[^a-z]", "", s)
    if base in UNAVAILABLE or "$" in s:
        return "down"
    return "planned" if base == "plnd" or s.endswith("-") else "ok"


def gpu_counts(lines):
    """sinfo -N 每节点一行 'node|partition|gres|gres_used|state' -> {分区: {alloc, idle, other, total, by_type: {型号: 同样四个数}}}（按 GPU 卡数）。
    没有 GPU 的分区不出现。宕机 / drain 的节点：还在跑的卡算 alloc，其余算 other"""
    out = {}
    for line in lines:
        f = line.split("|")
        if len(f) < 5:
            continue
        node, part, gres, used, state = (x.strip() for x in f[:5])
        gtype, total = backlog.parse_gpu(gres)
        if not total:
            continue
        busy = min(backlog.parse_gpu(used)[1], total)
        g = out.setdefault(part.rstrip("*"), {"alloc": 0, "idle": 0, "planned": 0, "other": 0, "total": 0})
        # 同一个分区里混着几种卡（Sulis 的 gpulowpri = A100 + L40）：再按卡的型号分开记一份，网页上每种卡一个饼
        t = g.setdefault("by_type", {}).setdefault(gtype or "gpu", {"alloc": 0, "idle": 0, "planned": 0, "other": 0, "total": 0})
        free = {"down": "other", "planned": "planned"}.get(node_avail(state), "idle")
        for x in (g, t):
            x["total"] += total
            x["alloc"] += busy
            x[free] += total - busy
    return out


def cpu_counts(lines):
    """sinfo -N 每节点一行（PGPU 那条）-> {分区: {"nodes": {...}, "cpus": {...}}}，每个都是 alloc / idle / planned / other / total。
    分区汇总（sinfo %F %C）把维护中、预约中、留给别人的节点上的核也算成空闲，所以有每节点的数据时用这个：
    用不了的节点（node_avail = down）空着的核算 other，留给别人的（planned）单独算，剩下的才是真的空闲"""
    out = {}
    for line in lines:
        f = [x.strip() for x in line.split("|")]
        if len(f) < 6:
            continue
        c = split_counts(f[5])
        if not c:
            continue
        a, base = node_avail(f[4]), re.sub(r"[^a-z]", "", f[4].lower())
        e = out.setdefault(f[1].rstrip("*"), {k: {"alloc": 0, "idle": 0, "planned": 0, "other": 0, "total": 0}
                                              for k in ("nodes", "cpus")})
        cpus, nodes = e["cpus"], e["nodes"]
        cpus["total"] += c["total"]
        cpus["alloc"] += c["alloc"]
        cpus["other"] += c["other"]
        cpus[{"down": "other", "planned": "planned"}.get(a, "idle")] += c["idle"]
        nodes["total"] += 1
        nodes["other" if a == "down" else ("planned" if a == "planned" else "idle") if base in ("idle", "plnd") else "alloc"] += 1
    return out


def node_kinds(lines):
    """按每节点核数分类（BlueBEAR 那种 72 核 / 112 核混在一个分区组里）：
    {分区: {核数: {"nodes", "idle", "mix", "alloc", "down", "cpus_idle", "cpus_total"}}}"""
    out = {}
    for line in lines:
        f = [x.strip() for x in line.split("|")]
        if len(f) < 6:
            continue
        c = split_counts(f[5])
        if not c:
            continue
        st = re.sub(r"[^a-z]", "", f[4].lower())
        st = "down" if node_avail(f[4]) == "down" or st == "plnd" else st   # plnd 在这里照旧算 down（8786 /capacity 的口径不变）
        k = out.setdefault(f[1].rstrip("*"), {}).setdefault(c["total"], {"nodes": 0, "idle": 0, "mix": 0, "alloc": 0, "down": 0,
                                                                        "cpus_idle": 0, "cpus_total": 0})
        k["nodes"] += 1
        k["cpus_total"] += c["total"]
        if st == "down":
            k["down"] += 1
        else:
            k["cpus_idle"] += c["idle"]
            k["idle" if st == "idle" else "mix" if st == "mix" else "alloc"] += 1
    return out


def parse_secs(s):
    """'4-19:35:26' / '1:02:03' / '05:26' / '00:00.001' -> 秒；看不懂 -> None"""
    m = re.fullmatch(r"(?:(\d+)-)?(?:(\d+):)?(\d+):(\d+)(?:\.\d+)?", (s or "").strip())
    if not m:
        return None
    d, h, mi, se = (int(x) if x else 0 for x in m.groups())
    if m.group(2) is None and m.group(1) is None:  # MM:SS
        return mi * 60 + se
    return ((d * 24 + h) * 60 + mi) * 60 + se


def parse_mem_mb(s):
    """'16097708K' / '3.5G' / '152000M' / '180G' -> MB"""
    m = re.fullmatch(r"([\d.]+)([KMGT]?)[cn]?", (s or "").strip(), re.I)
    if not m:
        return None
    return float(m.group(1)) * {"": 1 / 1024 / 1024, "K": 1 / 1024, "M": 1, "G": 1024, "T": 1024 * 1024}[m.group(2).upper()]


def apply_efficiency(jobs, lines):
    """sacct（不带 -X）的 JobID|TotalCPU|MaxRSS|AllocCPUS：给结束了的 job 加
    cpu_eff（CPU 时间 / (用时 × 核数)，开了超线程的机器上满载也只有约 50%）、max_rss_mb、mem_req_mb、mem_eff"""
    eff = {}
    for line in lines:
        f = line.split("|")
        if len(f) != 4:
            continue
        jid, base = f[0], f[0].split(".")[0]
        e = eff.setdefault(base, {"cpu": None, "rss": 0.0, "alloc": None})
        if jid == base:
            e["cpu"], e["alloc"] = parse_secs(f[1]), int(f[3]) if f[3].isdigit() else None
        rss = parse_mem_mb(f[2])
        if rss:
            e["rss"] = max(e["rss"], rss)
    for jid, j in jobs.items():
        e = eff.get(jid)
        if not e or j.get("state") in ACTIVE or j.get("state") in PENDING:
            continue
        el = parse_secs(j.get("time_used"))
        if e["cpu"] is not None and e["alloc"] and el:
            j["cpu_eff"] = round(e["cpu"] / (el * e["alloc"]), 3)
        if e["rss"]:
            j["max_rss_mb"] = round(e["rss"])
        m = re.search(r"mem=([\d.]+[KMGT]?)", j.get("req_tres") or "")
        req = parse_mem_mb(m.group(1)) if m else None
        if req:
            j["mem_req_mb"] = round(req)
            if e["rss"]:
                j["mem_eff"] = round(e["rss"] / req, 3)


def split_counts(s):
    """sinfo 的 'A/I/O/T' -> {"alloc", "idle", "other", "total"}"""
    vals = s.split("/")
    if len(vals) != 4 or not all(v.isdigit() for v in vals):
        return None
    return dict(zip(("alloc", "idle", "other", "total"), map(int, vals)))


def parse_assoc(lines):
    names = []
    for line in lines:
        for q in line.split(","):
            q = q.strip()
            if q and q not in names:
                names.append(q)
    return names


def parse_qos_limits(lines):
    limits = {}
    for rec in parse_lines(lines, QOS_LIMIT_FIELDS):
        limits[rec.pop("name")] = rec
    return limits


def num(v):
    """空 / inf / nan -> None（inf 写进 JSON 会变成 Infinity，浏览器解析不了，整个页面挂掉）"""
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def not_competing(reason):
    """排队但现在不参与排序的：等依赖、被 hold、还没到开始时间"""
    return reason.startswith("Dependency") or "held" in reason.lower() or reason == "BeginTime"


def prio_hist(prios, bins=24):
    """别人优先级的分布（网页画直方图用）：对数刻度等宽的 bins 个格子
    {"edges": [bins+1 个边界], "counts": [bins 个数]}"""
    lo, hi = max(min(prios), 1), max(max(prios), 2)
    if hi <= lo:
        hi = lo + 1
    a, b = math.log(lo), math.log(hi)
    counts = [0] * bins
    for p in prios:
        counts[min(int((math.log(max(p, lo)) - a) / (b - a) * bins), bins - 1)] += 1
    return {"edges": [round(math.exp(a + (b - a) * k / bins)) for k in range(bins + 1)], "counts": counts}


def parse_fairshare(sections, jobs):
    accounts = [{**{k: num(v) for k, v in rec.items()}, "account": rec["account"], "user": rec["user"]}
                for rec in parse_lines(sections.get("SSHARE", []), SSHARE_FIELDS)]
    weights = {}
    for line in sections.get("SPRIO_W", []):
        vals = line.split("|")
        if len(vals) == len(PRIO_FACTORS) and all(v.strip().isdigit() or not v.strip() for v in vals):
            weights = {k: int(v) for k, v in zip(PRIO_FACTORS, vals) if v.strip()}
    rows = parse_lines(sections.get("SPRIO", []), SPRIO_FIELDS)
    if not accounts and not rows:
        return None
    for r in rows:
        for k in ["priority"] + PRIO_FACTORS:
            r[k] = int(num(r[k]) or 0)
    mine = {jid for jid, j in jobs.items() if j["state"] in PENDING}
    me = {a["user"] for a in accounts} | {r["user"] for r in rows if r["jobid"] in mine}
    idle = {line.split("|", 1)[0] for line in sections.get("PDREASON", [])
            if "|" in line and not_competing(line.split("|", 1)[1])}

    # 别人参与排序的 job：每个分区按 (优先级高, jobid 小) 排好；每个用户在每个分区最靠前的位置
    queue, best, users, order = {}, {}, {}, {}
    for r in rows:
        if r["user"] in me:
            continue
        users[r["user"]] = max(users.get(r["user"], 0), r["fairshare"])
        if r["jobid"] in idle:
            continue
        key = (-r["priority"], sort_jobid(r["jobid"]))
        queue.setdefault(r["pname"], []).append(key)
        order.setdefault(r["pname"], []).append((key, r["jobid"]))
        b = best.setdefault(r["pname"], {})
        b[r["user"]] = min(b.get(r["user"], key), key)
    for keys in queue.values():
        keys.sort()

    out = {}
    for r in rows:
        if r["jobid"] not in mine:
            continue
        e = out.setdefault(r["jobid"], {"priority": r["priority"], "qos_name": r["qos_name"],
                                        "factors": {k: r[k] for k in PRIO_FACTORS}, "parts": {}})
        p, key = r["pname"], (-r["priority"], sort_jobid(r["jobid"]))
        e["parts"][p] = {"priority": r["priority"], "ahead": bisect_left(queue.get(p, []), key),
                         "users_ahead": sum(1 for k in best.get(p, {}).values() if k < key),
                         "competing": len(queue.get(p, []))}
        if r["priority"] > e["priority"]:  # 分区因子不同时各分区优先级不一样，记最高的那个
            e.update(priority=r["priority"], factors={k: r[k] for k in PRIO_FACTORS})
    my_fs = max([r["fairshare"] for r in rows if r["user"] in me] or [0])
    if not my_fs and weights.get("fairshare"):   # 我没有排队的 job：用 sshare 的 FairShare 系数 × 权重
        my_fs = round(max([a.get("fairshare") or 0 for a in accounts if a.get("user")] or [0]) * weights["fairshare"])
    # 每个分区别人参与排序的 job：几个、几个人、优先级中位数（和你的比）
    parts = {p: {"competing": len(keys), "users": len(best[p]), "median": -keys[len(keys) // 2][0],
                 "hist": prio_hist([-k[0] for k in keys])}
             for p, keys in queue.items()}
    # 假如现在新交一个：优先级估计 = 我在这个分区排队的 job 去掉排队时长那一项（新 job 是 0）；没有的话
    # = 我的 fairshare 分 + 这个分区里别人 job 除 fairshare 和排队时长以外各项的中位数（QoS、分区因子……）。
    # 排在它前面的 = 别人参与排序的 job 里优先级比它高的（网页上金色填充的快慢）
    by_part, new_job = {}, {}
    for r in rows:
        by_part.setdefault(r["pname"], []).append(r)
    for p, rs in by_part.items():
        mine_p = [r["priority"] - r["age"] for r in rs if r["user"] in me]
        rest = sorted(r["priority"] - r["fairshare"] - r["age"] for r in rs if r["user"] not in me)
        est = max(mine_p) if mine_p else my_fs + (rest[len(rest) // 2] if rest else 0)
        new_job[p] = {"priority": est, "ahead": bisect_left(queue.get(p, []), (-est,))}
    # 排队实际看什么：排队中参与排序的别人的 job 之间，每一项分数差多少（标准差），占各项之和的比例。
    # 比配置的权重准：比如大家的 QoS 分都一样时，QoS 权重再大也不影响谁先谁后。job 太少时给 None（网页上退回按权重）
    pool = [r for r in rows if r["user"] not in me and r["jobid"] not in idle]
    order_by = None
    if len(pool) >= 3:   # 看不到别人 job 的集群（只有自己的）不算：自己 job 之间的差别说明不了排队
        sd = {}
        for k in PRIO_FACTORS:
            v = [r[k] for r in pool]
            m = sum(v) / len(v)
            sd[k] = (sum((x - m) ** 2 for x in v) / len(v)) ** 0.5
        tot = sum(sd.values())
        if tot > 0:
            order_by = sorted(([k, round(x / tot, 3)] for k, x in sd.items() if x > 0), key=lambda kv: -kv[1])
    return {"accounts": accounts, "weights": weights, "sees_others": bool(users), "order_by": order_by,
            "users": {"with_pending": len(users), "higher_fairshare": sum(v > my_fs for v in users.values()),
                      "my_fairshare_points": my_fs},
            "partitions": parts, "jobs": out, "new_job": new_job,
            "order": {p: [jid for _, jid in sorted(v)] for p, v in order.items()}}  # 给 worst_case 用，app.py 用完删掉
