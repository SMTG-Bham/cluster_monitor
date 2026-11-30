"""
调度系统的抽象基类
==================
Backend（app.py）只管 SSH、缓存、合并结果、给前端的数据；每种调度系统
（Slurm / SGE / 以后的 PBS）要跑什么命令、怎么解析输出，都在 Scheduler 的子类里。

统一用 Slurm 的词汇，这样前端、waitlog、backlog 都不用管是哪种调度系统：
- 状态：RUNNING / PENDING / COMPLETED / FAILED / CANCELLED / TIMEOUT ...
- "qos"：QoS 面板按它分组。Slurm 是 QoS，SGE 是 project（Free / Gold ...）
- "partition"：Slurm 的分区；SGE 用并行环境（mpi-w12a），没有就用队列名
- 时间：集群本地时间字符串 YYYY-MM-DDTHH:MM:SS

功能（FEATURES）：子类声明自己能做到什么，集群做不到的在 config.yaml 里用
`disable: [...]` 关掉（比如 bluebear 看不到别人的 job → disable: [cluster_load]；
不写也行，Backend 发现"全集群"数字和你自己的一样时会自动当成看不到）。
- history       已经结束的 job（sacct / SGE accounting 文件）
- cluster_load  所有用户在每个 QoS 上的 运行/排队 数
- qos_info      能用哪些 QoS 和它们的限额（sacctmgr）
- backlog       排队积压估计（backlog.py，要看到全集群的 job 和分区）
- est_start     调度器自己估计的开始时间
- partition_info 每个分区的节点 / CPU 用量、时限、允许哪些 QoS（sinfo / scontrol）
- fairshare     你的 fairshare、优先级各项、排队的 job 前面还有多少（sshare / sprio）
"""

import fnmatch
import re
import shlex
from abc import ABC, abstractmethod

ACTIVE = {"RUNNING", "COMPLETING", "CONFIGURING"}
PENDING = {"PENDING", "SUSPENDED", "REQUEUED", "REQUEUE_HOLD", "RESV_DEL_HOLD"}

ALL_FEATURES = {"history", "cluster_load", "qos_info", "backlog", "est_start", "partition_info", "fairshare"}


class Scheduler(ABC):
    kind = ""            # config.yaml 里 scheduler: 的值
    qos_label = "QoS"    # 前端 QoS 面板的列名
    PARTITION_LOAD = False  # parse_combo_load 能给出全集群按 QoS × 分区的数字
    HISTORY_SECTION = ""    # 历史记录（已结束的 job）是 steps() 里的哪一段
    FEATURES = frozenset()
    # 排队原因是这些（通配符）时，自己 release 一下就可能开始（比如节点临时下线造成的 BadConstraints）
    RELEASABLE = ()
    RELEASE_COMMAND = ""  # {ids} = 空格分开，{ids_csv} = 逗号分开；config.yaml 里 release_command 可以改

    def __init__(self, cluster, config):
        self.cluster = cluster
        self.config = config
        disabled = set(cluster.get("disable") or [])
        # 旧的写法：backlog: false / show_cluster_load: false（全局或单个集群）
        if not cluster.get("backlog", config.get("backlog", True)):
            disabled.add("backlog")
        if not cluster.get("show_cluster_load", config.get("show_cluster_load", True)):
            disabled.add("cluster_load")
        self.features = set(self.FEATURES) - disabled

    def has(self, feature):
        return feature in self.features

    # 调度器版本（tuple，比如 (19, 5, 5)）：Backend 从上一次刷新的 VERSION 段记下来，steps() 按它挑命令写法。
    # 不知道版本时（重启后第一次刷新）用老写法，新旧版本都能跑
    version = None

    def at_least(self, *v):
        return self.version is not None and tuple(self.version) >= v

    def parse_version(self, sections):
        """从刷新输出里读出版本 tuple；不支持就返回 None"""
        return None

    # ---------------- 子类必须实现 ----------------
    @abstractmethod
    def steps(self, want):
        """这次 SSH 要跑的命令 [(SECTION, cmd), ...]，SECTION 全大写。
        want: {"history_hours": int, "load": bool, "qos_info": bool, "backlog": bool,
               "partition_info": bool, "fairshare": bool}
        （load / qos_info / backlog / partition_info / fairshare 只在 has() 为真时才会是 True）"""

    @abstractmethod
    def required_sections(self):
        """这些段全都失败 = 这次刷新失败（比如 squeue 和 sacct 都跑不了）"""

    @abstractmethod
    def parse_jobs(self, sections, prev_jobs):
        """返回 {jobid: job dict}：当前在队列里的 + 最近结束的。
        prev_jobs：上一次成功的结果，用来补上这次拿不到的信息（比如 SGE 的历史记录里没有工作目录）。

        job dict 的字段（没有的留空字符串）：
          id cluster name partition qos state time_used time_limit nnodes nodelist reason
          submit eligible start end cpus tres req_tres workdir priority
          dependency_raw deps=[{"type","id","status"}] source live
        live=True 表示这条来自当前队列（squeue/qstat），False 表示来自历史记录；
        排队中的 job，start 是调度器自己估计的开始时间（没有就空）。"""

    # ---------------- 可选：有对应功能才需要 ----------------
    def parse_load(self, sections):
        """{qos: {"running": n, "pending": n}}"""
        return {}

    def parse_combo_load(self, sections):
        """全集群按 QoS × 分区：{(qos, 分区): {"running": n, "pending": n}}
        （排队中的 job 可以同时排在好几个分区，每个都算）"""
        return {}

    def parse_partitions(self, sections):
        """[{"name", "default", "avail", "time_limit",
             "nodes": {alloc, idle, other, total} 或只有 {total}, "cpus": 同上,
             "allow_qos": [允许的 QoS] 或 None（ALL / 不知道）, "deny_qos": [...],
             "part_qos": 分区自己的 QoS（限额对这个分区里所有 job 生效）}]；拿不到返回 None"""
        return None

    def optional_sections(self):
        """失败了也不在页面上报错的段（比如有的集群不让用 sinfo，卡片里会说明）"""
        return set()

    def unavailable(self, stderr, failed):
        """从这次刷新的报错里认出集群根本做不到的功能（不是临时故障），返回 {feature: (zh, en) 说明}。
        Backend 会在这个集群上关掉它们（到重启为止），不再跑那些命令，只在卡片上留一条说明。"""
        return {}

    def parse_qos_info(self, sections):
        """{"assoc": [能用的 QoS], "limits": {qos: {max_jobs_pu, max_submit_pu, max_wall, max_tres_pu}}}"""
        return {"assoc": [], "limits": {}}

    def parse_fairshare(self, sections, jobs):
        """{"accounts": [你的 sshare 行], "weights": {因子: 权重}, "sees_others": bool,
            "users": {有排队 job 的用户数, fairshare 比你高的有几个},
            "jobs": {jobid: 你排队中的 job 的优先级、各项、每个分区前面还有几个}}；拿不到返回 None"""
        return None

    def releasable(self, reason):
        """排队原因是"被挂起"、用户自己 release 一下就能跑的（JobHeldUser、BadConstraints ……）"""
        return bool(reason) and any(fnmatch.fnmatchcase(reason, p) for p in self.RELEASABLE)

    def release_command(self, reason, ids):
        """reason 是用户自己能放出来的，返回放出命令（一条，所有 job），否则 None"""
        tpl = self.cluster.get("release_command") or self.config.get("release_command") or self.RELEASE_COMMAND
        if not tpl or not ids or not self.releasable(reason):
            return None
        # array 的排队记录 123_[5-100] 带方括号，要加引号免得被 shell 当成通配符
        q = [shlex.quote(i) if "[" in i else i for i in ids]
        return tpl.format(ids=" ".join(q), ids_csv=shlex.quote(",".join(ids)) if any("[" in i for i in ids)
                          else ",".join(ids))

    def parse_sched_stats(self, sections):
        """调度器统计（Slurm 的 sdiag）；没有就 None"""
        return None

    def analyze_backlog(self, sections):
        """返回 (给前端的 result, 给 estimate_job 用的 model)"""
        raise NotImplementedError

    def estimate_job(self, job, model):
        return None

    def add_worst_case(self, fairshare, model):
        """在 fairshare["partitions"][p] 里加 worst_h（排位 -> 最坏开始时间）；做不到就什么都不做"""


# ---------------- 子类共用的小工具 ----------------
def clean_time(v):
    return "" if v in ("N/A", "Unknown", "None", "NONE", "", None) else v


def fmt_duration(seconds):
    """秒 -> Slurm 风格的 [D-]HH:MM:SS"""
    try:
        s = int(float(seconds))
    except (TypeError, ValueError):
        return ""
    if s < 0:
        return ""
    d, s = divmod(s, 86400)
    h, s = divmod(s, 3600)
    m, s = divmod(s, 60)
    return f"{d}-{h:02d}:{m:02d}:{s:02d}" if d else f"{h:02d}:{m:02d}:{s:02d}"


def parse_lines(lines, fields, sep="|"):
    """'a|b|c' 一行一条 -> [dict]，字段数不对的行跳过（登录脚本打印的杂七杂八）"""
    out = []
    for line in lines:
        parts = line.split(sep)
        if len(parts) == len(fields):
            out.append(dict(zip(fields, parts)))
    return out


def waiting_on_dependency(j):
    """排队中、但还在等前置 job（Slurm 的 Dependency / SGE 的 'Dependency (hqw)'）：
    前置 job 结束之前排到队头也不会开始，不算真正在排队"""
    return (j.get("reason") or "").strip("()").startswith("Dependency") or any(
        d.get("status") == "unfulfilled" for d in j.get("deps", []))


def dependency_sides(jobs):
    """等依赖的排队 job 分两边：顺着依赖链往上找到不等依赖的前置 job（根），
    根在跑 -> "run"（前置跑完就轮到它），根还在排队 / 找不到 -> "queue"。
    依赖好几个的，只要有一个根在排队就算 "queue"。返回 {jobid: "run" | "queue"}"""
    out = {}

    def side(jid, seen):
        if jid in out:
            return out[jid]
        j = jobs[jid]
        deps = [d for d in j.get("deps", []) if d.get("id")]
        todo = [d for d in deps if d.get("status") == "unfulfilled"] or deps
        res = "run" if todo else "queue"
        for d in todo:
            targets = [] if d["id"] in seen else dep_targets(jobs, d["id"])
            # 指向 array：已经结束的 task 不用管，看还没结束的；全都结束了却还没满足 = 永远等不到
            live = [t for t in targets if jobs[t]["state"] in ACTIVE | PENDING] if len(targets) > 1 else targets
            r = "run" if live else "queue"
            for tid in live:
                t = jobs[tid]
                if t["state"] in ACTIVE:
                    continue
                if t["state"] in PENDING and waiting_on_dependency(t) and tid not in seen:
                    r = side(tid, seen | {jid})
                else:  # 前置在排队；或者已经结束了却还没满足（afterok 遇到失败，永远等不到）
                    r = "queue"
                if r == "queue":
                    break
            if r == "queue":
                res = "queue"
                break
        out[jid] = res
        return res

    for jid, j in jobs.items():
        if j["state"] in PENDING and waiting_on_dependency(j):
            side(jid, frozenset())
    return out


def sort_jobid(jid):
    m = re.match(r"(\d+)", jid)
    return int(m.group(1)) if m else 0


# ---------------- job array ----------------
# Slurm：排队中的 task 合成一条 '123_[5-100%10]' / '123_[1,3,7-9]'，开始后各自是 '123_5'
# SGE：排队中的 '123_[5-100:1]'（qstat 的 tasks 字段），在跑的 '123_5'
ARRAY_RANGE = re.compile(r"^(\d+)_\[(.+)\]$")


def base_jid(jid):
    """'123_4' / '123_[5-10]' -> '123'（array job 的各个 task 算同一个 job）"""
    m = re.match(r"(\d+)", jid or "")
    return m.group(1) if m else (jid or "")


def array_tasks(jid):
    """一条记录代表几个 task：'123_[1-100%10]' -> 100，'123_[1,3,5-7]' -> 5，
    '123_[1-99:2]' -> 50；普通 job / 单个 task -> 1。认不出来的也算 1"""
    m = ARRAY_RANGE.match(jid or "")
    if not m:
        return 1
    n = 0
    for part in m.group(2).split("%")[0].split(","):
        rng, _, step = part.partition(":")
        a, _, b = rng.partition("-")
        try:
            a, b, step = int(a), int(b or a), int(step or 1)
        except ValueError:
            return max(n, 1)
        if b >= a and step > 0:
            n += (b - a) // step + 1
    return max(n, 1)


def ntasks(j):
    return j.get("n_tasks") or array_tasks(j.get("id", ""))


def dep_targets(jobs, dep_id):
    """依赖指向的 job：有这个 id 就是它；指向整个 array（'123'）或者还没展开的 task 时，
    返回这个 array 现在能看到的所有记录（各个 task + 排队中的合并记录）"""
    if dep_id in jobs:
        return [dep_id]
    base = base_jid(dep_id)
    return [jid for jid in jobs if jid != dep_id and base_jid(jid) == base and "_" in jid]
