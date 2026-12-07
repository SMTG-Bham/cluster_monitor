#!/usr/bin/env python3
"""
HPC Job Dashboard
==================
在本机跑一个小 Flask 服务，通过 `ssh <host> squeue/sacct/sacctmgr/...`
拉取你在各个 Slurm 集群上的作业状态，网页上用表格展示：
- 同名 job（通常是一条 dependency 链 / 同一批提交）折叠成一行，点三角展开；
  展开时顺便看每个 job 工作目录里的文件（ls + tail vasp.out / Slab*.log）
- 每个集群一张 QoS 表：你在每个 QoS 上跑了/排了多少，全集群排队情况，QoS 限额
- 排队积压估计（backlog.py）

网页和 SSH 是解耦的：所有远程操作放进一个后台任务队列，一个接一个执行，
网页随时打开都是立刻显示（上一次的数据会存到 .dashboard_cache.json），
上方进度条显示后台正在干什么。默认不自动刷新，点"立即刷新"才去拉。

用法：
    pip install -r requirements.txt
    编辑 config.yaml 填好你的集群 ssh 别名
    python app.py
    浏览器打开 http://127.0.0.1:8787 (端口见 config.yaml)

依赖：本机能用 ssh key 登录各集群。需要 2FA 的集群（比如 sulis）在 2FA 还在
有效期内时也能用；过期了会显示"需要输入"，在终端里手动 ssh 登录一次再点"立即刷新"。
"""

import concurrent.futures
import fnmatch
import gzip
import hashlib
import ipaddress
import json
import os
import re
import subprocess
import sys
import threading
import time
from collections import deque
from datetime import datetime, timezone

import yaml
from flask import Flask, abort, jsonify, render_template, request

import configedit
import jobfiles
import pluginhost
import predictor
import schedulers
import sshutil
import storage
import waitlog
import textview
from i18n import L, as_l, prefixed, suffixed
from schedulers.base import (ACTIVE, PENDING, array_tasks, base_jid, dependency_sides, ntasks, sort_jobid,
                             waiting_on_dependency)

APP_DIR = os.path.dirname(os.path.abspath(__file__))
if sys.stdout is None:  # Windows 计划任务用 pythonw 跑，没有控制台：输出写进 dashboard.log
    sys.stdout = sys.stderr = open(os.path.join(APP_DIR, "dashboard.log"), "a", encoding="utf-8", buffering=1)
# 测试（tests/）用这两个环境变量把配置和数据指到临时目录；平时不用设
CONFIG_PATH = os.environ.get("HPCDASH_CONFIG") or os.path.join(APP_DIR, "config.yaml")
DATA_DIR = os.environ.get("HPCDASH_DATA_DIR") or APP_DIR  # 缓存、网页设置、waitlog、模型、备份的默认位置
EXAMPLE_CONFIG_PATH = os.path.join(APP_DIR, "config.example.yaml")
CACHE_PATH = os.path.join(DATA_DIR, ".dashboard_cache.json")  # storage: files 时用；SQLite 时只在第一次导入
CACHE_DB = os.path.join(DATA_DIR, ".dashboard_cache.sqlite")
# 缓存里按 "字段<TAB>键" 一条条存（只写变了的）；last_refresh 单独一条。目录的键里有 \0（dir_key），存的时候换成 \x1f
CACHE_FIELDS = ("last_good", "results", "inspect_dirs", "inspect_job_err", "qos_info", "backlog", "ssh_log")


def cache_key(field, k):
    return f"{field}\t{str(k).replace(chr(0), chr(31))}"


def cache_key_split(key):
    """-> (字段, 原来的键)；也认最早用 \0 分隔的写法"""
    field, sep, sub = key.partition("\t")
    if not sep:
        field, _, sub = key.partition("\0")
    return field, sub.replace(chr(31), chr(0))
# 网页上改的设置（目前只有自动刷新间隔），比 config.yaml 优先
SETTINGS_PATH = os.path.join(DATA_DIR, ".dashboard_settings.json")
INSPECT_CHUNK = 8  # 每次 SSH 看几个目录
MAX_IDS_PER_DIR = 10
# 排队原因匹配这些（通配符）= 不改提交脚本 / 不找管理员就永远不会开始，页面顶上告警。
# config.yaml 里 never_run_reasons 可以改；来源：https://slurm.schedmd.com/job_reason_codes.html
DEFAULT_NEVER_RUN = [
    "DependencyNeverSatisfied",  # afterok 的前置 job 失败了之类
    "BadConstraints", "PartitionTimeLimit", "PartitionNodeLimit",
    "QOSMax*PerJob*", "AssocMax*PerJob*",  # 单个 job 申请的超过了限额（不是"同时跑的太多"那种）
    "InvalidAccount", "InvalidQOS", "AccountNotAllowed", "QOSNotAllowed",
    "JobHeldUser", "JobHeldAdmin", "JobHoldMaxRequeue", "DeadLine", "ReservationDeleted",
    "Error (*", "Hold (*",  # SGE：Eqw（出错）/ hqw 但没有依赖（被 hold 了）
]  # 同一个目录里最多给几个 job 找各自的 slurm 输出文件


def load_config():
    """config.yaml 是你自己的配置（不进 git，用 install.py 生成）；没有的话先用示例配置跑起来"""
    path = CONFIG_PATH
    if not os.path.exists(path):
        print("config.yaml not found, using config.example.yaml; run `python3 install.py` "
              "to generate one / 没有 config.yaml，先用示例配置；运行 python3 install.py 生成")
        path = EXAMPLE_CONFIG_PATH
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def duration_s(s):
    """Slurm 时长 '1-02:03:04' / '02:03:04' / '03:04' -> 秒；UNLIMITED / 看不懂 -> None"""
    m = re.fullmatch(r"(?:(\d+)-)?(?:(\d+):)?(\d+):(\d+)", (s or "").strip())
    if not m:
        return None
    d, h, mi, se = (int(x) if x else 0 for x in m.groups())
    return ((d * 24 + h) * 60 + mi) * 60 + se


def set_cluster_lists(path, cluster, updates):
    """改 config.yaml 里某个集群下面的几个键（updates = {键: 值}；值是列表写成 [a, b]，true / false 照写，
    None 或空列表 = 删掉这个键），只动这几行，别的内容和注释原样保留（configedit.py）。
    改完先用 yaml 解析一遍确认结果对了才写回去，不对就抛 ValueError。"""
    with open(path, encoding="utf-8") as f:
        text = configedit.set_keys(f.read(), cluster, updates)
    got = next((c for c in (yaml.safe_load(text) or {}).get("clusters", []) if c.get("name") == cluster), None)
    if got is None or any((k in got) if v is None or v == [] or v == {} else
                          got.get(k) != (v if isinstance(v, (bool, dict)) else list(v)) for k, v in updates.items()):
        raise ValueError("config.yaml edit did not round-trip; left unchanged")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)
    return got


class NeedInput(Exception):
    """服务器要求交互输入（2FA 验证码 / 密码 / 确认 host key）"""


def run_ssh(ssh_host, remote_cmd, timeout):
    """跑一条远程命令，返回 (ok, stdout, stderr)。
    ok 只表示 SSH 本身连上了（返回码 255 是 ssh 自己的错误），
    远程各条命令成功与否由 split_sections 里的 @@ERR 标记判断。
    服务器要输入东西（2FA / 密码）时抛 NeedInput，怎么做到不卡住、不乱回答见 sshutil.py。"""
    try:
        proc = sshutil.run(ssh_host, remote_cmd, timeout)
    except subprocess.TimeoutExpired as e:
        prompt = sshutil.need_input(sshutil.as_text(e.stderr))  # askpass 兜底等到超时的情况
        if prompt:
            raise NeedInput(prompt) from None
        return False, "", "ssh timeout"
    except Exception as e:  # noqa: BLE001
        return False, "", str(e)
    prompt = sshutil.need_input(proc.stderr)
    if prompt:
        raise NeedInput(prompt)
    if proc.returncode == 255 or proc.returncode < 0:
        return False, "", proc.stderr.strip()[-300:]
    return True, proc.stdout, proc.stderr.strip()


# 功能 -> 它用到的刷新段（功能被自动关掉时，这些段失败不再单独报错）
FEATURE_SECTIONS = {"history": ("SACCT", "SACCT_EFF"), "qos_info": ("ASSOC", "QOS"),
                    "fairshare": ("SSHARE", "SPRIO_W", "SPRIO", "PDREASON")}


def build_remote_cmd(steps):
    """把所有要跑的命令拼成一次 SSH，用 @@SECTION 标记分段（省掉多次 SSH 握手）。
    某条命令失败时输出 @@ERR <section>，不影响其它段。"""
    parts = [f"echo @@{name}; {cmd} || echo '@@ERR {name}'" for name, cmd in steps]
    parts.append("echo @@END")
    return "; ".join(parts)


def split_sections(output):
    """把 build_remote_cmd 的输出按 @@SECTION 切开。
    登录脚本（.bashrc 之类）在第一个标记前打印的东西会被丢掉。"""
    sections, failed = {}, set()
    current = None
    for line in output.splitlines():
        s = line.strip()
        if s.startswith("@@ERR "):
            failed.add(s[6:].strip())
            continue
        if s.startswith("@@") and s[2:].isupper():
            current = s[2:]
            sections[current] = []
            continue
        if current and s:
            sections[current].append(s)
    return sections, failed


def normalize_qos_config(raw):
    """config.yaml 里 qos 可以写成字符串，也可以写成 {name, note}"""
    out = []
    for item in raw or []:
        if isinstance(item, dict):
            if item.get("name"):
                out.append({"name": str(item["name"]), "note": str(item.get("note", "") or "")})
        elif item:
            out.append({"name": str(item), "note": ""})
    return out


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def dir_key(cluster, workdir):
    return f"{cluster}\u0000{workdir}"


def finished_between(prev, r):
    """上一次成功刷新到这一次之间结束的 job（成功、失败、取消都算）：
    上次还在跑/排队、这次结束了的，加上上次还没有、这次已经结束了的（中间提交又跑完）。
    上次在、这次哪里都找不到的（超出了历史记录的时间范围，或者 SGE 的记录还没写）单独放在 gone 里。"""
    if not prev or not prev.get("at"):
        return None
    live = ACTIVE | PENDING
    old, new = prev.get("jobs", {}), r["jobs"]
    # 上次没拿到历史记录的话，"上次没有"不代表是新提交的，只看上次还在跑/排队的
    ids = [jid for jid, j in new.items() if j["state"] not in live
           and (old[jid]["state"] in live if jid in old else prev.get("history_ok", True))]
    # 排队中的 array 合并记录（123_[5-100]）每开始一个 task 范围就变一次，只要这个 array 还在就不算不见了
    new_arrays = {base_jid(jid) for jid in new if "_" in jid}
    gone = [{**j, "state": "UNKNOWN", "gone": True} for jid, j in old.items()
            if j["state"] in live and jid not in new
            and not ("[" in jid and base_jid(jid) in new_arrays)]
    return {"since": prev["at"], "until": r["at"], "ids": sorted(ids, key=sort_jobid),
            "gone": sorted(gone, key=lambda j: sort_jobid(j["id"]))}


class Backend:
    """所有 SSH 操作都放进 self.queue，由一个后台线程依次执行；网页只读 self 里的结果。"""

    def __init__(self, config):
        self.config = config
        self.lock = threading.Lock()
        self.cv = threading.Condition(self.lock)
        self.queue = deque()  # 待执行任务 {"kind", "label", "steps", ...}
        self.current = None  # 正在执行的任务
        self.step_label = ""  # 正在执行的那一步
        self.activity = {}  # 并行刷新时每个集群在做什么：cluster name -> 标签（拼成 step_label）
        self.model_lock = threading.Lock()  # 并行刷新时 预测 / 写 waitlog 一个一个来
        self.save_lock = threading.Lock()  # 几个线程同时 save_cache 时别抢同一个 .tmp
        # 存储：默认 SQLite（storage.py，Python 自带）；storage: files 或者没有 sqlite3 时用原来的 JSON / CSV 文件
        self.use_sqlite = str(config.get("storage") or "sqlite").lower() != "files" and storage.available()
        if str(config.get("storage") or "sqlite").lower() != "files" and not storage.available():
            print("storage: this Python has no sqlite3, using plain files (JSON cache, CSV waitlog)")
        self.cache_store = storage.Store(CACHE_DB) if self.use_sqlite else None
        self._saved = {}  # 缓存里每条现在存的内容的 hash：没变的不重写
        self.batch_total = 0  # 这一批（从空闲到再次空闲）一共多少步，给进度条用
        self.refresh_left = []  # 正在跑的刷新里还没刷完的集群（卡片上的刷新按钮转圈用）
        self.batch_done = 0
        self.version = 0  # 数据每变一次 +1，前端据此决定要不要重新拉 /api/jobs
        self.last_refresh = None
        self.results = {}  # cluster name -> 给前端的集群结果（连不上时是旧数据 + 错误）
        self.last_good = {}  # cluster name -> 上一次成功的结果
        # cluster name -> {feature: (zh, en)}：刷新时从报错认出来集群做不到的功能（比如没有 slurmdbd 就没有 sacct），
        # 到重启为止不再跑那些命令，卡片上只留一条说明（Scheduler.unavailable）
        self.auto_off = {}
        self.sched_version = {}  # cluster name -> 调度器版本 tuple（Scheduler.version）
        # 目录信息按 (集群, 目录) 存：多个 job 共用一个目录时只读一次
        self.inspect_dirs = {}  # dir_key -> {"dir", "exists", "size_kb", "ls", "files", "at"}
        self.inspect_job_err = {}  # "cluster:jobid" -> {"error", "at"}（比如没有工作目录信息）
        self.inspect_pending = set()  # 正在排队读取的 dir_key
        # sacctmgr 的 QoS 信息基本不变，缓存起来，不用每次都查
        self.qos_info = {}  # cluster name -> {"assoc": [...], "limits": {...}, "fetched_at": t}
        # 排队积压要拉全集群的 squeue，比较重，隔几分钟才拉一次
        self.backlog = {}  # cluster name -> {"result": {...}, "model": {...}, "fetched_at": t}
        # 需要 2FA 的集群：先停一阵子不自动重试（"立即刷新"会强制重试）
        self.auth_blocked = {}  # cluster name -> {"until": t, "error": str}
        self.ssh_log = {}  # cluster name -> [[时间戳, 成功?, 类型, 用途, 错误], ...]（最近 7 天，存进缓存）
        # 插件（pluginhost.py）：启动时加载一次，改了插件要重启
        self.plugin_reg = pluginhost.Registry(config)
        for src, err in self.plugin_reg.errors:
            print(f"plugin {src}: {err}")
        # 每次刷新把请求资源 / 当时的集群状态 / 等待时间记到 waitlog/*.csv（以后建模用）
        self.waitlog = None
        self.waitlog_dir = os.path.join(DATA_DIR, config.get("waitlog_dir", "waitlog"))
        self.backup_dir = os.path.join(DATA_DIR, config.get("waitlog_backup_dir", "waitlog_backups"))
        self.waitlog_full = None  # 超过 waitlog_max_mb 时：{"size_mb", "limit_mb"}，不再写入
        if config.get("waitlog", True):
            self.waitlog = waitlog.WaitLog(self.waitlog_dir, sqlite=self.use_sqlite)
            # 旧的 SGE 记录里"跑到时限被杀"被记成了 CANCELLED：改成 TIMEOUT（可以重复执行，改过的不会再动）
            sge_names = {c.get("name") for c in config.get("clusters", []) if c.get("scheduler") == "sge"}
            if sge_names:
                n = self.waitlog.fix_sge_timeouts(sge_names)
                if n:
                    print(f"waitlog: {n} SGE jobs that ran to their time limit: CANCELLED -> TIMEOUT", flush=True)
            self.check_waitlog_size()
        # 排队等待预测（predictor.py）：用 waitlog 训练，网页上点按钮训练 / 更新
        self.predictor = None
        if self.waitlog and config.get("wait_model", True):
            self.predictor = predictor.Predictor(
                os.path.join(DATA_DIR, config.get("wait_model_path", "models/wait_model.pkl")),
                config.get("wait_model_half_life_days", 14))
            self.predictor.set_runs(self.waitlog)
        self.load_cache()
        self.annotate_all()
        # 自动刷新间隔（分钟，0 = 关）：网页上的下拉框改了存在 SETTINGS_PATH，否则用 config.yaml
        self.auto_minutes = self.config.get("auto_refresh_minutes", 0) or 0
        try:
            with open(SETTINGS_PATH, encoding="utf-8") as f:
                self.auto_minutes = int(json.load(f).get("auto_refresh_minutes", self.auto_minutes))
        except (OSError, ValueError, TypeError, AttributeError):
            pass
        self.auto_train_tried = False
        self.auto_wake = threading.Event()  # 改了间隔 / 刷新完成：叫醒自动刷新线程重新算时间

    def clusters(self):
        return [c for c in self.config.get("clusters", []) if c.get("enabled", True)]

    def cluster_by_name(self, name):
        return next((c for c in self.clusters() if c["name"] == name), None)

    # ---------------- 磁盘缓存：重启后网页立刻有上次的数据 ----------------
    def load_cache(self):
        if self.cache_store:
            kv = self.cache_store.kv_all()
            if kv:
                for k, s in kv.items():
                    try:
                        v = json.loads(s)
                    except ValueError:
                        continue
                    field, sub = cache_key_split(k)
                    if field in CACHE_FIELDS and sub:
                        getattr(self, field)[sub] = v
                    elif k == "last_refresh":
                        self.last_refresh = v
                    self._saved[k] = hash(s)
                return
            # SQLite 还是空的：第一次，从原来的 JSON 缓存读（下次保存就写进 SQLite；JSON 文件不动）
        try:
            with open(CACHE_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return
        self.last_good = data.get("last_good", {})
        self.results = data.get("results", {})
        self.inspect_dirs = data.get("inspect_dirs", {})
        self.inspect_job_err = data.get("inspect_job_err", {})
        self.qos_info = data.get("qos_info", {})
        self.backlog = data.get("backlog", {})
        self.last_refresh = data.get("last_refresh")
        self.ssh_log = data.get("ssh_log", {})

    def save_cache(self):
        if self.cache_store:
            with self.lock:
                entries = {cache_key(field, k): json.dumps(v, ensure_ascii=False)
                           for field in CACHE_FIELDS for k, v in getattr(self, field).items()}
                entries["last_refresh"] = json.dumps(self.last_refresh)
            with self.save_lock:
                put = {k: s for k, s in entries.items() if self._saved.get(k) != hash(s)}
                gone = [k for k in self._saved if k not in entries]
                try:
                    self.cache_store.kv_write(put, gone)
                except Exception as e:  # noqa: BLE001  缓存写不进去不影响别的
                    print(f"cache: {type(e).__name__}: {e}")
                    return
                for k in gone:
                    self._saved.pop(k, None)
                self._saved.update({k: hash(s) for k, s in put.items()})
            return
        with self.lock:
            data = json.dumps({
                "last_good": self.last_good, "results": self.results,
                "inspect_dirs": self.inspect_dirs, "inspect_job_err": self.inspect_job_err,
                "qos_info": self.qos_info, "backlog": self.backlog,
                "last_refresh": self.last_refresh, "ssh_log": self.ssh_log,
            }, ensure_ascii=False)
        tmp = CACHE_PATH + ".tmp"
        with self.save_lock:
            try:
                with open(tmp, "w", encoding="utf-8") as f:
                    f.write(data)
                os.replace(tmp, CACHE_PATH)
            except OSError:
                pass

    # ---------------- 任务队列 ----------------
    def _enqueue(self, task):
        # 调用方已持有 self.lock
        self.queue.append(task)
        self.batch_total += task["steps"]
        self.version += 1
        self.cv.notify()

    def enqueue_refresh(self, force=True, manual=False, only=None):
        """manual: 用户点了"立即刷新"（只有这时才检查要不要备份 waitlog）；
        only: 只刷新这一个集群（卡片右上角的按钮），None = 全部"""
        with self.lock:
            queued = next((t for t in self.queue if t["kind"] == "refresh"), None)
            if queued:  # 已经排着一个刷新了：并进去（全部 + 单个 = 全部，单个 + 单个 = 两个）
                queued["manual"] = queued.get("manual") or manual
                queued["force"] = queued.get("force") or force
                if queued.get("only") is not None:
                    if only is None:
                        queued["only"] = None
                    elif only not in queued["only"]:
                        queued["only"].append(only)
                        queued["steps"] += 1
                        self.batch_total += 1
                        self.version += 1
                        return True
                    else:
                        return False
                    self.batch_total += len(self.clusters()) - queued["steps"]
                    queued["steps"] = len(self.clusters())
                    self.version += 1
                    return True
                return False
            n = len(self.clusters()) if only is None else 1
            self._enqueue({"kind": "refresh", "label": L("刷新作业状态", "Refreshing job status") if only is None
                           else L(f"刷新 {only}", f"Refreshing {only}"),
                           "steps": n, "force": force, "manual": manual, "only": None if only is None else [only]})
            return True

    def _jobs_of(self, cluster):
        return (self.last_good.get(cluster) or {}).get("jobs", {})

    def enqueue_inspect(self, keys, force=False):
        """keys: ["cluster:jobid", ...]。按目录去重：已经读过的目录（除非 force）
        和正在排队的目录跳过。"""
        todo = {}  # cluster -> {workdir: None}
        changed = False
        with self.lock:
            for key in dict.fromkeys(keys):
                cluster, _, jid = key.partition(":")
                if not self.cluster_by_name(cluster):
                    continue
                d = self._jobs_of(cluster).get(jid, {}).get("workdir", "")
                if not d:
                    self.inspect_job_err[key] = {
                        "error": L("没有工作目录信息（squeue/sacct 里没查到 WorkDir）",
                                   "No working directory known (no WorkDir from squeue/sacct)"),
                        "at": now_iso()}
                    changed = True
                    continue
                dk = dir_key(cluster, d)
                if dk in self.inspect_pending or (dk in self.inspect_dirs and not force):
                    continue
                todo.setdefault(cluster, {})[d] = None
            added = 0
            for cluster, dirs in todo.items():
                dirs = list(dirs)
                for i in range(0, len(dirs), INSPECT_CHUNK):
                    chunk = dirs[i:i + INSPECT_CHUNK]
                    self.inspect_pending.update(dir_key(cluster, d) for d in chunk)
                    self._enqueue({"kind": "inspect", "cluster": cluster, "dirs": chunk,
                                   "label": L(f"查看 {cluster} 上 {len(chunk)} 个目录",
                                              f"Reading {len(chunk)} folder(s) on {cluster}"),
                                   "steps": 1})
                    added += len(chunk)
            if changed and not added:
                self.version += 1
            return added

    def worker(self):
        while True:
            with self.lock:
                while not self.queue:
                    self.cv.wait()
                self.current = self.queue.popleft()
            task = self.current
            try:
                if task["kind"] == "refresh":
                    self.run_refresh(task)
                else:
                    self.run_inspect(task)
            except Exception as e:  # noqa: BLE001
                with self.lock:
                    self.results.setdefault("_errors", {})["worker"] = L(f"后台任务出错: {e}",
                                                                      f"Background task failed: {e}")
            finally:
                with self.lock:
                    self.current = None
                    self.step_label = ""
                    self.activity = {}
                    if not self.queue:
                        self.batch_total = self.batch_done = 0
                    self.version += 1
                self.save_cache()

    def _step(self, label):
        with self.lock:
            self.step_label = label
            self.version += 1

    def _activity(self, cluster, label=None):
        """并行刷新：记下 / 清掉某个集群正在做的事，进度条显示所有在做的"""
        with self.lock:
            if label is None:
                self.activity.pop(cluster, None)
            else:
                self.activity[cluster] = label
            labels = list(self.activity.values())  # L(zh, en) 是 {"zh", "en"}：两种语言各拼一份
            self.step_label = L(*(" · ".join(x[k] if isinstance(x, dict) else str(x) for x in labels)
                                  for k in ("zh", "en"))) if labels else ""
            self.version += 1

    def _step_done(self):
        with self.lock:
            self.batch_done += 1
            self.version += 1

    # ---------------- 排队等待预测 ----------------
    def annotate(self, r):
        """标出不会开始的排队 job（never_run = 匹配到的原因），再给其余排队 job 加上
        模型预测的开始时间（ml_est）"""
        sides = dependency_sides(r.get("jobs", {}))
        sched = self.scheduler_for(r.get("name"))
        for jid, j in r.get("jobs", {}).items():
            j["n_tasks"] = array_tasks(jid)  # 排队中的 array 合并记录代表几个 task，其它都是 1
            # never_run = 不会自己开始的排队原因；其中 held = 被挂起、自己 release 就能跑，
            # 其余是真的跑不起来（要改参数 / 重交）
            kind = self.stuck_kind(sched, j)
            j["never_run"] = (j.get("reason") or "").strip("()") if kind else ""
            j["held"] = kind == "held"
            # 在排队，但还在等前置 job：前端单独显示成"等依赖"，不算真正在排队
            j["dep_wait"] = j["state"] in PENDING and waiting_on_dependency(j)
            j["dep_on"] = sides.get(jid, "")  # run = 依赖链的根在跑，queue = 根还在排队
        if self.predictor and r.get("jobs"):
            try:
                self.predictor.annotate(r)
                self.predictor.annotate_overview(r)
            except Exception as e:  # noqa: BLE001  预测出错不影响刷新
                r.setdefault("warnings", []).append(L(f"等待预测出错: {e}", f"Wait prediction failed: {e}"))

    def annotate_all(self):
        """模型换了（启动时加载 / 重新训练）：用新模型重新预测现有结果"""
        with self.lock:
            # 从缓存读进来时 results 和 last_good 是两份对象（连不上的集群 results 里是旧数据的副本）
            seen = {}
            for r in list(self.last_good.values()) + list(self.results.values()):
                if isinstance(r, dict) and id(r.get("jobs")) not in seen:
                    seen[id(r.get("jobs"))] = True
                    self.annotate(r)
            self.version += 1

    def maybe_train_model(self):
        """还没有模型，或者模型超过 wait_model_retrain_days 天：自动训练一次（后台，几秒）"""
        p = self.predictor
        if not p or not p.available or p.training or not self.waitlog:
            return
        days = self.config.get("wait_model_retrain_days", 7) or 0
        meta = p.bundle["meta"] if p.bundle else None
        if meta and (not days or (datetime.now() - datetime.fromisoformat(meta["trained_at"])).days < days):
            return
        if not meta:  # 还没有模型（或者旧模型读不了）：每次启动只自动试一次，失败了（比如数据太少）等手动
            if self.auto_train_tried:
                return
            self.auto_train_tried = True
        self.train_model()

    def train_model(self):
        """在自己的线程里训练（几秒），不占 SSH 队列。返回 False = 已经在训练了"""
        if not self.predictor or not self.predictor.claim():
            return False
        with self.waitlog.lock:
            rows = [dict(r) for r in self.waitlog.rows.values()]

        def run():
            ok = self.predictor.train(rows, predictor.Snapshots(waitlog_obj=self.waitlog))
            if ok:
                self.annotate_all()
            else:
                with self.lock:
                    self.version += 1
        threading.Thread(target=run, daemon=True).start()
        with self.lock:
            self.version += 1
        return True

    def model_status(self):
        if not self.predictor:
            return {"enabled": False}
        st = self.predictor.status()
        return {"enabled": True, **st, "error": as_l(st["error"]) if st["error"] else None}

    def suggest(self, req):
        if not self.predictor or not self.predictor.bundle:
            return []
        with self.lock:
            results = {c["name"]: self.last_good[c["name"]] for c in self.clusters()
                       if c["name"] in self.last_good}
            return self.predictor.suggest(results, req)

    def check_waitlog_size(self):
        """waitlog 文件夹超过上限就停止写入（页面上会提醒）。返回 True = 还能写"""
        limit_mb = self.config.get("waitlog_max_mb", 500) or 0
        if limit_mb <= 0:
            self.waitlog_full = None
            return True
        size_mb = waitlog.dir_size(self.waitlog_dir) / 1048576
        full = {"size_mb": round(size_mb, 1), "limit_mb": limit_mb} if size_mb > limit_mb else None
        with self.lock:
            if full != self.waitlog_full:
                self.version += 1
            self.waitlog_full = full
        return full is None

    def maybe_backup_waitlog(self):
        """点"立即刷新"时调用：最新的备份超过 waitlog_backup_days 天就打一个新的 tar.gz"""
        days = self.config.get("waitlog_backup_days", 7)
        if not self.waitlog or not waitlog.backup_due(self.waitlog_dir, self.backup_dir, days):
            return
        with self.lock:
            self.batch_total += 1
        self._step(L("备份 waitlog", "Backing up waitlog"))
        try:
            if self.waitlog.store:  # 备份里放 CSV（和以前一样，看得懂、能导回去）
                self.waitlog.export_csv()
            waitlog.make_backup(self.waitlog_dir, self.backup_dir,
                                self.config.get("waitlog_backup_keep", 10))
            with self.lock:
                self.results.get("_errors", {}).pop("waitlog_backup", None)
        except Exception as e:  # noqa: BLE001  备份失败不影响刷新
            with self.lock:
                self.results.setdefault("_errors", {})["waitlog_backup"] = L(
                    f"备份 waitlog 出错: {e}", f"Failed to back up waitlog: {e}")
        self._step_done()

    def run_refresh(self, task):
        only = task.get("only")
        clusters = [c for c in self.clusters() if only is None or c["name"] in only]
        with self.lock:
            self.refresh_left = [c["name"] for c in clusters]
        if task.get("manual") and only is None:
            self.maybe_backup_waitlog()
        force = task.get("force", True)

        def one(c):
            name = c["name"]
            self._activity(name, L(f"刷新 {name}", f"Refreshing {name}"))
            try:
                try:
                    r = self.poll_cluster(c, force)
                except Exception as e:  # noqa: BLE001  一个集群出错不影响别的集群
                    r = {"name": name, "ok": False, "error": L(f"刷新出错: {e}", f"Refresh failed: {e}"),
                         "warnings": [], "jobs": {}, "qos": []}
                with self.model_lock:
                    self.annotate(r)
                with self.lock:
                    self.store_result(r)
                if r.get("ok"):
                    self.auto_check_running(name)  # 在跑 job 的状态图标（job_type 插件的设置可以关）
                if r["ok"] and self.waitlog and self.check_waitlog_size():
                    try:
                        with self.model_lock:
                            self.waitlog.update(r)
                            if self.predictor:
                                self.predictor.set_runs(self.waitlog)  # 预测用的"我的用量"
                        with self.lock:
                            self.results.get("_errors", {}).pop("waitlog", None)
                    except Exception as e:  # noqa: BLE001  记录失败不影响刷新
                        with self.lock:
                            self.results.setdefault("_errors", {})["waitlog"] = L(
                                f"写 waitlog 出错: {e}", f"Failed to write waitlog: {e}")
            finally:
                with self.lock:
                    if name in self.refresh_left:
                        self.refresh_left.remove(name)
                self._activity(name)
                self._step_done()
            self.save_cache()

        # 各集群同时 ssh（每个集群还是一次 ssh）；refresh_parallel: 1 = 一个接一个
        par = min(len(clusters), max(1, int(self.config.get("refresh_parallel", 8) or 1)))
        if par <= 1:
            for c in clusters:
                one(c)
        else:
            with concurrent.futures.ThreadPoolExecutor(par, thread_name_prefix="refresh") as ex:
                for f in [ex.submit(one, c) for c in clusters]:
                    f.result()
        if only is not None:  # 只刷新了某几个集群：全局的"上次刷新"和自动刷新计时不动
            return
        with self.lock:
            self.last_refresh = now_iso()
            self.results.get("_errors", {}).pop("worker", None)
        self.auto_wake.set()  # 自动刷新从这次刷新重新计时
        self.maybe_train_model()

    def store_result(self, r):
        name = r["name"]
        if r["ok"]:
            r["at"] = now_iso()
            r["stale_since"] = None
            r["just_done"] = finished_between(self.last_good.get(name), r)
            self.last_good[name] = r
            self.results[name] = r
            return
        prev = self.last_good.get(name)
        if prev:  # 连不上时继续显示上一次的数据，前端标成旧数据
            self.results[name] = {**prev, "ok": False, "error": r["error"],
                                  "need_input": r.get("need_input", False), "warnings": [],
                                  "stale_since": prev["at"]}
        else:
            self.results[name] = {**r, "at": None, "stale_since": None}

    def run_inspect(self, task):
        cluster, dirs = task["cluster"], task["dirs"]
        self._step(task["label"])
        dks = [dir_key(cluster, d) for d in dirs]
        try:
            self.inspect_now(cluster, dirs)
        finally:
            with self.lock:
                self.inspect_pending.difference_update(dks)
            self._step_done()

    def inspect_now(self, cluster, dirs, light=False):
        """读一批工作目录（一次 ssh）。light = 刷新后自动检查在跑的 job：不算 du、不读文件结尾和 LOOP，
        只跑标了 auto 的便宜插件，结果并进已有的记录（不覆盖展开时读到的文件内容）"""
        c = self.cluster_by_name(cluster)
        cfg = self.config
        with self.lock:
            # 每个目录里有哪些 job（给 {id} 模式用，各找各的 slurm 输出），新的在前
            ids_in = {d: [] for d in dirs}
            for jid, j in self._jobs_of(cluster).items():
                if j.get("workdir") in ids_in:
                    ids_in[j["workdir"]].append(jid)
        plan = [(d, sorted({base_jid(x) for x in ids_in[d]}, key=lambda x: -int(x)
                           if x.isdigit() else 0)[:MAX_IDS_PER_DIR]) for d in dirs]
        results = {}
        blocked = self.auth_blocked.get(cluster)
        if not c:
            err = L("集群已经不在 config 里了", "Cluster is no longer in config")
        elif blocked and time.time() < blocked["until"]:
            err = L("集群需要 2FA，先在终端登录一次再试",
                    "Cluster needs 2FA: log in once in a terminal, then retry")
        else:
            du_timeout = 0 if light else cfg.get("dir_size_timeout_seconds", 20)
            blocks = pluginhost.shell_blocks(self.plugin_reg, cfg, c, auto_only=light)
            # 单个集群可以有自己的 inspect_files（比如 SGE 的输出文件叫 name.o12345）
            cmd = jobfiles.build_cmd(
                plan, [] if light else (c.get("inspect_files") or cfg.get("inspect_files", jobfiles.DEFAULT_PATTERNS)),
                cfg.get("inspect_tail_lines", 30), du_timeout=du_timeout,
                loop_file=None if light else cfg.get("loop_file", "OUTCAR"), plugin_blocks=blocks)
            ptime = sum(int(p.timeout or cfg.get("plugin_timeout_seconds", 20)) for p in self.plugin_reg.enabled("folder")
                        if p.auto or not light)
            timeout = cfg.get("ssh_timeout_seconds", 15) * 2 + (du_timeout + ptime) * len(dirs)
            purpose = "auto-check" if light else "inspect"
            try:
                ok, out, err = run_ssh(c["ssh_host"], cmd, timeout)
                self.record_ssh(c["name"], "ok" if ok else "timeout" if err == "ssh timeout" else "conn", purpose, err)
            except NeedInput as e:
                ok, out, err = False, "", L(f"需要交互输入（2FA/密码）：{e}",
                                            f"Interactive input required (2FA/password): {e}")
                self.record_ssh(c["name"], "need_input", purpose, str(e))
            if ok:
                parsed = jobfiles.parse_output(out)
                for n, (d, _) in enumerate(plan):
                    results[d] = parsed.get(n) or {"error": L("没拿到输出", "No output")}
                    if results[d].get("loop"):
                        results[d]["loop"]["warn"] = jobfiles.loop_warning(results[d]["loop"], cfg)
                    raw = results[d].pop("plugins", None) if isinstance(results[d], dict) else None
                    if raw:  # 插件在本机分析：给它目录里的文件和这个目录里的 job
                        with self.lock:
                            here = [dict(j) for j in self._jobs_of(cluster).values() if j.get("workdir") == d]
                        results[d]["plugins"] = pluginhost.run_analyze(self.plugin_reg, raw, {
                            "config": cfg, "cluster_cfg": c, "cluster": cluster, "dir": d, "jobs": here,
                            "running": any(j.get("state") in ACTIVE for j in here),
                            "files": [e["name"] for e in results[d].get("ls", [])], "ls": results[d].get("ls", []),
                            "count": results[d].get("count"), "size_kb": results[d].get("size_kb")})
                        results[d]["health"] = pluginhost.health(results[d]["plugins"])
                err = None
            else:
                err = err or L("ssh 失败", "ssh failed")
        with self.lock:
            for d in dirs:
                dk = dir_key(cluster, d)
                res = results.get(d) or {"error": err}
                old = self.inspect_dirs.get(dk)
                if light and old and not old.get("error") and not res.get("error"):
                    # 自动检查只更新插件结果 / 状态 / 文件数，展开时读到的文件内容、大小留着
                    old.update({k: res[k] for k in ("plugins", "health", "count", "exists") if k in res}, auto_at=now_iso())
                elif light and res.get("error"):
                    continue  # 自动检查失败不覆盖已有的
                else:
                    self.inspect_dirs[dk] = {**res, "dir": d, "at": now_iso(), **({"light": True} if light else {})}
            self.version += 1

    def auto_check_running(self, cluster):
        """刷新完以后：在跑 job 的目录跑一遍便宜的插件（job_type 判类型 + 各程序的 auto 检查），给作业状态前的图标用。
        job_type 插件关了、或者它的 auto_check_running 关了就不做"""
        reg = self.plugin_reg
        if not reg.is_enabled("job_type") or not reg.option("job_type", "auto_check_running", True):
            return
        with self.lock:
            dirs = list(dict.fromkeys(j["workdir"] for j in self._jobs_of(cluster).values()
                                      if j.get("state") in ACTIVE and j.get("workdir") and j.get("live", True)))
        dirs = dirs[:int(reg.option("job_type", "auto_max_dirs", 20))]
        if dirs:
            self._activity(cluster, L(f"检查 {cluster} 在跑的 job（{len(dirs)} 个目录）",
                                      f"Checking running jobs on {cluster} ({len(dirs)} folders)"))
            try:
                self.inspect_now(cluster, dirs, light=True)
            except Exception as e:  # noqa: BLE001  自动检查出错不影响刷新
                print(f"auto check {cluster}: {type(e).__name__}: {e}")

    def next_auto_refresh(self):
        """下次自动刷新的时间戳：上次刷新（手动的也算）+ 间隔；关掉了返回 None"""
        if self.auto_minutes <= 0:
            return None
        try:
            last = datetime.fromisoformat(self.last_refresh).timestamp() if self.last_refresh else 0
        except ValueError:
            last = 0
        return max(last + self.auto_minutes * 60, time.time() if not last else 0)

    def auto_refresh_loop(self):
        while True:
            due = self.next_auto_refresh()
            if due is None:
                self.auto_wake.wait()
            elif due > time.time():
                self.auto_wake.wait(min(due - time.time(), 3600))
            else:
                self.enqueue_refresh(force=False)
                # 刷新完成后 last_refresh 会变；完成前不重复排队（enqueue_refresh 自己也会去重）
                self.auto_wake.wait(60)
            self.auto_wake.clear()

    def set_auto_refresh(self, minutes):
        self.auto_minutes = max(int(minutes), 0)
        tmp = SETTINGS_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"auto_refresh_minutes": self.auto_minutes}, f)
        os.replace(tmp, SETTINGS_PATH)
        self.auto_wake.set()
        with self.lock:
            self.version += 1

    def start(self):
        threading.Thread(target=self.worker, daemon=True).start()
        threading.Thread(target=self.auto_refresh_loop, daemon=True).start()
        self.maybe_train_model()  # 第一次用：还没有模型就先训练一个
        # 默认不自动刷新；但如果一次都没拉过（没有缓存），启动时拉一次
        if self.config.get("refresh_on_start", False) or not self.last_good:
            self.enqueue_refresh(force=True)

    # ---------------- 给前端的数据 ----------------
    def progress(self):
        # 调用方已持有 self.lock
        busy = self.current is not None or bool(self.queue)
        return {
            "busy": busy,
            "label": self.step_label or (self.current or {}).get("label", ""),
            "done": self.batch_done,
            "total": self.batch_total,
            "queued": len(self.queue),
            "refresh_queued": any(t["kind"] == "refresh" for t in self.queue)
                              or (self.current or {}).get("kind") == "refresh",
            # 还在等刷新的集群：正在刷的这一轮里没刷完的 + 排着的刷新要刷的
            "refreshing": sorted(set(self.refresh_left if (self.current or {}).get("kind") == "refresh" else [])
                                 | {n for t in self.queue if t["kind"] == "refresh"
                                    for n in (t.get("only") or [c["name"] for c in self.clusters()])}),
        }

    def get_status(self):
        with self.lock:
            return {"version": self.version, "progress": self.progress()}

    def get_state(self):
        with self.lock:
            clusters, jobs, errors = [], [], []
            used = self.used_partitions()
            by_limit = self.wait_by_limit()
            for c in self.clusters():
                name = c["name"]
                r = self.results.get(name)
                if not r:
                    clusters.append({"name": name, "ok": None, "error": None, "qos": [],
                                     "backlog": None, "at": None, "never": True,
                                     "visible": c.get("visible", True) is not False, "hidden_qos": list(c.get("hidden_qos") or []),
                                     "ssh": self.ssh_summary(name)})
                    continue
                if not r["ok"]:
                    errors.append(prefixed(f"{name}: ", r["error"]))
                errors.extend(prefixed(f"{name}: ", w) for w in r.get("warnings", []))
                stale = bool(r.get("stale_since"))
                for j in r.get("jobs", {}).values():
                    ins = self.inspect_dirs.get(dir_key(name, j["workdir"])) if j.get("workdir") else None
                    h = (ins or {}).get("health")  # 插件对这个目录的结论（作业状态前的图标、8786 的 health 列）
                    jobs.append({**j, "stale": stale, **({"health": {**h, "at": ins.get("auto_at") or ins.get("at")}} if h else {})})
                clusters.append({
                    "name": name, "ok": r["ok"],
                    "error": as_l(r["error"]) if r.get("error") else None,
                    "need_input": r.get("need_input", False),
                    "stale_since": r.get("stale_since"), "at": r.get("at"),
                    "load_private": r.get("load_private", False), "qos": r.get("qos", []),
                    "notes": [as_l(n) for n in r.get("notes") or []], "pie_by": c.get("pie_by"),
                    "sched_version": r.get("sched_version"),
                    "scheduler": r.get("scheduler", "slurm"), "qos_label": r.get("qos_label", "QoS"),
                    "features": r.get("features", sorted(schedulers.ALL_FEATURES)),
                    "backlog": r.get("backlog"), "overview": r.get("overview"), "sched_stats": r.get("sched_stats"),
                    "just_done": r.get("just_done"), "fairshare": r.get("fairshare"),
                    # 我交过 job 的分区（waitlog 历史 + 现在能看到的，含刚结束的）：没交过的饼图收进"更多"
                    "visible": c.get("visible", True) is not False,
                    "hidden_qos": list(c.get("hidden_qos") or []),
                    "ssh": self.ssh_summary(name),
                    "show_partitions": list(c.get("show_partitions") or []),
                    "fold_partitions": list(c.get("fold_partitions") or []),
                    # 我的 job 按申请时限分组的实际等待（差别明显的分区才有）：饼图旁边"过去按时限"那行
                    "wait_by_limit": by_limit.get(name),
                    "used_partitions": sorted(used.get(name, set())
                                              | {p for j in r.get("jobs", {}).values()
                                                 for p in (j.get("partition") or "").split(",") if p}),
                })
            errors.extend(as_l(e) for e in self.results.get("_errors", {}).values())
            inspect, pending = self.inspect_view(jobs)
            # parse_constant：inf / nan（json 里是 Infinity / NaN）换成 null，浏览器的 JSON.parse 不认它们
            return json.loads(json.dumps({
                "version": self.version,
                "progress": self.progress(),
                "jobs": jobs,
                "clusters": clusters,
                "updated_at": self.last_refresh,
                "auto_refresh": {"minutes": self.auto_minutes,
                                 "next": (datetime.fromtimestamp(self.next_auto_refresh(), timezone.utc).isoformat()
                                          if self.auto_minutes > 0 else None)},
                "errors": errors,
                "inspect": inspect,
                "inspect_pending": pending,
                # 带报告的插件（网页上"插件报告"那一块，按需拉 /api/report/<name>）
                "reports": [{"name": p.name, "title": p.report.get("title") or p.display, "title_zh": p.report.get("title_zh")}
                            for p in self.plugin_reg.reports()],
                "alerts": self.alerts(jobs),
                "model": self.model_status(),
                "settings": {"dir_size_warn_gb": float(self.plugin_reg.option("dir_size", "warn_gb", self.config.get("dir_size_warn_gb", 30))),
                             "drain_warn_days": self.config.get("drain_warn_days", 3),
                             "drain_bad_days": self.config.get("drain_bad_days", 10),
                             "dir_files_warn": int(self.plugin_reg.option("dir_size", "max_files", self.config.get("dir_files_warn", 50)))},
            }), parse_constant=lambda _: None)

    def inspect_view(self, jobs):
        """把按目录存的信息展开成每个 job 一份：只留这个 job 自己的 {id} 文件，
        并注明同目录还有哪些 job。调用方已持有 self.lock。"""
        by_dir = {}
        for j in jobs:
            if j.get("workdir"):
                by_dir.setdefault(dir_key(j["cluster"], j["workdir"]), []).append(j["id"])
        view, pending = {}, []
        for j in jobs:
            key = f"{j['cluster']}:{j['id']}"
            if key in self.inspect_job_err:
                view[key] = self.inspect_job_err[key]
                continue
            if not j.get("workdir"):
                continue
            dk = dir_key(j["cluster"], j["workdir"])
            if dk in self.inspect_pending:
                pending.append(key)
            ins = self.inspect_dirs.get(dk)
            if ins:
                me = base_jid(j["id"])
                view[key] = {**ins,
                             "files": [f for f in ins.get("files", [])
                                       if f.get("for_id", "") in ("", me)],
                             "shared": [x for x in by_dir[dk] if x != j["id"]]}
        return view, pending

    def plugin_report(self, name, days=None):
        """带报告的 jobs 插件（比如 carbon）：给它过去的 job（waitlog 的 jobs.csv，最全）和现在缓存里的 job
        （最近结束的有 cpu_eff / max_rss），按需算。插件没开 / 没有报告返回 None"""
        p = self.plugin_reg.get(name)
        if not p or not p.report or not self.plugin_reg.is_enabled(name):
            return None
        rows = []
        if self.waitlog:
            with self.waitlog.lock:
                rows = [dict(r) for r in self.waitlog.rows.values()]
        with self.lock:
            jobs = [dict(j) for r in self.last_good.values() if isinstance(r, dict) for j in (r.get("jobs") or {}).values()]
        ctx = {"history": rows, "jobs": jobs, "days": days, "config": self.config, "options": p.options(self.config),
               "clusters": self.clusters(), "now": datetime.now()}
        return p.call("report", ctx)

    def stuck_kind(self, sched, j):
        """排队中、但排原因说明不会自己开始的：'held' = 被挂起，自己 release 就能跑；
        'never' = 真的跑不起来（要改参数 / 重交）；其它返回 ''"""
        if j["state"] not in PENDING:
            return ""
        reason = (j.get("reason") or "").strip("()")
        pats = self.config.get("never_run_reasons", DEFAULT_NEVER_RUN) or []
        if not reason or not any(fnmatch.fnmatchcase(reason, p) for p in pats):
            return ""
        # BadConstraints 但 Slurm 给了预计开始时间：其实在正常排队（比如分区列表里混了装不下的分区，
        # 其他分区能跑），不算挂起；没有预计开始时间的（优先级被设成 0 的那种）才需要 release
        if reason == "BadConstraints" and j.get("start"):
            return ""
        return "held" if sched and sched.releasable(reason) else "never"

    # ---------------- ssh 记录：每次真的连了集群就记一笔（成功 / 失败类型） ----------------
    def record_ssh(self, cluster, kind, purpose, error=""):
        """kind: ok / timeout / conn（连不上 / 被断开）/ need_input（要 2FA / 密码）/ cmd（连上了但命令都失败）"""
        now = time.time()
        with self.lock:
            log = [x for x in self.ssh_log.get(cluster, []) if now - x[0] < 7 * 86400][-500:]
            log.append([now, kind == "ok", kind, purpose, "" if kind == "ok" else str(as_l(error) if error else "")[:200]])
            self.ssh_log[cluster] = log

    def ssh_summary(self, cluster):
        """调用方已持有 self.lock"""
        log = self.ssh_log.get(cluster, [])
        now = time.time()
        day = [x for x in log if now - x[0] < 86400]
        streak = 0
        for x in reversed(log):
            if x[1]:
                break
            streak += 1
        iso = lambda t: datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="seconds") if t else None
        last_ok = next((x[0] for x in reversed(log) if x[1]), None)
        last_fail = next((x for x in reversed(log) if not x[1]), None)
        kinds = {}
        for x in day:
            if not x[1]:
                kinds[x[2]] = kinds.get(x[2], 0) + 1
        return {"fail_streak": streak, "tries_24h": len(day), "fails_24h": sum(1 for x in day if not x[1]),
                "fail_kinds_24h": kinds, "last_ok": iso(last_ok), "last_fail": iso(last_fail[0]) if last_fail else None,
                "last_fail_kind": last_fail[2] if last_fail else None, "tries_7d": len(log),
                "fails_7d": sum(1 for x in log if not x[1])}

    # ---------------- 8786 用：agent 触发刷新的限频、sbatch --test-only 估计开始时间 ----------------
    def last_ssh_try(self, cluster, purpose="refresh"):
        with self.lock:
            return next((x[0] for x in reversed(self.ssh_log.get(cluster, [])) if x[3] == purpose), None)

    def estimate(self, cluster, req):
        """在集群上对假想的 job 跑 sbatch --test-only（不会提交），问 Slurm 什么时候能开始。
        req: partition（逗号分隔，不写 = 我现在有 job 的分区）、qos、nodes、ntasks、cpus_per_task、gpus、mem、time_h，
        或者 like=<jobid>：照着这个 job 的申请（分区、QoS、节点数、任务数、GPU、内存、时限）估。
        返回 (rows, error)；rows = [{partition, request, start, procs, nodes, note}]"""
        import shlex
        c = self.cluster_by_name(cluster)
        sched = self.scheduler_for(cluster)
        if not c or not sched or sched.kind != "slurm":
            return None, "estimate needs a Slurm cluster"
        now = time.time()
        blocked = self.auth_blocked.get(cluster)
        if blocked and now < blocked["until"]:
            return None, "NEED_2FA: log in once in a terminal first"
        gap = self.config.get("estimate_min_seconds", 30)
        num = lambda k, d=None: str(int(float(req[k]))) if str(req.get(k) or "").replace(".", "", 1).isdigit() else d
        prefix, jobs = "", (self.last_good.get(cluster) or {}).get("jobs", {})
        if req.get("like"):
            j = jobs.get(str(req["like"]))
            if not j:
                return None, f"job {req['like']} not found on {cluster}"
            # 已经在排队的 job：直接给 squeue 的预计开始时间和原因（test-only 不考虑 QoS 上限和排队顺序，差得很远），不 ssh
            if j.get("state") in PENDING and str(req.get("force_test") or "") not in ("1", "true"):
                return [{"partition": j.get("partition"), "request": f"queued job {j['id']} (squeue, not test-only)",
                         "start": j.get("start") or None, "procs": j.get("cpus"), "nodes": j.get("nodelist") or None,
                         "note": f"reason={j.get('never_run') or j.get('reason') or '-'}"}], None
            parts = [x for x in (j.get("partition") or "").split(",") if x]
            qos, nodes = j.get("qos") or "", j.get("nnodes") or "1"
            gpus = str(j.get("gpus") or 0)
            tl = j.get("time_limit") or "1:00:00"
            mem = j.get("mem") or ""
            # 任务数 squeue 没有，用 scontrol 现查（拿不到就按 CPU 数）
            prefix = f"n=$(scontrol show job {shlex.quote(j['id'])} 2>/dev/null | grep -oE 'NumTasks=[0-9]+' | head -1 | cut -d= -f2); "
            ntasks, cpt = "${n:-" + str(int(j.get("cpus") or 1)) + "}", None
        else:
            parts = [x for x in (req.get("partition") or "").split(",") if x] or sorted(
                {p for jj in jobs.values() if jj.get("state") in ACTIVE | PENDING for p in (jj.get("partition") or "").split(",") if p})
            qos, nodes, gpus, mem = req.get("qos") or "", num("nodes", "1"), num("gpus", "0"), req.get("mem") or ""
            ntasks, cpt = num("ntasks") or num("cpus", "1"), num("cpus_per_task")
            h = float(req.get("time_h") or 24)
            tl = f"{int(h)}:{int(round((h % 1) * 60)):02d}:00"
        if not parts:
            return None, "no partition given and no jobs to copy one from"
        if not re.fullmatch(r"[\w.,:@=+-]*", qos + mem + tl + nodes + gpus) or any(not re.fullmatch(r"[\w.-]+", p) for p in parts):
            return None, "bad parameters"
        opts = f"{('-q ' + qos) if qos else ''} -N {nodes} -n {ntasks} {('-c ' + cpt) if cpt else ''} " \
               f"{('--gres=gpu:' + gpus) if gpus != '0' else ''} {('--mem=' + mem) if mem else ''} -t {tl}"
        last = self.last_ssh_try(cluster, "estimate")  # 只有真的要 ssh 时才限频（上面查已排队 job 的不 ssh）
        if last and time.time() - last < gap:
            return None, f"rate limited: one estimate per {gap}s per cluster (last {time.time() - last:.0f}s ago)"
        cmd = prefix + "; ".join(f"echo @@EST {p}; sbatch --test-only -p {p} {opts} --wrap=true 2>&1 | tail -n 2" for p in parts)
        try:
            ok, out, err = run_ssh(c["ssh_host"], cmd, self.config.get("ssh_timeout_seconds", 15) * 2)
        except NeedInput as e:
            self.record_ssh(cluster, "need_input", "estimate", str(e))
            return None, f"NEED_2FA: {e}"
        self.record_ssh(cluster, "ok" if ok else "timeout" if err == "ssh timeout" else "conn", "estimate", err)
        if not ok:
            return None, f"ssh failed: {err}"
        rows, cur = [], None
        for line in out.splitlines():
            m = re.match(r"@@EST (\S+)", line.strip())
            if m:
                shown = re.sub(r"\$\{n:-(\d+)\}", r"<NumTasks of job, else \1>", re.sub(r"\s+", " ", opts).strip())
                cur = {"partition": m.group(1), "request": shown, "start": None, "procs": None, "nodes": None, "note": ""}
                rows.append(cur)
                continue
            if cur is None or not line.strip():
                continue
            # 'Job 208149 to start at 2026-12-02T15:41:31 a using 128 processors on nodes node-w12a-002 in partition hbm'
            #（有的版本时间后面多一个字段）
            m = re.search(r"to start at (\S+)\s+(?:\S+\s+)?using (\d+) processors on nodes (\S+)", line)
            if m:
                cur.update(start=m.group(1), procs=int(m.group(2)), nodes=m.group(3))
            elif not cur["start"]:
                cur["note"] = (cur["note"] + " " + line.strip()).strip()[:200]
        return rows, None

    def wait_by_limit(self):
        """waitlog.wait_by_limit 的结果，按 waitlog 的行数缓存（get_state 调得很勤）"""
        if not self.waitlog:
            return {}
        with self.waitlog.lock:
            key = (len(self.waitlog.rows), datetime.now().strftime("%Y%m%d%H"))
            if getattr(self, "_wbl_key", None) == key:
                return self._wbl
            rows = list(self.waitlog.rows.values())
        self._wbl_key, self._wbl = key, waitlog.wait_by_limit(rows)
        return self._wbl

    def used_partitions(self):
        """waitlog 里记过的我的 job 用过 / 申请过的分区：{集群: {分区}}（没开 waitlog 时为空）"""
        out = {}
        if not self.waitlog:
            return out
        with self.waitlog.lock:
            rows = list(self.waitlog.rows.values())
        for row in rows:
            ps = out.setdefault(row.get("cluster", ""), set())
            for p in (row.get("partition") or "").split(",") + [row.get("run_partition") or ""]:
                if p.strip():
                    ps.add(p.strip())
        return out

    def scheduler_for(self, cluster):
        """config 里这个集群的 Scheduler 对象；集群不在 config 里了 / 类型不认识时 None"""
        c = next((c for c in self.config.get("clusters", []) if c.get("name") == cluster), None)
        try:
            return schedulers.make(c, self.config) if c else None
        except (KeyError, ValueError):
            return None

    def alerts(self, jobs):
        """界面上的小提醒。调用方已持有 self.lock。"""
        out = []
        if self.waitlog_full:
            out.append({"type": "waitlog_full", "dir": self.waitlog_dir, **self.waitlog_full})
        # 0) 排队原因说明永远不会开始（依赖失败、申请超过分区 / QoS 单个 job 的上限、被 hold ……）
        never = {}
        for j in jobs:
            if j.get("never_run") and j.get("live", True):
                never.setdefault((j["cluster"], j["never_run"]), []).append(j)
        for (cluster, reason), js in sorted(never.items()):
            ids = sorted((j["id"] for j in js), key=sort_jobid)
            sched = self.scheduler_for(cluster)  # 自己能放出来的（BadConstraints、被自己 hold 的）给一条命令
            out.append({"type": "never_run", "cluster": cluster, "reason": reason, "jobs": ids,
                        "held": bool(sched) and sched.releasable(reason),
                        "release": None,  # release 命令由 slurm_release 插件（patch_alerts）填
                        "stale": any(j.get("stale") for j in js)})
        # 1) 读过的目录：OUTCAR 的 LOOP 时间不对劲（VASP，只报还在跑的）+ 插件报的问题（warn / error）
        by_dir = {}
        for j in jobs:
            if j.get("workdir"):
                by_dir.setdefault(dir_key(j["cluster"], j["workdir"]), []).append(j)
        for dk, ins in sorted(self.inspect_dirs.items()):
            if dk not in by_dir:
                continue
            cluster, _, d = dk.partition("\u0000")
            ids = sorted(j["id"] for j in by_dir[dk])
            warn = (ins.get("loop") or {}).get("warn")
            running_here = sorted(j["id"] for j in by_dir[dk] if j["state"] in ACTIVE)
            if warn and running_here and self.plugin_reg.is_enabled("vasp_status"):
                out.append({"type": "slow_loop", "cluster": cluster, "dir": d, "jobs": running_here,
                            "loop": ins["loop"], "reason": warn})
            for pname, pr in (ins.get("plugins") or {}).items():
                if not self.plugin_reg.is_enabled(pname):
                    continue
                for f in pr.get("findings") or []:
                    if f.get("level") in ("warn", "error"):
                        out.append({"type": "plugin", "cluster": cluster, "dir": d, "jobs": ids, "plugin": pname,
                                    "level": f["level"], "message": f["message"], "action": f.get("action")})
        # 2) "看 job 列表"的插件（plugins/ 里 kind = jobs）：快超时、同目录多个 job、目录太大、release 提示……
        ctx = {"jobs": jobs, "inspect": dict(self.inspect_dirs), "config": self.config, "scheduler_for": self.scheduler_for,
               "dir_key": dir_key, "split_key": lambda k: tuple(k.split("\u0000", 1))}
        for p in self.plugin_reg.enabled("jobs"):
            try:
                pctx = {**ctx, "options": p.options(self.config)}
                out.extend(p.call("alerts", pctx) or [])
                for cluster in sorted({j["cluster"] for j in jobs}):
                    for f in p.call("analyze_jobs", {**pctx, "cluster": cluster, "jobs": [j for j in jobs if j["cluster"] == cluster]}) or []:
                        if str(f.get("level", "")).lower() in ("warn", "error"):
                            out.append({"type": "plugin", "cluster": cluster, "dir": f.get("dir") or "", "jobs": list(f.get("jobs") or []),
                                        "plugin": p.name, "level": f["level"].lower(), "message": str(f.get("message", ""))[:500],
                                        "action": f.get("action")})
            except Exception as e:  # noqa: BLE001  插件的 bug 不影响别的提醒
                print(f"plugin {p.name} alerts failed: {type(e).__name__}: {e}")
        for p in self.plugin_reg.enabled("jobs"):
            try:
                p.call("patch_alerts", out, {**ctx, "options": p.options(self.config)})
            except Exception as e:  # noqa: BLE001
                print(f"plugin {p.name} patch_alerts failed: {type(e).__name__}: {e}")
        return out

    def poll_cluster(self, c, force=False):
        cfg = self.config
        name = c["name"]
        now = time.time()
        blocked = self.auth_blocked.get(name)
        if blocked and not force and now < blocked["until"]:
            retry = datetime.fromtimestamp(blocked["until"]).strftime("%H:%M")
            return {"name": name, "ok": False, "need_input": True,
                    "error": suffixed(blocked["error"], f"（{retry} 自动重试，或登录后点立即刷新）",
                                      f" (auto retry at {retry}, or log in and click Refresh)"),
                    "warnings": [], "jobs": {}, "qos": []}

        try:
            sched = schedulers.make(c, cfg)
        except ValueError as e:
            return {"name": name, "ok": False, "error": str(e), "warnings": [], "jobs": {}, "qos": []}
        sched.features -= set(self.auto_off.get(name, {}))
        sched.version = self.sched_version.get(name)
        timeout = cfg.get("ssh_timeout_seconds", 15)
        with_load = sched.has("cluster_load")
        refresh_s = cfg.get("qos_info_refresh_minutes", 30) * 60
        cached = self.qos_info.get(name)
        with_qos_info = sched.has("qos_info") and (cached is None or now - cached["fetched_at"] > refresh_s)
        bl_cached = self.backlog.get(name) if sched.has("backlog") else None
        with_backlog = sched.has("backlog") and (
            bl_cached is None
            or now - bl_cached["fetched_at"] > cfg.get("backlog_refresh_minutes", 5) * 60
        )
        steps = sched.steps({"history_hours": cfg.get("history_hours", 48), "load": with_load,
                             "qos_info": with_qos_info, "backlog": with_backlog,
                             "partition_info": sched.has("partition_info"),
                             "fairshare": sched.has("fairshare")})

        timeout_total = timeout * (2 if with_backlog else 1)
        try:
            ok, out, err = run_ssh(c["ssh_host"], build_remote_cmd(steps), timeout_total)
        except NeedInput as e:
            msg = L(f"需要交互输入（2FA/密码）：{e}。请先在终端里手动 ssh {c['ssh_host']} 登录一次",
                    f"Interactive input required (2FA/password): {e}. "
                    f"Log in once with `ssh {c['ssh_host']}` in a terminal")
            with self.lock:
                self.auth_blocked[name] = {
                    "until": now + cfg.get("auth_retry_minutes", 10) * 60, "error": msg}
            self.record_ssh(name, "need_input", "refresh", str(e))
            return {"name": name, "ok": False, "need_input": True, "error": msg,
                    "warnings": [], "jobs": {}, "qos": []}
        with self.lock:
            self.auth_blocked.pop(name, None)
        if not ok:
            self.record_ssh(name, "timeout" if err == "ssh timeout" else "conn", "refresh", err)
            return {"name": name, "ok": False, "error": err or "ssh failed", "warnings": [],
                    "jobs": {}, "qos": []}

        sections, failed = split_sections(out)
        version = sched.parse_version(sections)
        if version:
            self.sched_version[name] = version  # 下次刷新按版本挑命令写法
        off = sched.unavailable(err, failed)
        if off:
            self.auto_off.setdefault(name, {}).update(off)
            sched.features -= set(off)
        warnings = []
        required = sched.required_sections()
        if "END" not in sections or required <= failed:
            names = "/".join(sorted(x.lower() for x in required))
            self.record_ssh(name, "cmd", "refresh", err[-200:] or f"{names} failed")
            return {"name": name, "ok": False, "error": err[-300:] or L(f"{names} 都失败了", f"{names} all failed"),
                    "warnings": [], "jobs": {}, "qos": []}
        self.record_ssh(name, "ok", "refresh")
        quiet = sched.optional_sections()
        if self.auto_off.get(name):
            # 做不到的功能：一条说明代替"xxx 命令失败"
            quiet = quiet | {s for f in self.auto_off[name] for s in FEATURE_SECTIONS.get(f, ())}
        # 卡片上的灰色说明（长期如此，不是故障，不进上方的错误框）
        notes = [L(zh, en) for zh, en in dict.fromkeys((self.auto_off.get(name) or {}).values())]
        for sec in sorted(failed):
            # 积压分析 / 分区信息失败会在各自的面板里说明，这里不重复报
            if not sec.startswith("BL_") and sec not in quiet:
                warnings.append(L(f"{sec.lower()} 命令失败", f"{sec.lower()} command failed"))

        with self.lock:
            prev_jobs = dict((self.last_good.get(name) or {}).get("jobs", {}))
        jobs = sched.parse_jobs(sections, prev_jobs)

        if with_qos_info:
            cached = {**sched.parse_qos_info(sections), "fetched_at": time.time()}
            with self.lock:
                self.qos_info[name] = cached
        if not sched.has("qos_info"):
            cached = {"assoc": [], "limits": {}}
        load = sched.parse_load(sections) if with_load else {}
        combo_load = sched.parse_combo_load(sections) if with_load else {}
        part_info = sched.parse_partitions(sections) if sched.has("partition_info") else None
        # 有的集群（比如 PrivateData=jobs）只能看到自己的 job，
        # 这时"全集群"数字其实就是你自己的，没有参考价值，标记一下前端显示为隐藏
        mine_active = sum(ntasks(j) for j in jobs.values() if j["state"] in ACTIVE | PENDING)
        load_total = sum(v["running"] + v["pending"] for v in load.values())
        load_private = with_load and load_total == mine_active
        if load_private:
            load, combo_load, with_load = {}, {}, False

        if with_backlog:
            try:
                result, model = sched.analyze_backlog(sections)
            except Exception as e:  # noqa: BLE001
                result, model = {"ok": False, "error": L(f"积压分析出错: {e}",
                                                       f"Backlog analysis failed: {e}")}, None
            result["fetched_at"] = datetime.now(timezone.utc).isoformat()
            bl_cached = {"result": result, "model": model, "fetched_at": now}
            with self.lock:
                self.backlog[name] = bl_cached
        if bl_cached:
            for j in jobs.values():
                if j["state"] in PENDING and j.get("live"):
                    j["wait_est"] = sched.estimate_job(j, bl_cached["model"])

        fairshare = None
        if sched.has("fairshare"):
            try:
                fairshare = sched.parse_fairshare(sections, jobs)
            except Exception as e:  # noqa: BLE001
                warnings.append(L(f"fairshare 解析出错: {e}", f"Fairshare parsing failed: {e}"))
        if fairshare:
            for jid, p in fairshare.pop("jobs").items():
                if jid in jobs:
                    jobs[jid]["prio"] = p
            if bl_cached and bl_cached.get("model"):
                try:
                    sched.add_worst_case(fairshare, bl_cached["model"])
                except Exception as e:  # noqa: BLE001  最坏估计算不出来不影响别的
                    warnings.append(L(f"最坏估计出错: {e}", f"Worst-case estimate failed: {e}"))
            fairshare.pop("order", None)

        stuck = {jid: self.stuck_kind(sched, j) for jid, j in jobs.items()}
        qos_table = self.build_qos_table(c, jobs, cached, load, with_load, stuck)
        bl_result = bl_cached["result"] if bl_cached else None
        try:
            sched_stats = sched.parse_sched_stats(sections)
        except Exception:  # noqa: BLE001  拿不到不影响别的
            sched_stats = None
        return {"name": name, "ok": True, "error": None, "warnings": warnings, "notes": notes, "sched_stats": sched_stats,
                "sched_version": ".".join([str(version[0])] + [f"{x:02d}" for x in version[1:2]] + [str(x) for x in version[2:]])
                if version else None,  # Slurm 的写法：19.05.5
                "history_ok": sched.has("history") and sched.HISTORY_SECTION not in failed,
                "load_private": load_private, "scheduler": sched.kind,
                "features": sorted(sched.features), "qos_label": sched.qos_label,
                "backlog": bl_result, "fairshare": fairshare, "jobs": jobs, "qos": qos_table,
                "overview": self.build_overview(c, jobs, qos_table, part_info, combo_load,
                                                with_load and sched.PARTITION_LOAD,
                                                cached["limits"], bl_result, stuck)}

    @staticmethod
    def build_overview(c, jobs, qos_table, part_info, combo, with_combo, limits, bl, stuck=None):
        """QoS → 分区 的树：QoS 面板、分区表、排队积压合成一张。

        Slurm 里 QoS 和分区是两回事：分区 = 一批节点（在哪跑），QoS = 规则（限额、优先级、
        最长时间）。每个 job 选一个 QoS + 一个（或几个）分区，是多对多的。一个 QoS 下面挂哪些分区：
          1. config.yaml 里这个集群写了 qos_partitions 就按写的
          2. 分区的 AllowQos / DenyQos 写明了 → 按规则（比如 young：cpu 只允许 freecpu,test,nolimit）
          3. AllowQos=ALL（或者不知道）→ 看实际见过的组合：全集群的 squeue + 你自己的 job
             （包括已经结束的）；你只有一个 QoS 时（比如 sulis 的 normal），所有分区都挂在它下面
        没挂到任何一个 QoS 下面的分区放进"其他分区"。
        分区自己也可以有 QoS（sulis 的 part_compute 等），它的限额对这个分区里所有 job 生效。"""
        def parts_of(j):
            return [p for p in (j.get("partition") or "").split(",") if p]

        seen = set(combo)  # 见过的 (QoS, 分区)
        mine = {}  # (QoS, 分区) -> 我的 运行/排队
        sides = dependency_sides(jobs)
        stuck = stuck or {}
        for jid, j in jobs.items():
            q = j.get("qos") or ""
            for p in parts_of(j):
                seen.add((q, p))
                if j["state"] in ACTIVE | PENDING:
                    # pending 里包括等依赖的（dep，其中 dep_run = 依赖链的根在跑的）、被挂起的（held）
                    # 和不会开始的（never），这三种互不重叠。前端：运行 (+dep_run) / 排队 (+其余等依赖的) + 挂起 + 不会开始
                    m = mine.setdefault((q, p), {"running": 0, "pending": 0, "dep": 0, "dep_run": 0,
                                                 "held": 0, "never": 0})
                    n = ntasks(j)  # array：按 task 数（QoS 的 MaxJobsPU 也是按 task 算的）
                    m["running" if j["state"] in ACTIVE else "pending"] += n
                    k = stuck.get(jid, "")
                    if k:
                        m[k] += n
                    else:
                        m["dep"] += n * (jid in sides)
                        m["dep_run"] += n * (sides.get(jid) == "run")

        parts = {r["name"]: dict(r) for r in part_info or []}
        for _, p in sorted(seen):  # 只在 job 里见过的分区（比如 SGE 的并行环境）
            parts.setdefault(p, {"name": p, "allow_qos": None, "deny_qos": [], "part_qos": ""})
        bl_parts = {x["name"]: x for x in bl.get("partitions", [])} if bl and bl.get("ok") else {}
        for p, info in parts.items():
            tot_m = [v for (_, pp), v in mine.items() if pp == p]
            tot_a = [v for (_, pp), v in combo.items() if pp == p]
            info.update({
                "mine_running": sum(v["running"] for v in tot_m),
                "mine_pending": sum(v["pending"] for v in tot_m),
                "mine_dep": sum(v["dep"] for v in tot_m),
                "mine_dep_run": sum(v["dep_run"] for v in tot_m),
                "mine_held": sum(v["held"] for v in tot_m),
                "mine_never": sum(v["never"] for v in tot_m),
                "all_running": sum(v["running"] for v in tot_a) if with_combo else None,
                "all_pending": sum(v["pending"] for v in tot_a) if with_combo else None,
                "part_qos_limits": limits.get(info.get("part_qos")) if info.get("part_qos") else None,
            })
            b = bl_parts.get(p)
            if b:
                info["backlog"] = {"cpu_min": b["cpu_min"], "cpu_max": b["cpu_max"], "gpu": b["gpu"]}

        override = {str(k): [str(x) for x in (v or [])] for k, v in (c.get("qos_partitions") or {}).items()}
        user_qos = [r["name"] for r in qos_table]

        def attached(q, p):
            if q in override:
                return p in override[q]
            info = parts[p]
            if q in (info.get("deny_qos") or []):
                return False
            if info.get("allow_qos") is not None:
                return q in info["allow_qos"]
            return (q, p) in seen or len(user_qos) == 1

        groups, used = [], set()
        for row in qos_table:
            q = row["name"]
            children = []
            for p in parts:
                if not attached(q, p):
                    continue
                used.add(p)
                m, a = mine.get((q, p), {}), combo.get((q, p), {})
                children.append({"name": p, "mine_running": m.get("running", 0),
                                 "mine_pending": m.get("pending", 0), "mine_dep": m.get("dep", 0),
                                 "mine_dep_run": m.get("dep_run", 0),
                                 "mine_held": m.get("held", 0), "mine_never": m.get("never", 0),
                                 "all_running": a.get("running", 0) if with_combo else None,
                                 "all_pending": a.get("pending", 0) if with_combo else None})
            groups.append({"qos": row["name"], "children": children})

        # 收进"其他分区"的：config 里 hide_partitions 写了的（支持通配符），和现在一个 job 都没有的
        # （看得到全集群就按全集群，看不到就按你自己的）。树里不显示，但"交到哪里"的建议
        # 仍然会考虑没有 job 的分区（空分区可能正好最快），config 隐藏的不考虑
        hide = [str(x) for x in (c.get("hide_partitions") or [])]
        for p, info in parts.items():
            n = (info["all_running"] or 0) + (info["all_pending"] or 0) if with_combo else \
                info["mine_running"] + info["mine_pending"]
            info["hidden"] = "config" if any(fnmatch.fnmatchcase(p, pat) for pat in hide) \
                else "empty" if n == 0 else ""
        for g in groups:
            for ch in g["children"]:
                ch["hidden"] = parts[ch["name"]]["hidden"]
        other = [p for p in parts if p not in used or parts[p]["hidden"]]
        return {"groups": groups, "other": other, "partitions": parts,
                "part_info": part_info is not None}

    @staticmethod
    def build_qos_table(c, jobs, cached, load, with_load, stuck=None):
        """QoS 列表优先用 config.yaml 里写的；没写就用 sacctmgr assoc 查到的；
        再补上你当前 job 实际用到的 QoS。"""
        configured = normalize_qos_config(c.get("qos"))
        configured_names = {r["name"] for r in configured}
        rows = list(configured) or [{"name": q, "note": ""} for q in cached["assoc"]]
        seen = {r["name"] for r in rows}
        for rec in sorted(jobs.values(), key=lambda r: r["qos"]):
            q = rec.get("qos")
            if q and q not in seen:
                rows.append({"name": q, "note": ""})
                seen.add(q)
        sides = dependency_sides(jobs)
        stuck = stuck or {}

        table = []
        for r in rows:
            q = r["name"]
            mine = [j for j in jobs.values() if j.get("qos") == q]
            lim = cached["limits"].get(q, {})
            table.append({
                "name": q,
                "note": r["note"],
                "configured": q in configured_names,
                # array 按 task 数算（排队中的 123_[1-100] 是 100 个）
                "mine_running": sum(ntasks(j) for j in mine if j["state"] in ACTIVE),
                "mine_pending": sum(ntasks(j) for j in mine if j["state"] in PENDING),
                # 其中在等依赖 / 被挂起 / 不会开始的（都不算真正在排队，互不重叠；
                # mine_pending 仍然包括它们，waitlog / 模型用的是这个）
                "mine_dep": sum(ntasks(j) for j in mine if j["id"] in sides and not stuck.get(j["id"])),
                "mine_dep_run": sum(ntasks(j) for j in mine if sides.get(j["id"]) == "run" and not stuck.get(j["id"])),
                "mine_held": sum(ntasks(j) for j in mine if stuck.get(j["id"]) == "held"),
                "mine_never": sum(ntasks(j) for j in mine if stuck.get(j["id"]) == "never"),
                "all_running": load.get(q, {}).get("running", 0) if with_load else None,
                "all_pending": load.get(q, {}).get("pending", 0) if with_load else None,
                "max_jobs_pu": lim.get("max_jobs_pu", ""),
                "max_submit_pu": lim.get("max_submit_pu", ""),
                "max_wall": lim.get("max_wall", ""),
                "max_tres_pu": lim.get("max_tres_pu", ""),
            })
        return table


app = Flask(__name__)
config = load_config()
backend = Backend(config)


def parse_allow_from(items):
    """config.yaml 的 allow_from：IP 或网段列表；不写 = 谁都能看"""
    nets = []
    for item in items or []:
        try:
            nets.append(ipaddress.ip_network(str(item).strip(), strict=False))
        except ValueError:
            print(f"allow_from: ignoring invalid entry {item!r}")
    return nets


ALLOW_FROM = parse_allow_from(config.get("allow_from"))


@app.before_request
def check_client_ip():
    """监听 0.0.0.0 时只让 allow_from 里的地址看（页面和接口都一样）"""
    if not ALLOW_FROM:
        return None
    try:
        ip = ipaddress.ip_address(request.remote_addr or "")
    except ValueError:
        abort(403)
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    if not any(ip in net for net in ALLOW_FROM):
        abort(403)
    return None


@app.route("/")
def index():
    lang = str(config.get("language") or "").lower()
    return render_template("index.html", default_lang=lang if lang in ("zh", "en") else "")


# 装成 Chrome / 安卓应用（PWA）：清单 + 一个什么都不缓存的 service worker（Chrome 要求有）。
# 注意 Chrome 只允许 https 或 localhost 的页面装成独立应用，局域网 http 只能"添加到主屏幕"
@app.route("/manifest.webmanifest")
def manifest():
    return app.response_class(json.dumps({
        "name": "HPC Job Dashboard", "short_name": "HPC jobs", "id": "./", "start_url": "./", "scope": "./",
        "display": "standalone", "background_color": "#0f1117", "theme_color": "#161922",
        "icons": [{"src": "static/icon-192.png", "sizes": "192x192", "type": "image/png"},
                  {"src": "static/icon-512.png", "sizes": "512x512", "type": "image/png"},
                  {"src": "static/icon-maskable-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"}],
    }), mimetype="application/manifest+json")


@app.route("/sw.js")
def service_worker():
    # 不缓存任何东西：每次都从服务器拿最新的数据（只是满足"可安装"的要求）
    js = ("self.addEventListener('install', e => self.skipWaiting());\n"
          "self.addEventListener('activate', e => e.waitUntil(self.clients.claim()));\n"
          "self.addEventListener('fetch', e => {});\n")
    return app.response_class(js, mimetype="text/javascript", headers={"Cache-Control": "no-cache"})


# 网页上 job 的状态图标只要这几样；目录的完整内容（ls、文件结尾、插件输出）展开时再用 /api/inspect_detail 拿
INSPECT_SLIM = ("health", "at", "auto_at", "error", "exists", "light")


@app.route("/api/jobs")
def api_jobs():
    state = backend.get_state()
    state["inspect"] = {k: {f: v[f] for f in INSPECT_SLIM if f in v} for k, v in (state.get("inspect") or {}).items()}
    return jsonify(state)


@app.route("/api/inspect_detail", methods=["POST"])
def api_inspect_detail():
    """展开的 job 的目录详情。body: {"keys": ["cluster:jobid", ...]}"""
    keys = (request.get_json(silent=True) or {}).get("keys") or []
    ins = backend.get_state().get("inspect") or {}
    return jsonify({k: ins[k] for k in keys[:200] if k in ins})


# 历史 / 趋势要扫一遍 waitlog（趋势要零点几秒）：waitlog 没变、5 分钟内的同样请求直接用上次的结果
_calc_cache, _calc_lock = {}, threading.Lock()


def cached_calc(key, fn):
    key = (key, backend.waitlog.version if backend.waitlog else 0, int(time.time() // 300))
    with _calc_lock:
        if key in _calc_cache:
            return _calc_cache[key]
    val = fn()
    with _calc_lock:
        if len(_calc_cache) > 32:
            _calc_cache.clear()
        _calc_cache[key] = val
    return val


@app.route("/api/report/<name>")
def api_report(name):
    """插件报告（MANIFEST 里有 "report" 的 jobs 插件）：?days=30（不写 = 全部）"""
    try:
        days = float(request.args.get("days") or 0) or None
    except ValueError:
        days = None
    p = backend.plugin_reg.get(name)
    opts = json.dumps(p.options(backend.config), sort_keys=True, default=str) if p else ""
    rep = cached_calc(("report", name, days, opts), lambda: backend.plugin_report(name, days))
    if rep is None:
        return jsonify({"ok": False, "error": L("插件没开，或者没有报告", "Plugin is off or has no report")})
    return jsonify({"ok": True, **rep})


COMPRESS_TYPES = {"application/json", "text/html", "text/javascript", "text/css", "text/plain",
                  "application/manifest+json"}


@app.after_request
def compress_and_etag(resp):
    """网页端口的文字回复：带 ETag（内容没变浏览器拿 304，不重新下载），浏览器支持就 gzip（JSON 小十几倍，
    手机上打开快很多）。只用标准库"""
    if resp.direct_passthrough or resp.status_code != 200 or resp.mimetype not in COMPRESS_TYPES \
            or "Content-Encoding" in resp.headers:
        return resp
    data = resp.get_data()
    if request.method == "GET":
        resp.set_etag(hashlib.md5(data).hexdigest())
        resp.headers.setdefault("Cache-Control", "no-cache")  # 可以存，但每次都要问一下服务器（ETag 对上就 304）
        resp.make_conditional(request)
        if resp.status_code == 304:
            return resp
    if len(data) > 1024 and "gzip" in request.headers.get("Accept-Encoding", ""):
        resp.set_data(gzip.compress(data, 5))
        resp.headers["Content-Encoding"] = "gzip"
        resp.headers["Vary"] = "Accept-Encoding"
    return resp


@app.route("/api/status")
def api_status():
    """很轻：前端每秒问一次，版本号变了才去拉 /api/jobs"""
    return jsonify(backend.get_status())


@app.route("/api/refresh", methods=["POST"])
def api_refresh():
    """把一次刷新放进后台队列，马上返回（不等 SSH）。body 里有 cluster 就只刷新这一个"""
    name = (request.get_json(silent=True) or {}).get("cluster")
    if name is not None and not backend.cluster_by_name(name):
        return jsonify({"ok": False, "error": f"unknown cluster {name}"}), 400
    queued = backend.enqueue_refresh(force=True, manual=True, only=name)
    return jsonify({"ok": True, "queued": queued})


@app.route("/api/pie_group", methods=["POST"])
def api_pie_group():
    """网页上把分区的饼图拖进"显示"或"更多（折叠）"：写进 config.yaml 这个集群的
    show_partitions / fold_partitions。body: {"cluster", "partition", "group": "show" | "fold" | "auto"}"""
    body = request.get_json(silent=True) or {}
    name, part, group = body.get("cluster"), body.get("partition"), body.get("group")
    c = backend.cluster_by_name(name) if isinstance(name, str) else None
    if not c or not isinstance(part, str) or not part or len(part) > 200 or group not in ("show", "fold", "auto"):
        return jsonify({"ok": False, "error": "bad request"}), 400
    if not os.path.exists(CONFIG_PATH):
        return jsonify({"ok": False, "error": L("没有 config.yaml（先运行 python3 install.py）",
                                                "no config.yaml (run python3 install.py first)")}), 400
    lists = {k: [x for x in (c.get(k) or []) if x != part] for k in ("show_partitions", "fold_partitions")}
    if group != "auto":
        lists[group + "_partitions"].append(part)
    try:
        set_cluster_lists(CONFIG_PATH, name, lists)
    except (OSError, ValueError, yaml.YAMLError) as e:
        return jsonify({"ok": False, "error": str(e)}), 500
    with backend.lock:
        c.update(lists)
        backend.version += 1
    return jsonify({"ok": True, **lists})


@app.route("/api/plugins")
def api_plugins():
    """插件面板：每个插件的清单、状态（本机缺依赖 / 集群上缺依赖 / 停用）"""
    off = set(config.get("plugins_disabled") or [])
    reg = backend.plugin_reg
    return jsonify({"plugins": [{**p.info(), "enabled": p.name not in off, "why_off": reg.why_off(p), "values": p.options(config)}
                                for p in reg.all],
                    "errors": [{"source": s_, "error": e} for s_, e in reg.errors],
                    "user_dir": pluginhost.user_dir()})


@app.route("/api/plugins/toggle", methods=["POST"])
def api_plugins_toggle():
    """启用 / 停用一个插件：写进 config.yaml 的 plugins_disabled（顶层列表），马上生效"""
    body = request.get_json(silent=True) or {}
    name, on = body.get("name"), body.get("enabled")
    if not backend.plugin_reg.get(name) or not isinstance(on, bool):
        return jsonify({"ok": False, "error": "bad request"}), 400
    off = [x for x in (config.get("plugins_disabled") or []) if x != name] + ([] if on else [name])
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, encoding="utf-8") as f:
                text = configedit.set_top_list(f.read(), "plugins_disabled", off)
            if (yaml.safe_load(text) or {}).get("plugins_disabled", []) != off:
                raise ValueError("config.yaml edit did not round-trip")
            tmp = CONFIG_PATH + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(text)
            os.replace(tmp, CONFIG_PATH)
        except (OSError, ValueError, yaml.YAMLError) as e:
            return jsonify({"ok": False, "error": str(e)}), 500
    config["plugins_disabled"] = off
    backend.plugin_reg.load_enabled()  # 刚打开的插件现在才 import（关掉的不用卸载，下次重启就不加载了）
    with backend.lock:
        backend.version += 1
    return jsonify({"ok": True, "plugins_disabled": off})


@app.route("/api/plugins/settings", methods=["POST"])
def api_plugins_settings():
    """插件中心里改一个设置项：按 MANIFEST settings 的类型检查，写进 config.yaml 的 plugin_options，马上生效。
    body: {"name", "key", "value"}；value = null 恢复默认"""
    body = request.get_json(silent=True) or {}
    p = backend.plugin_reg.get(body.get("name"))
    key, val = body.get("key"), body.get("value")
    if not p or key not in p.settings:
        return jsonify({"ok": False, "error": "unknown plugin or setting"}), 400
    typ = p.settings[key].get("type", "string")
    try:
        if val is not None:
            val = float(val) if typ == "number" else bool(val) if typ == "boolean" else str(val)
            if typ == "number" and val == int(val):
                val = int(val)
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": f"{key} must be a {typ}"}), 400
    opts = {k: dict(v) for k, v in (config.get("plugin_options") or {}).items()}
    mine = opts.setdefault(p.name, {})
    if val is None or val == p.settings[key].get("default"):
        mine.pop(key, None)
    else:
        mine[key] = val
    opts = {k: v for k, v in opts.items() if v}
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, encoding="utf-8") as f:
                text = configedit.set_top_value(f.read(), "plugin_options", opts)
            if ((yaml.safe_load(text) or {}).get("plugin_options") or {}) != opts:
                raise ValueError("config.yaml edit did not round-trip")
            tmp = CONFIG_PATH + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(text)
            os.replace(tmp, CONFIG_PATH)
        except (OSError, ValueError, yaml.YAMLError) as e:
            return jsonify({"ok": False, "error": str(e)}), 500
    config["plugin_options"] = opts
    with backend.lock:
        backend.version += 1
    return jsonify({"ok": True, "options": p.options(config)})


@app.route("/api/visibility", methods=["POST"])
def api_visibility():
    """顶上集群 / QoS 下拉框里的勾选框：显示还是隐藏（只影响网页显示，照样刷新），写进 config.yaml：
    集群 visible: false，QoS 写进这个集群的 hidden_qos。body: {"cluster", "qos"(可选), "visible": bool}"""
    body = request.get_json(silent=True) or {}
    name, qos, vis = body.get("cluster"), body.get("qos"), body.get("visible")
    c = backend.cluster_by_name(name) if isinstance(name, str) else None
    if not c or not isinstance(vis, bool) or (qos is not None and (not isinstance(qos, str) or not qos or len(qos) > 200)):
        return jsonify({"ok": False, "error": "bad request"}), 400
    if not os.path.exists(CONFIG_PATH):
        return jsonify({"ok": False, "error": L("没有 config.yaml（先运行 python3 install.py）",
                                                "no config.yaml (run python3 install.py first)")}), 400
    if qos is None:
        upd = {"visible": None if vis else False}
    else:
        hq = [x for x in (c.get("hidden_qos") or []) if x != qos] + ([] if vis else [qos])
        upd = {"hidden_qos": hq}
    try:
        set_cluster_lists(CONFIG_PATH, name, upd)
    except (OSError, ValueError, yaml.YAMLError) as e:
        return jsonify({"ok": False, "error": str(e)}), 500
    with backend.lock:
        for k, v in upd.items():
            if v is None or v == []:
                c.pop(k, None)
            else:
                c[k] = v
        backend.version += 1
    return jsonify({"ok": True})


@app.route("/api/settings", methods=["POST"])
def api_settings():
    """网页上改设置。body: {"auto_refresh_minutes": 0 / 360 / 720 / 1440 ...}"""
    body = request.get_json(silent=True) or {}
    try:
        minutes = int(body["auto_refresh_minutes"])
        if not 0 <= minutes <= 7 * 24 * 60:
            raise ValueError
    except (KeyError, TypeError, ValueError):
        return jsonify({"ok": False})
    backend.set_auto_refresh(minutes)
    return jsonify({"ok": True})


@app.route("/api/history")
def api_history():
    """排队历史（从 waitlog/jobs.csv）：?days=30&cluster=&qos=&q="""
    if not backend.waitlog:
        return jsonify({"ok": False, "error": L("没开 waitlog（config.yaml 里 waitlog: false）",
                                                "waitlog is off (waitlog: false in config.yaml)")})
    try:
        days = float(request.args.get("days") or 0) or None
    except ValueError:
        days = None
    args = (days, request.args.get("cluster", ""), request.args.get("qos", ""), request.args.get("q", "").strip())
    h = dict(cached_calc(("history",) + args, lambda: backend.waitlog.history(
        days=args[0], cluster=args[1], qos=args[2], search=args[3])))
    backups = waitlog.list_backups(backend.backup_dir)
    h.update({"ok": True, "last_backup": backups[-1][0].isoformat() if backups else None,
              "n_backups": len(backups),
              "backup_days": backend.config.get("waitlog_backup_days", 7)})
    return jsonify(h)


@app.route("/api/history.csv")
def api_history_csv():
    """导出排队记录（waitlog 的 jobs，全部列）：和"排队历史"同样的筛选 ?days=30&cluster=&qos=&q=，下载成 CSV"""
    import csv
    import io
    if not backend.waitlog:
        abort(404)
    try:
        days = float(request.args.get("days") or 0) or None
    except ValueError:
        days = None
    rows = backend.waitlog.export_rows(days=days, cluster=request.args.get("cluster", ""),
                                       qos=request.args.get("qos", ""), search=request.args.get("q", "").strip())
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=waitlog.JOB_COLUMNS, extrasaction="ignore")
    w.writeheader()
    w.writerows(rows)
    parts = ["waitlog-jobs", request.args.get("cluster") or "", f"{int(days)}d" if days else "all", datetime.now().strftime("%Y%m%d-%H%M")]
    name = "-".join(re.sub(r"[^\w.-]", "_", x) for x in parts if x) + ".csv"
    return app.response_class("\ufeff" + buf.getvalue(), mimetype="text/csv",   # BOM：Excel 打开中文不乱码
                              headers={"Content-Disposition": f'attachment; filename="{name}"'})


@app.route("/api/trends")
def api_trends():
    """趋势图（排队历史那一块）：?days=21"""
    if not backend.waitlog:
        return jsonify({"ok": False, "error": L("没开 waitlog", "waitlog is off")})
    try:
        days = min(max(float(request.args.get("days") or 21), 1), 365)
    except ValueError:
        days = 21
    return jsonify({"ok": True, **cached_calc(("trends", days), lambda: backend.waitlog.trends(days))})


@app.route("/api/model")
def api_model():
    return jsonify(backend.model_status())


@app.route("/api/model/train", methods=["POST"])
def api_model_train():
    """用 waitlog 重新训练等待预测模型（后台线程，几秒）"""
    if not backend.predictor or not backend.predictor.available:
        return jsonify({"ok": False})
    return jsonify({"ok": True, "started": backend.train_model()})


@app.route("/api/model/suggest", methods=["POST"])
def api_model_suggest():
    """新 job 交到哪里最快。body: {cpus, gpus, gpu_type, nodes, time_h, cluster}"""
    body = request.get_json(silent=True) or {}
    try:
        return jsonify({"ok": True, "items": backend.suggest(body)})
    except Exception as e:  # noqa: BLE001
        return jsonify({"ok": False, "error": as_l(L(f"预测出错: {e}", f"Prediction failed: {e}"))})


@app.route("/api/inspect", methods=["POST"])
def api_inspect():
    """看一批 job 的工作目录（放进后台队列）。body: {"keys": ["cluster:jobid", ...], "force": bool}"""
    body = request.get_json(silent=True) or {}
    added = backend.enqueue_inspect(body.get("keys", []), bool(body.get("force")))
    return jsonify({"ok": True, "added": added})


# 纯文本视图（给 Claude / curl 用）：网页端口下的 /text/...，以及单独的 text_port（默认 8786）
app.register_blueprint(textview.blueprint(backend), url_prefix="/text")
text_app = Flask("textview")
text_app.before_request(check_client_ip)
text_app.register_blueprint(textview.blueprint(backend))


def start_text_server():
    port = config.get("text_port", 8786)
    if not port:
        return
    from werkzeug.serving import make_server
    try:
        srv = make_server(config.get("host", "127.0.0.1"), port, text_app, threaded=True)
    except OSError as e:
        print(f"text_port {port}: {e}")
        return
    threading.Thread(target=srv.serve_forever, daemon=True, name="text-server").start()


# MCP 服务器（给 Claude Code 之类的 agent 当工具用，和 8786 同一套数据）：单独的 mcp_port（默认 8788，0 = 不开）
import mcpserver  # noqa: E402

mcp_app = Flask("mcp")
mcp_app.before_request(check_client_ip)
mcp_app.register_blueprint(mcpserver.blueprint(backend))


def start_mcp_server():
    port = config.get("mcp_port", 8788)
    if not port:
        return
    from werkzeug.serving import make_server
    try:
        srv = make_server(config.get("host", "127.0.0.1"), port, mcp_app, threaded=True)
    except OSError as e:
        print(f"mcp_port {port}: {e}")
        return
    threading.Thread(target=srv.serve_forever, daemon=True, name="mcp-server").start()


if __name__ == "__main__":
    backend.start()
    start_text_server()
    start_mcp_server()
    app.run(host=config.get("host", "127.0.0.1"), port=config.get("port", 8787), debug=False,
            threaded=True)
