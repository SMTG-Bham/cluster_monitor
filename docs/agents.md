# For AI agents: text API and MCP

[← README](../README.md) · [中文](zh/agents.md)

The same data as the page, for agents such as Claude: plain text over HTTP (port 8786) or MCP tools (port 8788).
Both are read-only like the rest of the dashboard: actions come back as commands for a person to run.

## Text API (port 8786)

Plain-text endpoints on `text_port` (default 8786, `0` = off; also under `/text/...` on the page's port).
`allow_from` applies. `curl -s localhost:8786/` prints a short guide for an agent with no context
(what this is, how to read the output, quick start, what the states mean, that predicted times are rough).
Every answer is TSV: line 1 `# <endpoint> generated=... clusterA=ok(age 12m) clusterB=STALE(age 41h: ...) help=GET /help`,
line 2 `#` + fixed column names, one row per item, nothing truncated, `-` for empty, optional `# summary:` at the end.
`?fmt=json` for jq, `?fmt=text` for the older aligned human view; `?respect_view=1` applies the page's hidden / folded settings.

```bash
curl -s localhost:8786/status                          # per cluster: data age / why stale, my running / queued / on deps / held / won't start
curl -s "localhost:8786/jobs?path=myproject/run1&state=ended&since=6h"   # also name=<glob> cluster= partition= qos= state=running|pending|depend|held|never|failed|all
curl -s "localhost:8786/dirs?path=myproject"           # per work folder (matched across clusters by its last two levels): clusters, dependency chains, head / tail
curl -s "localhost:8786/attention?path=myproject"      # HELD (+ release command), NEVER, NEAR_TIMEOUT, ENDED_TIMEOUT / FAILED / OOM, DUP, DUAL_STARTED (+ scancel), IDLE_CAPACITY
curl -s "localhost:8786/capacity?cluster=mycluster"    # per partition: idle nodes / CPUs / GPUs by node size, my jobs by job size, QoS limits used / left, sdiag backfill depth
curl -s "localhost:8786/estimate?cluster=mycluster&like=123456"   # Slurm's own start estimate (sbatch --test-only, nothing submitted) for a job like this one
curl -s "localhost:8786/job/mycluster/123456?read=1"   # one job + its folder (text)
curl -s "localhost:8786/suggest?cpus=64&time_h=24"     # where a new job would start soonest (text; a rough model)
curl -s "localhost:8786/report?plugin=carbon&days=30"  # a plugin's report
curl -s -X POST "localhost:8786/refresh?cluster=mycluster" # refresh one cluster (or all), wait, then print /status
```

Ended jobs carry `cpu_eff` (CPU time / (elapsed × CPUs); about 0.5 at full load on hyper-threaded nodes), `max_rss_mb` and
`mem_eff` (peak / requested memory). `POST /refresh` is rate-limited to one real ssh per cluster per
`agent_refresh_min_minutes` (default 2), so agents polling in a loop don't hammer the schedulers.
A cluster can have `path_aliases: {"/rds/projects/...": "/home/me/project"}` in `config.yaml` so both spellings of a
symlinked folder match `path=`.

## MCP server (port 8788)

The same data as the text API, as [MCP](https://modelcontextprotocol.io) tools, so an agent such as Claude Code can call
them directly instead of reading the guide and building curl commands. Streamable HTTP transport, plain JSON replies, no
extra dependencies; `mcp_port` in `config.yaml` (default 8788, `0` = off); `allow_from` applies.

```bash
claude mcp add --transport http hpc http://127.0.0.1:8788/mcp
```

Tools: `hpc_guide`, `hpc_status`, `hpc_jobs`, `hpc_dirs`, `hpc_attention`, `hpc_capacity`, `hpc_job`, `hpc_estimate`, `hpc_refresh`
(same parameters and TSV output as the matching 8786 endpoints; `fmt: "json"` for JSON).
