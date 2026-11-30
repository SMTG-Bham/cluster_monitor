"""
8786 给 agent 用的输出（TSV / JSON）
=====================================
设计是和 LPS 巡检会话商量出来的：
- 第一行固定：`# <endpoint> generated=<ISO> <集群>=ok(age 12m)|STALE(age 41h: 原因) ...`，先看能不能信
- 第二行：`#` 开头的列名（列名固定）；正文 TSV，一行一条，不对齐、不截断，空值 `-`
- 最后一行可以有 `# summary: ...`
- ?fmt=json 给 jq；?fmt=text 是以前给人看的对齐格式（textview.py）
- 默认只有我的 job（别人的只出现在计数里）；默认不管网页上的隐藏 / 折叠，?respect_view=1 才管
"""

import fnmatch
import json
import math
import re
from datetime import datetime, timedelta, timezone

import hpcjobs  # 额度 / 分区的算法（和网页、命令行同一份）

ACTIVE = {"RUNNING", "COMPLETING", "CONFIGURING"}
PEND = {"PENDING", "SUSPENDED", "REQUEUED", "REQUEUE_HOLD", "RESV_DEL_HOLD"}
ENDED_BAD = {"FAILED", "OUT_OF_MEMORY", "NODE_FAIL", "BOOT_FAIL", "DEADLINE", "PREEMPTED"}

GUIDE = """# HPC Job Dashboard — 8786 agent API（给 Claude 的说明）
In short: read-only plain-text (TSV) view of the user's Slurm/SGE jobs on several HPC clusters, as of the dashboard's
last refresh. Check line 1 for data age, line 2 for column names; GET /status first, then /dirs, /jobs, /attention.

这是用户本机的 HPC 作业看板（young / bluebear / sulis / old 等集群）的纯文本接口，数据是 dashboard 上次刷新时
ssh 抓的 squeue / sacct / sinfo。只读，查询不会登录集群。地址：http://127.0.0.1:8786（curl -s 就行）。

## 快速上手（第一次来，按这个顺序）
1. curl -s localhost:8786/status      —— 先看各集群数据新不新、用户大概有多少 job
     # status generated=2026-11-29T21:12:33+00:00 young=ok(age 78m) bluebear=STALE(age 41h: Connection closed) ... help=GET /help
     #cluster  state  data_age_min  stale_reason  my_run  my_pend_real  my_dep  my_held  my_never  visible
     young     ok     78            -             15      19            66      174      0         yes
   读法：young 数据是 78 分钟前的；用户在跑 15 个、真正排队 19 个、66 个在等前置 job、174 个被挂起。
   某个集群 STALE / NEED_2FA：它的数据是旧的，涉及它的结论都要说明"数据截至 <时间>"。
2. curl -s "localhost:8786/attention"  —— 有没有要处理的事（挂起、失败、超时没续、双交该撤、哪里该补交）
     HELD  young  131581,...(174 jobs; full=1)  <目录>  JobHeldUser  scontrol release 120078,...
   读法：第一列是类型，最后一列是建议的动作（命令要在对应集群上跑；撤作业、放作业之前先和用户确认）。
3. 用户问到某个目录 / 某批计算：curl -s "localhost:8786/dirs?path=<目录子串>"，要明细再 /jobs?path=<子串>
     unconstrained/021_5_0_2_1_shift0.13  bluebear,sulis  2  -  63323995|2307384  63323997|2307882  5  PD1,DEP3,H1  <完整路径>
   读法：这个计算在 bluebear 和 sulis 各有一条依赖链（两边都排着，没开始），链头 / 链尾 job id 用 | 分开对应。
4. 想看给人看的版本：任意接口加 ?fmt=text；要给 jq：?fmt=json。
用 awk / cut 处理时按 tab 分列（列名在第二行，第一个字段前有 #）。

## 先看第一行
每个回答第一行是 `# <endpoint> generated=... <集群>=ok(age 12m) | STALE(age 41h: 原因) | NEED_2FA(...)`。
- age 太大或 STALE / NEED_2FA：这个集群的数据是旧的，不要当成现状下结论；告诉用户，或者 POST /refresh?cluster=<集群>。
- 刷新由 dashboard 用 ssh 去拉；需要 2FA 的集群只有在 2FA 有效期内才拉得到，拉不到会标 NEED_2FA。
  不要为了"刷新"自己去 ssh 登录这些集群（会触发 2FA），交给用户。
- 刷新要几十秒到几分钟：POST /refresh 默认等刷完再返回；?wait=0 不等。同一个集群 2 分钟内只真的连一次
  （太频繁的会跳过，第一行 `# refresh:` 写明 refreshed / skipped），别在循环里刷。
- 也可以自己 ssh 去集群查（squeue / sacct / 看文件），但顺序是：先用这里看整体（/status → /dirs、/attention、/jobs），
  确实需要更新或更细的信息时再去集群上查具体的东西。要不要登录需要 2FA 的集群，按用户的规矩来。

## 预计时间都不准，不要当硬依据
start_est（Slurm 自己估的开始时间，常常是 Unknown 或一直往后推）、ml_start / /suggest 的等待时间（本机小模型
按历史估的，误差常常是几倍）、积压估计，都只是粗略参考：可以用来比较"哪边可能更快"，不要据此下确定结论、
排时间表或者撤掉作业。要判断已经发生的事，看 state / start / end / exit 这些实际记录。

## 格式
第二行是 `#` 开头的列名，正文 TSV（一行一条、不截断、空值 `-`），最后可能有 `# summary:`。
?fmt=json 给 jq，?fmt=text 是给人看的旧格式。默认只列用户自己的 job。

## 状态（state 列）
RUNNING 在跑 · PENDING 真正在排队 · DEPEND 在等前置 job（afterany 等）· HELD 被挂起，release 就能排队（附命令）·
NEVER 不会自己开始（依赖失败 / 超分区上限…，要改参数或重交）· 结束的用 sacct 的 COMPLETED / FAILED / TIMEOUT / OUT_OF_MEMORY / CANCELLED …
BadConstraints：Slurm 给了预计开始时间的算 PENDING（常见于分区列表里混了装不下的分区，别的分区照样能跑，release 没用）；
没有预计开始时间的才算 HELD（优先级被设成 0，release 才有用）。
"排队数"一般指 PENDING（不含 DEPEND / HELD / NEVER）。array 的排队记录 123_[5-100] 一行代表多个 task（n 列）。

## 接口
GET /status                       每个集群一行：数据多旧、为什么旧、我在跑 / 真排队 / 等依赖 / 挂起 / 不会开始各几个，
      ssh 记录（连续失败几次、24 小时内失败 / 尝试几次、失败类型 timeout / conn / need_input / cmd、上次成功）
GET /jobs?path=&name=&cluster=&state=&since=&partition=&qos=
      path 工作目录子串（BlueBEAR ~/project 和 /rds/... 两种写法都认）；可以写多次取交集（path=LPS&path=unconstrained）；
      带 * ? 的按通配符匹配（如 path=*/LPS/*/unconstrained/*）。name 名字通配（fnmatch，如 j*_shift0.2*）
      state = active（默认：在跑+排队+等依赖+挂起+不会开始）| running | pending | depend | held | never | ended | failed | all
      since = 6h / 2d：只要这段时间内结束的（配合 state=ended）
GET /dirs?path=&cluster=&key=last2|name|full   按工作目录汇总在跑 / 排队的 job：在哪几个集群、几条依赖链、链头链尾、在跑的。
      key=last2（默认）按目录最后两级合并，三台机器上级目录不同也能对上；key=name 只看最后一级目录名（目录名本身唯一时用）。
      chain_cluster / head / tail / paths 每条链一项，用 | 分开，顺序一致
GET /attention?path=&since=24h&min_queue=10&min_queue_<集群>=N&ignore=sulis:compute&key=   要处理的事，一行一件；
      第一列类型，第三列 data_age_min（涉及集群里最旧的数据，DUAL_STARTED 之类要看它）：
      HELD（附 release 命令）· NEVER · ENDED_TIMEOUT / ENDED_FAILED / ENDED_OOM（只报这个目录在任何集群都没有作业在跑 / 排 /
      等依赖的；双交时另一边在接着跑的不报，full=1 才列成 *_CONTINUED 并写明在哪接着跑）· DUP（同集群同目录 >1 条链）· DUAL_STARTED（跨集群双交，一边已在跑、另一边还在排：附可以撤的 job）·
      IDLE_CAPACITY（某分区我的真排队 < min_queue 而且有我能用上的空闲；只看用过的、网页上没折叠的、账户允许的分区，
      ignore= 或 config 的 ignore_partitions 可以再排除；有排队 job 没有 start_est 时会注明"调度器可能轮不到"）
      ?full=1 展开很长的 id 列表
      NEAR_TIMEOUT（在跑、用了 90% 以上时限、没有续交的 afterany：链会断在这里）·
      PLUGIN（插件对读过的目录报的问题，比如 VASP 在跑但 OUTCAR 很久没写；先 /job/<集群>/<id>?read=1 读一下目录才会有）
GET /plugins                       加载了哪些插件（按计算程序检查工作目录的，见仓库 plugins/README.md）
GET /capacity?cluster=           每个分区一行：节点 idle/mix/alloc/down、空闲 CPU / GPU、按每节点核数分（node_kinds，如 72:idle1/...）、
      我的 在跑 / 真排队、按每个 job 核数分（my_by_cpus，如 72:R3/PD5,112:R2/PD10）；同时申请好几个分区的 job 在每个分区行
      都算一次，multi_part 是这一行里有多少是这种（几行加起来时别重复算）、
      额度（quota=哪个 QoS，quota_scope=qos 表示整个 QoS 跨分区共享、每行重复同一个数，partition 表示分区自己的 QoS；
      quota_unit/lim/run/wait：在跑+排队 vs 上限；lim−run 就是"再能开多少"，如 QOSMaxCpuPerUserLimit 还剩多少）、
      drain_days（按这个上限满额跑，把我在跑 + 排队 + 等依赖的全部跑完至少要几天；按时限算，偏保守）、
      pressure（ok = 额度没满能马上交；full = 满了但 < 3 天能跑完（网页上橙色）；red ≥ 3 天；purple ≥ 10 天）、
      quota_jobs_left（MaxJobsPU）、quota_submit_left（MaxSubmitPU）、can_start_now（空闲里我额度内能马上用上的）、
      bf_depth / queue_len（sdiag：回填每轮测到第几个 job / 队列多长；queue_len 远大于 bf_depth 时排在后面的 job 回填轮不到）
GET /estimate?cluster=&like=<jobid>   或 ?cluster=&partition=a,b&ntasks=40&nodes=1&time_h=24[&gpus=1&qos=&mem=]
      like= 一个已经在排队的 job：直接给它的 squeue 预计开始时间（%S）、排队原因、所在 QoS 额度用了多少（不 ssh）。
      其他情况（假设新交一个，或者照着在跑 / 结束的 job 的申请）在集群上跑 sbatch --test-only（不会提交，ssh 一次，
      每个集群 30 秒内一次）。**test-only 不考虑 QoS 上限（比如 QOSMaxCpuPerUserLimit 已经顶满）和真实排队顺序，
      常常和实际差很远（实测差过一个月），只能粗略比较不同分区，不要据此判断什么时候开始。**
      按任务数（ntasks）问：开超线程的机器 40 个任务会占 80 个 CPU。
GET /why/<集群>/<jobid>           为什么还没开始：第一行 # 结论，下面字段：状态、原因、squeue 预计开始、每个分区的优先级排名、
      QoS 额度用了多少、sdiag 回填深度、分区空闲、依赖在等谁。只用 Slurm 自己的记录（不用 test-only）
GET /job/<集群>/<jobid>[?read=1]  一个 job 的全部信息 + 工作目录（read=1 先去集群上读目录里的文件，最多等 90 秒）
GET /qos?cluster=  /fairshare?cluster=  /suggest?cpus=64&gpus=0&time_h=24&cluster=   （文字格式）
POST /refresh[?cluster=<集群>][&wait=0]
所有接口：?respect_view=1 只看网页上没隐藏的集群 / QoS；?fmt=json | text。

## 常见问题怎么查
- 某个目录现在在哪跑 / 排、链是什么样、有没有双交：GET /dirs?path=<目录子串>
- 哪些要我处理（挂起、失败、超时没续、双交该撤哪边、哪里该补交）：GET /attention?path=<项目子串>
- 过去 6 小时结束了什么、为什么结束：GET /jobs?state=ended&since=6h&path=<子串>
- 某分区真正在排队几个：GET /jobs?state=pending&cluster=<集群>&partition=<分区>（数行数 / 看 n 列），或 /status
- 某个排队的 job 为什么不开始、大概什么时候：GET /why/<集群>/<jobid>
- 新交一个去哪个分区可能快：GET /estimate?cluster=..&partition=..&ntasks=..（test-only，很粗）或 GET /suggest（历史模型，也很粗）
- 某分区还能补交多少、为什么空着却不开始：GET /capacity?cluster=..（quota_*、can_start_now、bf_depth / queue_len）
- 计算有没有出问题：/jobs 最后两列 type（判出来的程序：vasp、lammps…）和 health（ok | warn | error | done: 说明；插件刷新后自动检查在跑 job 的目录，带检查时间；- = 没查过 / 认不出）
- 结束的 job 资源用得怎样：/jobs?state=ended 的 cpu_eff（CPU 时间 /(用时×核数)，开超线程满载约 0.5）、max_rss_mb、mem_eff（峰值/申请）
"""


# ---------------- 小工具 ----------------
def v(x):
    """TSV 单元：None / 空 -> '-'，去掉换行和 tab"""
    if x is None or x == "" or x == []:
        return "-"
    return re.sub(r"[\t\r\n]+", " ", str(x))


def n_t(j):
    return j.get("n_tasks") or 1


def disp_state(j):
    if j["state"] not in PEND:
        return j["state"]
    return "HELD" if j.get("held") else "NEVER" if j.get("never_run") else "DEPEND" if j.get("dep_wait") else "PENDING"


def base_id(jid):
    return str(jid).split("_")[0]


def parse_dur(s):
    """'6h' / '2d' / '90m' / '1.5' (小时) -> timedelta"""
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([mhd]?)\s*", s or "")
    if not m:
        return None
    n = float(m.group(1))
    return timedelta(minutes=n) if m.group(2) == "m" else timedelta(days=n) if m.group(2) == "d" else timedelta(hours=n)


def local_dt(s):
    """集群给的时间（'2026-11-29T19:20:00'，本地时间、不带时区）"""
    try:
        dt = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return dt.astimezone().replace(tzinfo=None) if dt.tzinfo else dt


def age_min(iso):
    try:
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except (TypeError, ValueError, AttributeError):
        return None
    if not dt.tzinfo:
        dt = dt.astimezone()
    return max(0, round((datetime.now(timezone.utc) - dt).total_seconds() / 60))


def fmt_age(m):
    return "-" if m is None else f"{m}m" if m < 120 else f"{m / 60:.0f}h" if m < 72 * 60 else f"{m / 1440:.0f}d"


def cluster_state(c):
    if c.get("never"):
        return "NEVER_FETCHED"
    if c.get("ok"):
        return "ok"
    return "NEED_2FA" if c.get("need_input") else "STALE" if c.get("at") else "ERROR"


def err_text(c):
    e = c.get("error")
    if isinstance(e, dict):
        e = e.get("en") or e.get("zh")
    return re.sub(r"\s+", " ", str(e or "")).strip()


def key_of(path, how="last2"):
    p = (path or "").rstrip("/")
    if not p:
        return ""
    if how == "full":
        return p
    return p.split("/")[-1] if how == "name" else "/".join(p.split("/")[-2:])


def dep_text(j):
    out = []
    for d in j.get("deps") or []:
        out.append(f"{d.get('type')}:{d.get('id')}" + (f"({d['status']})" if d.get("status") and d["status"] != "unfulfilled" else ""))
    return ",".join(out)


# ---------------- 数据选择 ----------------
class View:
    def __init__(self, state, args, cluster_cfg):
        self.state, self.args, self.cfg = state, args, cluster_cfg
        self.respect = args.get("respect_view") in ("1", "true", "yes")
        cs = state.get("clusters") or []
        want = args.get("cluster")
        self.clusters = [c for c in cs if (not want or c["name"] == want)
                         and (not self.respect or c.get("visible") is not False)]
        names = {c["name"] for c in self.clusters}
        hidden = {(c["name"], q) for c in cs for q in (c.get("hidden_qos") or [])} if self.respect else set()
        self.jobs = [j for j in state.get("jobs") or [] if j["cluster"] in names and (j["cluster"], j.get("qos")) not in hidden]

    def path_forms(self, j):
        """工作目录的几种写法：原样 + config 里 path_aliases（{前缀: 另一种前缀}）换过的"""
        p = j.get("workdir") or ""
        forms = [p]
        for a, b in ((self.cfg(j["cluster"]) or {}).get("path_aliases") or {}).items():
            for x, y in ((a, b), (b, a)):
                x = str(x).rstrip("/")
                if x and p.startswith(x):
                    forms.append(str(y).rstrip("/") + p[len(x):])
        return forms

    def match_path(self, j, sub):
        """sub：一个条件，或者 path=a&path=b 的多个（都要满足）。每个条件是子串；带 * ? [ 的按通配符匹配整个路径"""
        if not sub:
            return True
        if isinstance(sub, (list, tuple)):
            return all(self.match_path(j, x) for x in sub if x)
        sub = sub.rstrip("/")
        if sub.startswith("~/"):  # ~/project/xxx：去掉 ~/ 当子串比
            sub = sub[1:]
        if any(ch in sub for ch in "*?["):
            return any(fnmatch.fnmatchcase(f, sub if sub.startswith(("/", "*")) else "*" + sub) for f in self.path_forms(j))
        return any(sub in f for f in self.path_forms(j))

    def paths(self):
        """?path= 可以写多次（取交集）"""
        a = self.args
        return [x for x in (a.getlist("path") if hasattr(a, "getlist") else [a.get("path")]) if x]

    def filter(self, path=None, name=None, partition=None, qos=None):
        out = []
        for j in self.jobs:
            if not self.match_path(j, path):
                continue
            if name and not fnmatch.fnmatchcase(j.get("name") or "", name):
                continue
            if partition and partition not in (j.get("partition") or "").split(","):
                continue
            if qos and j.get("qos") != qos:
                continue
            out.append(j)
        return out


# ---------------- 输出 ----------------
def head_line(endpoint, view):
    gen = datetime.now(timezone.utc).isoformat(timespec="seconds")
    bits = []
    for c in view.clusters:
        st, age = cluster_state(c), fmt_age(age_min(c.get("at")))
        bits.append(f"{c['name']}={st}(age {age})" if st == "ok" else f"{c['name']}={st}(age {age}: {err_text(c)[:80] or '-'})")
    return f"# {endpoint} generated={gen} " + " ".join(bits) + " help=GET /help"


def render(endpoint, view, cols, rows, summary=None, fmt="tsv"):
    if fmt == "json":
        return json.dumps({"endpoint": endpoint, "generated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                           "clusters": [{"name": c["name"], "state": cluster_state(c), "age_min": age_min(c.get("at")),
                                         "error": err_text(c) or None} for c in view.clusters],
                           "columns": cols, "rows": [dict(zip(cols, r)) for r in rows], "summary": summary},
                          ensure_ascii=False, default=str, indent=1)
    out = [head_line(endpoint, view), "#" + "\t".join(cols)]
    out += ["\t".join(v(x) for x in r) for r in rows]
    if summary:
        out.append("# summary: " + summary)
    return "\n".join(out)


# ---------------- 接口 ----------------
def status(view):
    cols = ["cluster", "state", "data_age_min", "stale_reason", "my_run", "my_pend_real", "my_dep", "my_held", "my_never", "visible",
            "ssh_fail_streak", "ssh_fails_24h", "ssh_tries_24h", "ssh_fail_kinds_24h", "last_ssh_ok"]
    rows = []
    for c in view.clusters:
        js = [j for j in view.jobs if j["cluster"] == c["name"]]
        cnt = lambda st: sum(n_t(j) for j in js if disp_state(j) == st)
        run = sum(1 for j in js if j["state"] in ACTIVE)
        st = cluster_state(c)
        ssh = c.get("ssh") or {}
        rows.append([c["name"], st, age_min(c.get("at")), err_text(c) if st != "ok" else None, run, cnt("PENDING"),
                     cnt("DEPEND"), cnt("HELD"), cnt("NEVER"), "no" if c.get("visible") is False else "yes",
                     ssh.get("fail_streak"), ssh.get("fails_24h"), ssh.get("tries_24h"),
                     ",".join(f"{k}:{n}" for k, n in sorted((ssh.get("fail_kinds_24h") or {}).items())), ssh.get("last_ok")])
    return cols, rows, None


JOB_COLS = ["cluster", "jobid", "state", "n", "reason", "partition", "qos", "cpus", "gpus", "mem", "timelimit", "elapsed",
            "submit", "start", "start_est", "ml_start", "end", "exit", "cpu_eff", "max_rss_mb", "mem_eff", "dep", "prio", "workdir", "name",
            "type", "health"]


def job_row(j):
    st = disp_state(j)
    pend = j["state"] in PEND
    ml = (j.get("ml_est") or {}).get("start") or [None, None, None]
    return [j["cluster"], j["id"], st, n_t(j), j.get("never_run") or j.get("reason") if pend else (j.get("reason") if j["state"] not in ACTIVE else None),
            j.get("partition"), j.get("qos"), j.get("cpus"), j.get("gpus") if j.get("gpus") else None,
            j.get("mem") or (f"{j['mem_req_mb']}M" if j.get("mem_req_mb") else None), j.get("time_limit"),
            j.get("time_used") if not pend else None, j.get("submit"), j.get("start") if not pend else None,
            j.get("start") if pend else None, ml[1] if pend and not j.get("never_run") else None,
            j.get("end") if j["state"] not in ACTIVE and not pend else None,
            j.get("exit_code") if j["state"] not in ACTIVE and not pend else None,
            j.get("cpu_eff"), j.get("max_rss_mb"), j.get("mem_eff"),
            dep_text(j), j.get("priority"), j.get("workdir"), j.get("name")] + health_cells(j)


def health_cells(j):
    """插件（job_type + 各程序的检查）对工作目录的结论：type = 判出来的程序，health = ok|warn|error|done[: 说明; …]（检查时间）"""
    h = j.get("health")
    if not h:
        return [None, None]
    lvl = h.get("level")
    txt = (lvl + (": " + "; ".join(h["notes"]) if h.get("notes") else "") + f" (checked {str(h['at'])[:19]})") if lvl else None
    return [" ".join(h.get("types") or []) or None, txt]


def match_state(j, want):
    st = disp_state(j)
    if want in ("", "active"):
        return j["state"] in ACTIVE or j["state"] in PEND
    if want == "running":
        return j["state"] in ACTIVE
    if want in ("pending", "depend", "held", "never"):
        return st == want.upper()
    if want == "ended":
        return j["state"] not in ACTIVE and j["state"] not in PEND
    if want == "failed":
        return j["state"] in ENDED_BAD | {"TIMEOUT", "CANCELLED"}
    return want == "all"


def jobs(view):
    a = view.args
    want = (a.get("state") or "active").lower()
    since = parse_dur(a.get("since"))
    cutoff = datetime.now() - since if since else None
    js = [j for j in view.filter(view.paths(), a.get("name"), a.get("partition"), a.get("qos")) if match_state(j, want)]
    if cutoff:
        js = [j for j in js if (local_dt(j.get("end")) or datetime.max) >= cutoff or j["state"] in ACTIVE | PEND]
    order = {"RUNNING": 0, "PENDING": 1, "DEPEND": 2, "HELD": 3, "NEVER": 4}
    js.sort(key=lambda j: (j["cluster"], order.get(disp_state(j), 5), j.get("end") or "", j["id"]))
    rows = [job_row(j) for j in js]
    cnt = {}
    for j in js:
        cnt[disp_state(j)] = cnt.get(disp_state(j), 0) + n_t(j)
    return JOB_COLS, rows, f"rows={len(rows)} " + " ".join(f"{k}={n}" for k, n in sorted(cnt.items()))


def chains(js):
    """同一集群里的一组 job：按依赖连起来分链。返回 [[job...], ...]，每条链按依赖顺序（头在前）"""
    by_id = {j["id"]: j for j in js}
    by_base = {}
    for j in js:
        by_base.setdefault(base_id(j["id"]), []).append(j)
    parent = {j["id"]: j["id"] for j in js}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    edges = []
    for j in js:
        for d in j.get("deps") or []:
            tgt = [by_id[d["id"]]] if d.get("id") in by_id else by_base.get(str(d.get("id")), [])
            for t in tgt:
                if t["id"] != j["id"]:
                    parent[find(j["id"])] = find(t["id"])
                    edges.append((t["id"], j["id"]))
    groups = {}
    for j in js:
        groups.setdefault(find(j["id"]), []).append(j)
    has_parent = {b for _, b in edges}
    has_child = {a for a, _ in edges}
    out = []
    for g in groups.values():
        heads = [j for j in g if j["id"] not in has_parent]
        tails = [j for j in g if j["id"] not in has_child]
        g.sort(key=lambda j: (j["state"] not in ACTIVE, j["id"] in has_parent, int(re.match(r"\d*", j["id"]).group() or 0)))
        out.append({"jobs": g, "head": heads[0]["id"] if heads else g[0]["id"], "tail": tails[-1]["id"] if tails else g[-1]["id"]})
    return out


def dir_groups(view, path=None, how="last2"):
    """在跑 / 排队的 job 按目录合并：{key: {cluster: [job...]}}"""
    groups = {}
    for j in view.filter(path):
        if j["state"] not in ACTIVE and j["state"] not in PEND:
            continue
        k = key_of(j.get("workdir"), how)
        if k:
            groups.setdefault(k, {}).setdefault(j["cluster"], []).append(j)
    return groups


def dirs(view):
    how = view.args.get("key") if view.args.get("key") in ("full", "name") else "last2"
    # head / tail / chain_cluster / paths 都是每条链一项，用 | 分开、顺序一样
    cols = ["dir", "clusters", "chains", "running", "chain_cluster", "head", "tail", "n_jobs", "states", "paths"]
    rows, multi, one_side, multi_chain = [], 0, 0, 0
    for k, per in sorted(dir_groups(view, view.paths(), how).items()):
        chs = [(cl, ch) for cl in sorted(per) for ch in chains(per[cl])]
        js = [j for cl in per for j in per[cl]]
        running = [j["id"] for j in js if j["state"] in ACTIVE]
        st = {}
        for j in js:
            st[disp_state(j)] = st.get(disp_state(j), 0) + 1
        short = {"RUNNING": "R", "PENDING": "PD", "DEPEND": "DEP", "HELD": "H", "NEVER": "NR"}
        if len(per) > 1:
            multi += 1
            if any(any(j["state"] in ACTIVE for j in per[cl]) for cl in per) and \
                    any(not any(j["state"] in ACTIVE for j in per[cl]) for cl in per):
                one_side += 1
        if any(sum(1 for c2, _ in chs if c2 == cl) > 1 for cl in per):
            multi_chain += 1
        rows.append([k, ",".join(sorted(per)), len(chs), ",".join(running), "|".join(cl for cl, _ in chs),
                     "|".join(f"{ch['head']}" for _, ch in chs),
                     "|".join(f"{ch['tail']}" for _, ch in chs), len(js),
                     ",".join(f"{short.get(s, s)}{n}" for s, n in sorted(st.items(), key=lambda x: list(short).index(x[0]) if x[0] in short else 9)),
                     "|".join(next((j.get("workdir") for j in ch["jobs"] if j.get("workdir")), "-") for _, ch in chs)])
    return cols, rows, f"dirs={len(rows)} multi_cluster={multi} started_on_one_side={one_side} multi_chain_same_cluster={multi_chain}"


def attention(view, alerts, release=None):
    """release(cluster, reason, ids) -> 放出命令或 None（后端的调度器生成）"""
    a = view.args
    full = a.get("full") in ("1", "true", "yes")
    since = parse_dur(a.get("since") or "24h")
    cutoff = datetime.now() - since
    path = view.paths()
    ignored = {}  # ?ignore=sulis:compute,sulis:gpu
    for x in (a.get("ignore") or "").split(","):
        if ":" in x:
            cl, pt = x.strip().split(":", 1)
            ignored.setdefault(cl, set()).add(pt)
    cols = ["type", "cluster", "data_age_min", "jobs", "dir", "detail", "action"]
    rows = []
    ids = lambda xs: ",".join(xs) if full or len(xs) <= 10 else f"{','.join(xs[:5])},...({len(xs)} jobs; full=1)"
    names = {c["name"] for c in view.clusters}
    # HELD / NEVER：来自后端的提醒（每个集群 + 原因一行）
    for al in alerts or []:
        if al.get("type") != "never_run" or al.get("cluster") not in names:
            continue
        js = [j for j in view.jobs if j["cluster"] == al["cluster"] and j["id"] in set(al.get("jobs") or [])]
        if path and not any(view.match_path(j, path) for j in js):
            continue
        if path:
            js = [j for j in js if view.match_path(j, path)]
        jids = [j["id"] for j in js] or list(al.get("jobs") or [])
        dirs_ = sorted({key_of(j.get("workdir")) for j in js if j.get("workdir")})
        rel = al.get("release")
        if path and release and js:  # 只放 path 里的那些
            rel = release(al["cluster"], al.get("reason"), jids) or rel
        rows.append(["HELD" if al.get("held") else "NEVER", al["cluster"], ids(jids),
                     ids(dirs_) if dirs_ else None, al.get("reason"), rel if al.get("held") else "fix and resubmit (scancel first)"])
    how = a.get("key") if a.get("key") in ("full", "name") else "last2"
    groups = dir_groups(view, path, how)
    active_keys = {(cl, k) for k, per in groups.items() for cl in per}
    # 插件报的问题（plugins/：只对读过的目录有）
    for al in alerts or []:
        if al.get("type") != "plugin" or al.get("cluster") not in names:
            continue
        js = [j for j in view.jobs if j["cluster"] == al["cluster"] and j["id"] in set(al.get("jobs") or [])]
        if path and not any(view.match_path(j, path) for j in js):
            continue
        rows.append(["PLUGIN", al["cluster"], ids(al.get("jobs") or []), al.get("dir"),
                     f"{al['plugin']} {al['level']}: {al['message']}", al.get("action") or None])
    # 快到时限、后面没有续交的（后端的 near_timeout 提醒）
    for al in alerts or []:
        if al.get("type") != "near_timeout" or al.get("cluster") not in names:
            continue
        for x in al.get("detail") or []:
            j = next((j for j in view.jobs if j["cluster"] == al["cluster"] and j["id"] == x["id"]), None)
            if path and (not j or not view.match_path(j, path)):
                continue
            rows.append(["NEAR_TIMEOUT", al["cluster"], x["id"], x.get("dir") or None,
                         f"{x['left_min']} min left of {j.get('time_limit') if j else '-'}; no follow-up job depends on it",
                         "queue a continuation (afterany) now, or let it end"])
    # 结束的：TIMEOUT 没有续交、失败 / OOM
    for j in view.filter(path):
        end = local_dt(j.get("end"))
        if j["state"] in ACTIVE or j["state"] in PEND or not end or end < cutoff:
            continue
        k = key_of(j.get("workdir"), how)
        # 有没有后续：同一个目录（按 key，跨集群）还有作业在跑 / 排 / 等依赖。双交时另一边接着跑也算
        conts = [(cl, js) for cl, js in groups.get(k, {}).items()]
        followed = bool(conts)
        # 不在 f-string 里套同样的引号（Python 3.12 之前不认）
        where = "; ".join("continuing on {} ({})".format(cl, ", ".join(f"{x['id']} {disp_state(x)}" for x in js[:3])) for cl, js in conts)
        if j["state"] == "TIMEOUT" and (not followed or full):
            rows.append(["ENDED_TIMEOUT" if not followed else "ENDED_TIMEOUT_CONTINUED", j["cluster"], j["id"], j.get("workdir"),
                         f"TIMEOUT at {j.get('end')} after {j.get('time_used')}/{j.get('time_limit')}; " + (where or "nothing queued for this dir on any cluster"),
                         f"resubmit / continue in {j.get('workdir')}" if not followed else "nothing to do (info)"])
        elif j["state"] in ENDED_BAD and (not followed or full):  # 这个目录在哪个集群还有东西在跑 / 排就不报，full=1 才列
            t = "ENDED_OOM" if j["state"] == "OUT_OF_MEMORY" else "ENDED_FAILED"
            rows.append([t if not followed else t + "_CONTINUED", j["cluster"], j["id"], j.get("workdir"),
                         f"{j['state']} exit {j.get('exit_code') or '-'} at {j.get('end')}; " + (where or "nothing queued for this dir on any cluster"),
                         f"GET /job/{j['cluster']}/{j['id']}?read=1 for the tails"])
    # 目录：同集群多条链、跨集群双交一边已经开始
    for k, per in sorted(groups.items()):
        for cl, js in per.items():
            chs = chains(js)
            if len(chs) > 1:
                rows.append(["DUP", cl, "|".join(f"{c['head']}..{c['tail']}" for c in chs), k, f"{len(chs)} independent chains in the same dir", "keep one chain, scancel the others"])
        if len(per) > 1:
            started = [cl for cl in per if any(j["state"] in ACTIVE for j in per[cl])]
            waiting = [cl for cl in per if cl not in started]
            if started and waiting:
                cancel = [j["id"] for cl in waiting for j in per[cl]]
                rows.append(["DUAL_STARTED", ",".join(sorted(per)), ids(cancel), k, f"running on {','.join(started)}; still queued on {','.join(waiting)}",
                             "; ".join(f"on {cl}: scancel {' '.join(j['id'] for j in per[cl])}" for cl in waiting)])
    # 哪里该补交：我的真排队 < min_queue 而且有我能用上的空闲
    try:
        default_min = int(a.get("min_queue", 10))
    except ValueError:
        default_min = 10
    for c in view.clusters:
        try:
            mq = int(a.get(f"min_queue_{c['name']}", default_min))
        except ValueError:
            mq = default_min
        used = set(c.get("used_partitions") or [])
        accounts = {x.get("account") for x in ((c.get("fairshare") or {}).get("accounts") or [])}
        ignore = set((view.cfg(c["name"]) or {}).get("ignore_partitions") or []) | ignored.get(c["name"], set())
        for t in hpcjobs.partitions(c, view.jobs):
            # 只建议：用过的分区（从没交过的不建议）、网页上没折叠 / 隐藏的（折叠 = 用户不关心）、
            # 我的账户在分区 AllowAccounts 里的、没在 ignore（参数或 config 的 ignore_partitions）里的
            if not t["shown"] or set(t["a"]["qos"]) <= set(c.get("hidden_qos") or []) or t["name"] in ignore:
                continue
            if used and t["name"] not in used:
                continue
            allow = t["p"].get("allow_accounts")
            if allow and accounts and not accounts & set(allow):
                continue
            mine_q = [j for j in view.jobs if j["cluster"] == c["name"] and disp_state(j) == "PENDING"
                      and t["name"] in (j.get("partition") or "").split(",")]
            real = sum(n_t(j) for j in mine_q)
            unknown = sum(n_t(j) for j in mine_q if not j.get("start"))
            if real < mq and t["avail"] and t["avail"] > 0 and t["h"] and t["h"]["gold"]:
                h = t["h"]
                left = "no limit" if h["unlimited"] else f"{h['lim'] - h['run'] - h['wait']:g} {h['ukey']} of {h['label']} left"
                rows.append(["IDLE_CAPACITY", c["name"], None, t["name"],
                             f"my real queue {real} < {mq}; {t['avail']:g} idle {t['unit']} usable now; {left}"
                             + (f"; {unknown} of my queued jobs here have no Slurm start_est (scheduler may not be reaching them; idle may not mean they start)" if unknown else ""),
                             f"submit more to {c['name']} {t['name']}"])
    # 第三列：涉及的集群里最旧的数据有多少分钟（DUAL_STARTED 这类很依赖数据新不新）
    age = {c["name"]: age_min(c.get("at")) for c in view.clusters}
    rows = [[r[0], r[1], max((age.get(x) or 0) for x in str(r[1]).split(",")), *r[2:]] for r in rows]
    cnt = {}
    for r in rows:
        cnt[r[0]] = cnt.get(r[0], 0) + 1
    return cols, rows, " ".join(f"{k}={n}" for k, n in cnt.items()) or "nothing to do"


def _limits(x):
    return {**hpcjobs.parse_tres((x or {}).get("max_tres_pu")), "job": int((x or {}).get("max_jobs_pu") or 0) if str((x or {}).get("max_jobs_pu") or "").isdigit() else 0,
            "submit": int((x or {}).get("max_submit_pu") or 0) if str((x or {}).get("max_submit_pu") or "").isdigit() else 0}


def capacity(view):
    """每个分区一行：节点 / CPU / GPU 空闲、按每节点核数分类、我的作业（按每个 job 的核数分）、额度、现在交能马上用上多少、回填深度"""
    cols = ["cluster", "partition", "nodes_idle", "nodes_mix", "nodes_alloc", "nodes_down", "cpus_idle", "cpus_total",
            "gpus_free", "gpus_total", "node_kinds", "my_run", "my_pend_real", "my_by_cpus", "multi_part", "quota", "quota_scope", "quota_unit",
            "quota_lim", "quota_run", "quota_wait", "drain_days", "pressure", "quota_jobs_left", "quota_submit_left", "can_start_now",
            "bf_depth", "queue_len"]
    rows = []
    for c in view.clusters:
        ss = c.get("sched_stats") or {}
        qrow = {q["name"]: q for q in c.get("qos") or []}
        for t in hpcjobs.partitions(c, view.jobs):
            p, h, name = t["p"], t["h"], t["name"]
            if view.respect and (not t["shown"] or set(t["a"]["qos"]) <= set(c.get("hidden_qos") or [])):
                continue
            mine = [j for j in view.jobs if j["cluster"] == c["name"] and name in (j.get("partition") or "").split(",")]
            run = [j for j in mine if j["state"] in ACTIVE]
            pend = [j for j in mine if disp_state(j) == "PENDING"]
            by = {}
            for j in run + pend:
                k = str(j.get("cpus") or "?")
                r_, p_ = by.get(k, (0, 0))
                by[k] = (r_ + (1 if j["state"] in ACTIVE else 0), p_ + (0 if j["state"] in ACTIVE else n_t(j)))
            nodes, cpus, gpus = p.get("nodes") or {}, p.get("cpus") or {}, p.get("gpus") or {}
            kinds = ";".join(f"{k}:idle{v['idle']}/mix{v['mix']}/alloc{v['alloc']}/down{v['down']}/cpus_idle{v['cpus_idle']}"
                             for k, v in sorted((p.get("kinds") or {}).items(), key=lambda x: int(x[0])))
            # 额度：选中的 QoS（短板那个）+ 分区 QoS；job 数和提交数单独算（MaxJobsPU 按在跑 + 排队，MaxSubmitPU 按所有在队列里的）
            qname = next((q for q in t["a"]["qos"] if h and h["label"].endswith(" " + q)), (t["a"]["qos"] or [None])[0])
            scopes = [(_limits(qrow.get(qname)), [j for j in view.jobs if j["cluster"] == c["name"] and j.get("qos") == qname])]
            if p.get("part_qos_limits"):
                scopes.append((_limits(p["part_qos_limits"]), mine))
            in_q = lambda js: sum(n_t(j) for j in js if j["state"] in ACTIVE or j["state"] in PEND)
            act = lambda js: sum(n_t(j) for j in js if j["state"] in ACTIVE or disp_state(j) == "PENDING")
            jobs_left = min((lim["job"] - act(js) for lim, js in scopes if lim["job"]), default=None)
            submit_left = min((lim["submit"] - in_q(js) for lim, js in scopes if lim["submit"]), default=None)
            inf = lambda x: "inf" if x == math.inf else (f"{x:g}" if isinstance(x, float) else x)
            # 同时申请好几个分区的排队 job 在每个分区行里都算了一次：标出来有多少，免得加起来重复
            multi = sum(n_t(j) for j in run + pend if len([x for x in (j.get("partition") or "").split(",") if x]) > 1)
            # 额度是整个 QoS 共享（跨分区，每行重复显示同一个数）还是分区自己的 QoS（只管这个分区）
            scope = None if not h else "none" if h["unlimited"] else "qos" if h["label"].startswith((c.get("qos_label") or "QoS") + " ") else "partition"
            rows.append([c["name"], name, nodes.get("idle"), sum(v["mix"] for v in (p.get("kinds") or {}).values()) if p.get("kinds") else None,
                         nodes.get("alloc"), nodes.get("other"), cpus.get("idle"), cpus.get("total"),
                         gpus.get("idle"), gpus.get("total"), kinds or None,
                         len(run), sum(n_t(j) for j in pend),
                         ",".join(f"{k}:R{r_}/PD{p_}" for k, (r_, p_) in sorted(by.items())) or None, multi or None,
                         h["label"] if h else None, scope, h["ukey"] if h else None, inf(h["lim"]) if h else None,
                         h["run"] if h else None, h["wait"] if h else None,
                         round(h["drain_h"] / 24, 2) if h and h.get("drain_h") is not None else None,
                         ({"gold": "ok", "full": "full", "red": "red", "purple": "purple"}[hpcjobs.hr_level(h)] if h and not h["unlimited"] else None),
                         jobs_left, submit_left,
                         inf(t["avail"]) if t["n"] else None, ss.get("bf_depth"), ss.get("queue_len")])
    return cols, rows, None


def estimate_summary(rows):
    if rows and all("(squeue, not test-only)" in (r.get("request") or "") for r in rows):
        return "squeue's own estimate for a queued job (moves as jobs end / arrive); check the reason and /capacity quota_* before trusting it"
    return ("sbatch --test-only (nothing submitted): ignores QoS limits (e.g. QOSMaxCpuPerUserLimit already full) and the real queue order, "
            "often far off (seen a month apart); only for a rough comparison between partitions, NOT for when a job will start")


def why(view, cluster, jid, release=None):
    """一个 job 为什么还没开始：一句结论 + 明细（squeue 的 %S / 原因、sprio 分区排名、QoS 额度、sdiag 回填深度）。
    不用 sbatch --test-only（不考虑 QoS 上限和排队顺序）。返回 (结论, [(字段, 值)...])"""
    c = next((x for x in view.clusters if x["name"] == cluster), None)
    j = next((x for x in view.jobs if x["cluster"] == cluster and x["id"] == jid), None)
    if not c or not j:
        return f"{jid} not found on {cluster} (finished long ago, or data is stale?)", []
    st, reason = disp_state(j), (j.get("never_run") or j.get("reason") or "").strip("()")
    parts = [x for x in (j.get("partition") or "").split(",") if x]
    det = [("state", st), ("reason", reason or None), ("partition", j.get("partition")), ("qos", j.get("qos")),
           ("cpus", j.get("cpus")), ("gpus", j.get("gpus") or None), ("timelimit", j.get("time_limit")), ("submit", j.get("submit"))]
    head = f"{jid} {cluster} {j.get('partition')}: {st}"
    if j["state"] in ACTIVE:
        return head + f", running since {j.get('start')} ({j.get('time_used')}/{j.get('time_limit')})", det
    if j["state"] not in PEND:
        return head + f", ended {j.get('end')} exit {j.get('exit_code') or '-'}", det
    start = j.get("start") or None
    det.append(("start_est", start or "Unknown (Slurm has no plan for it yet)"))
    if st == "HELD":
        rel = release(cluster, reason, [jid]) if release else None
        return head + f" ({reason}): held, it will not queue until released" + (f" -> {rel}" if rel else ""), det
    if st == "NEVER":
        return head + f" ({reason}): will not start by itself; fix the request or resubmit", det
    if st == "DEPEND":
        deps = []
        for d in j.get("deps") or []:
            t = next((x for x in view.jobs if x["cluster"] == cluster and (x["id"] == d.get("id") or base_id(x["id"]) == str(d.get("id")))), None)
            deps.append(f"{d.get('type')}:{d.get('id')}={disp_state(t) if t else '?'}")
        det.append(("waiting_on", ",".join(deps) or None))
        return head + f": waiting on {', '.join(deps) or 'a dependency'}; it only starts competing after that ends", det
    # 真正在排队：额度、排名、回填
    bits = []
    t = next((t for t in hpcjobs.partitions(c, view.jobs) if t["name"] in parts), None)
    h = t["h"] if t else None
    if h and not h["unlimited"]:
        det += [("quota", f"{h['label']} {h['ukey']}: running {h['run']} + queued {h['wait']} / limit {h['lim']}")]
    if re.match(r"(QOS|Assoc)(Max|Grp)|MaxJobs|MaxCpu|MaxGRES|MaxTRES", reason):
        bits.append(f"your own limit is full ({reason}" + (f"; {h['label']} {h['ukey']} running {h['run']}/{h['lim']}" if h and not h["unlimited"] else "")
                    + "): it starts when your running jobs free up room, not when nodes free up")
    # 只有看得到别人排队 job 的集群排名才有意义（BlueBEAR 只看得到自己的，"1 of 1" 是假的）
    rank = ((j.get("prio") or {}).get("parts") or {}) if (c.get("fairshare") or {}).get("sees_others") else {}
    for pn, r in rank.items():
        det.append((f"rank@{pn}", f"{r.get('ahead', 0) + 1} of {r.get('competing', 0) + 1} queued (users ahead {r.get('users_ahead', '-')}, priority {r.get('priority')})"))
    best = min(rank.items(), key=lambda x: x[1].get("ahead", 0)) if rank else None
    if best and not bits:
        bits.append(f"position {best[1].get('ahead', 0) + 1} of {best[1].get('competing', 0) + 1} in {best[0]} by priority ({reason or 'Priority'})")
    ss = c.get("sched_stats") or {}
    if ss.get("bf_depth") is not None:
        det.append(("backfill", f"tests {ss['bf_depth']} of {ss.get('queue_len', '?')} queued jobs per cycle"))
        if ss.get("queue_len") and ss["queue_len"] > ss["bf_depth"] and not start:
            bits.append(f"backfill only tests {ss['bf_depth']} of {ss['queue_len']} jobs per cycle and Slurm has no start estimate for it: "
                        "it may never be reached by backfill, so idle nodes don't mean it will start")
    if t and t["n"]:
        det.append(("partition_idle", f"{t['n'].get('idle')} {t['unit']} idle of {t['n'].get('total')}; usable within my limits {t['avail']:g}"
                    if t["avail"] != math.inf else f"{t['n'].get('idle')} {t['unit']} idle of {t['n'].get('total')}"))
    if not bits:
        bits.append(f"queued ({reason or 'no reason given'})")
    return head + (f" ({reason})" if reason else "") + ", start_est=" + (start or "Unknown") + ": " + "; ".join(bits), det
