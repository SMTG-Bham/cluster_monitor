"""
MCP 服务器（默认端口 8788）：和 8786 同一套数据和输出，只是包成 MCP 工具
=========================================================================
MCP（Model Context Protocol）让 Claude Code 之类的 agent 把这些查询当成自己的工具直接调用，
不用读说明再拼 curl。这里实现的是 Streamable HTTP 传输里最简单的一种：客户端 POST JSON-RPC 到 /mcp，
服务器直接回 JSON（不开 SSE 流）。没有第三方依赖，只用 Flask。

接到 Claude Code：  claude mcp add --transport http hpc http://127.0.0.1:8788/mcp
工具返回的文本和 8786 一样（第一行数据新鲜度，第二行列名，TSV），每个工具的 fmt 参数可以要 json。
"""

import uuid

from flask import Blueprint, Response, jsonify, request
from werkzeug.datastructures import MultiDict

import agentview
import textview

PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")

_S = {"type": "string"}
_PATH = {"type": "array", "items": {"type": "string"},
         "description": "work-folder substrings, all must match (AND); a value with * ? [ is a glob on the whole path"}
_FMT = {"type": "string", "enum": ["tsv", "json"], "description": "output format (default tsv)"}
_VIEW = {"type": "boolean", "description": "only clusters / QoS not hidden on the web page (default false: everything)"}

TOOLS = [
    {"name": "hpc_guide", "title": "How to use these HPC tools",
     "description": "Read first if you have no context: what the data is, how to read the TSV output, what the job states mean, "
                    "that predicted times are rough, and which tool answers which question.",
     "inputSchema": {"type": "object", "properties": {}}, "readonly": True},
    {"name": "hpc_status", "title": "Cluster status",
     "description": "One row per cluster: data age and why stale, my running / genuinely queued / on deps / held / won't-start counts, "
                    "ssh failure counts. Start here; data older than you can accept -> hpc_refresh.",
     "inputSchema": {"type": "object", "properties": {"cluster": _S, "respect_view": _VIEW, "fmt": _FMT}}, "readonly": True},
    {"name": "hpc_jobs", "title": "My jobs",
     "description": "My jobs as TSV with full ids, workdir, dependency, cpus/gpus/mem, start estimates, end/exit, CPU and memory efficiency of ended jobs.",
     "inputSchema": {"type": "object", "properties": {
         "path": _PATH, "name": {"type": "string", "description": "job name glob, e.g. j*_shift0.2*"},
         "cluster": _S, "partition": _S, "qos": _S,
         "state": {"type": "string", "enum": ["active", "running", "pending", "depend", "held", "never", "ended", "failed", "all"],
                   "description": "default active (running + queued + on deps + held + won't start)"},
         "since": {"type": "string", "description": "only jobs that ended within this window, e.g. 6h, 2d (use with state=ended)"},
         "respect_view": _VIEW, "fmt": _FMT}}, "readonly": True},
    {"name": "hpc_dirs", "title": "Jobs grouped by work folder",
     "description": "Running / queued jobs grouped by work folder, matched across clusters by the last two path levels (key=last2), "
                    "the last level (key=name) or the full path: which clusters, how many dependency chains, chain head / tail. "
                    "Use for 'where is this calculation, is it submitted twice'.",
     "inputSchema": {"type": "object", "properties": {"path": _PATH, "cluster": _S,
                                                      "key": {"type": "string", "enum": ["last2", "name", "full"]},
                                                      "respect_view": _VIEW, "fmt": _FMT}}, "readonly": True},
    {"name": "hpc_attention", "title": "Things that need action",
     "description": "One row per item, with a suggested action: HELD (+ release command), NEVER, NEAR_TIMEOUT, ENDED_TIMEOUT / FAILED / OOM, "
                    "DUP (several chains in one folder), DUAL_STARTED (submitted on two clusters, one side started: + scancel for the other), "
                    "IDLE_CAPACITY (my real queue is short and there is idle capacity within my limits). Confirm with the user before acting.",
     "inputSchema": {"type": "object", "properties": {
         "path": _PATH, "since": {"type": "string", "description": "window for ended jobs, default 24h"},
         "min_queue": {"type": "integer", "description": "IDLE_CAPACITY threshold, default 10"},
         "ignore": {"type": "string", "description": "cluster:partition pairs to leave out of IDLE_CAPACITY, comma separated"},
         "key": {"type": "string", "enum": ["last2", "name", "full"]}, "full": {"type": "boolean", "description": "expand long id lists"},
         "respect_view": _VIEW, "fmt": _FMT}}, "readonly": True},
    {"name": "hpc_capacity", "title": "Partition capacity and my limits",
     "description": "Per partition: idle nodes / CPUs / GPUs by node size, my jobs by job size, QoS limit used / left (quota_lim − quota_run = "
                    "how much more can run), MaxJobsPU / MaxSubmitPU left, what I could start right now, sdiag backfill depth vs queue length.",
     "inputSchema": {"type": "object", "properties": {"cluster": _S, "respect_view": _VIEW, "fmt": _FMT}}, "readonly": True},
    {"name": "hpc_job", "title": "One job in detail",
     "description": "Everything about one job (text); read=true first reads its work folder on the cluster (files, OUTCAR loop, output tails; "
                    "one ssh, up to 90 s).",
     "inputSchema": {"type": "object", "properties": {"cluster": _S, "jobid": _S, "read": {"type": "boolean"}},
                     "required": ["cluster", "jobid"]}, "readonly": False},
    {"name": "hpc_estimate", "title": "Slurm start estimate",
     "description": "like=<a queued job id>: that job's squeue start estimate (%S), pending reason and QoS usage (no ssh). Otherwise "
                    "(a hypothetical new job, or copying a running / ended job's request) runs sbatch --test-only on the cluster (nothing is "
                    "submitted; one ssh, at most once per 30 s per cluster). test-only ignores QoS limits and the real queue order and can "
                    "be off by weeks: only for a rough comparison between partitions, never to decide when a job will start. "
                    "Ask in tasks (ntasks): on hyper-threaded nodes 40 tasks take 80 CPUs.",
     "inputSchema": {"type": "object", "properties": {
         "cluster": _S, "like": {"type": "string", "description": "copy this job's request"},
         "partition": {"type": "string", "description": "comma separated; default: partitions where I have jobs"},
         "ntasks": {"type": "integer"}, "nodes": {"type": "integer"}, "cpus_per_task": {"type": "integer"},
         "gpus": {"type": "integer"}, "time_h": {"type": "number"}, "qos": _S, "mem": _S, "fmt": _FMT},
         "required": ["cluster"]}, "readonly": False},
    {"name": "hpc_why", "title": "Why hasn't this job started",
     "description": "One-line conclusion plus details for one job: state and pending reason, squeue start estimate, priority rank per "
                    "partition, my QoS usage vs limit, sdiag backfill depth vs queue length, idle capacity, dependencies. "
                    "Uses Slurm's own records, not sbatch --test-only.",
     "inputSchema": {"type": "object", "properties": {"cluster": _S, "jobid": _S}, "required": ["cluster", "jobid"]}, "readonly": True},
    {"name": "hpc_refresh", "title": "Refresh from the clusters",
     "description": "Have the dashboard ssh to one cluster (or all) and fetch fresh data, then return hpc_status. Rate-limited to one real "
                    "ssh per cluster per 2 minutes; clusters needing 2FA only work while the user's 2FA session is valid.",
     "inputSchema": {"type": "object", "properties": {"cluster": _S, "wait": {"type": "boolean", "description": "wait until done (default true)"}}},
     "readonly": False},
]


def _args(a):
    """工具参数 -> 和 8786 查询参数一样的 MultiDict（path 可以是列表）"""
    md = MultiDict()
    for k, v in (a or {}).items():
        if v is None:
            continue
        if isinstance(v, list):
            for x in v:
                md.add(k, str(x))
        elif isinstance(v, bool):
            md.add(k, "1" if v else "0")
        else:
            md.add(k, str(v))
    return md


def call_tool(backend, name, a):
    a = dict(a or {})
    fmt = "json" if a.pop("fmt", "tsv") == "json" else "tsv"
    if name == "hpc_guide":
        return agentview.GUIDE.replace("GET /", "/") + "\n(In MCP these endpoints are the hpc_* tools: /status -> hpc_status, " \
            "/jobs -> hpc_jobs, /dirs -> hpc_dirs, /attention -> hpc_attention, /capacity -> hpc_capacity, /job -> hpc_job, " \
            "/estimate -> hpc_estimate, /why -> hpc_why, POST /refresh -> hpc_refresh.)"
    if name == "hpc_refresh":
        cl = a.get("cluster")
        if cl and not backend.cluster_by_name(cl):
            raise ValueError(f"unknown cluster {cl}")
        note = textview.agent_refresh(backend, cl, a.get("wait", True) is not False)
        v = agentview.View(backend.get_state(), _args({"cluster": cl} if cl else {}), backend.cluster_by_name)
        return note + "\n" + agentview.render("status", v, *agentview.status(v))
    if name == "hpc_job":
        v = agentview.View(backend.get_state(), _args({}), backend.cluster_by_name)
        out = textview.agent_job(backend, a["cluster"], str(a["jobid"]), bool(a.get("read")))
        return agentview.head_line(f"job/{a['cluster']}/{a['jobid']}", v) + "\n" + out
    view = agentview.View(backend.get_state(), _args(a), backend.cluster_by_name)
    if name == "hpc_status":
        return agentview.render("status", view, *agentview.status(view), fmt=fmt)
    if name == "hpc_jobs":
        return agentview.render("jobs", view, *agentview.jobs(view), fmt=fmt)
    if name == "hpc_dirs":
        return agentview.render("dirs", view, *agentview.dirs(view), fmt=fmt)
    if name == "hpc_attention":
        def release(cluster, reason, ids):
            s = backend.scheduler_for(cluster)
            return s.release_command(reason, ids) if s else None
        return agentview.render("attention", view, *agentview.attention(view, view.state.get("alerts"), release), fmt=fmt)
    if name == "hpc_capacity":
        return agentview.render("capacity", view, *agentview.capacity(view), fmt=fmt)
    if name == "hpc_why":
        def release(cluster, reason, ids):
            s = backend.scheduler_for(cluster)
            return s.release_command(reason, ids) if s else None
        concl, det = agentview.why(view, a["cluster"], str(a["jobid"]), release)
        if fmt == "json":
            return agentview.render(f"why/{a['cluster']}/{a['jobid']}", view, ["field", "value"], det, concl, fmt="json")
        return agentview.head_line(f"why/{a['cluster']}/{a['jobid']}", view) + "\n# " + concl + "\n#field\tvalue\n" + \
            "\n".join(f"{k}\t{agentview.v(x)}" for k, x in det)
    if name == "hpc_estimate":
        cl = a.get("cluster")
        if not cl or not backend.cluster_by_name(cl):
            raise ValueError("need a valid cluster")
        rows, err = backend.estimate(cl, _args(a))
        cols = ["cluster", "partition", "request", "start_est", "procs", "nodes", "note"]
        if err:
            raise ValueError(err)
        return agentview.render("estimate", view, cols, [[cl, r["partition"], r["request"], r["start"], r["procs"], r["nodes"], r["note"] or None]
                                                         for r in rows],
                                agentview.estimate_summary(rows), fmt=fmt)
    raise KeyError(name)


def blueprint(backend, version="1"):
    bp = Blueprint("mcp", __name__)

    def handle(msg):
        """一条 JSON-RPC；通知（没有 id）返回 None"""
        mid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
        if mid is None:
            return None
        ok = lambda result: {"jsonrpc": "2.0", "id": mid, "result": result}
        err = lambda code, text: {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": text}}
        if method == "initialize":
            want = params.get("protocolVersion")
            return ok({"protocolVersion": want if want in PROTOCOLS else PROTOCOLS[0],
                       "capabilities": {"tools": {"listChanged": False}},
                       "serverInfo": {"name": "hpc-dashboard", "title": "HPC Job Dashboard", "version": version},
                       "instructions": "Read-only view of the user's HPC jobs (Slurm / SGE) on several clusters as of the dashboard's last "
                                       "refresh. Call hpc_guide first if you have no context; then hpc_status (data age), hpc_attention, "
                                       "hpc_dirs, hpc_jobs. Predicted times are rough. Confirm with the user before cancelling, releasing or submitting."})
        if method == "ping":
            return ok({})
        if method == "tools/list":
            return ok({"tools": [{k: v for k, v in t.items() if k != "readonly"}
                                 | {"annotations": {"readOnlyHint": t["readonly"], "openWorldHint": not t["readonly"]}} for t in TOOLS]})
        if method == "tools/call":
            name = params.get("name")
            if name not in {t["name"] for t in TOOLS}:
                return err(-32602, f"unknown tool {name}")
            try:
                text = call_tool(backend, name, params.get("arguments") or {})
                return ok({"content": [{"type": "text", "text": text}], "isError": False})
            except (KeyError, ValueError, TypeError) as e:
                return ok({"content": [{"type": "text", "text": f"error: {e}"}], "isError": True})
        return err(-32601, f"method not found: {method}")

    @bp.route("/mcp", methods=["POST"])
    def mcp():
        body = request.get_json(silent=True)
        if body is None:
            return jsonify({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}), 400
        replies = [r for r in (handle(m) for m in (body if isinstance(body, list) else [body])) if r is not None]
        if not replies:
            return Response(status=202)  # 只有通知
        resp = jsonify(replies if isinstance(body, list) else replies[0])
        if isinstance(body, dict) and body.get("method") == "initialize":
            resp.headers["Mcp-Session-Id"] = uuid.uuid4().hex
        return resp

    @bp.route("/mcp", methods=["GET"])
    def mcp_get():  # 不开服务器推送的 SSE 流
        return Response("SSE stream not supported; POST JSON-RPC to /mcp\n", status=405, headers={"Allow": "POST"})

    @bp.route("/mcp", methods=["DELETE"])
    def mcp_delete():  # 客户端结束会话：我们不存会话状态，直接 OK
        return Response(status=200)

    return bp
