# 给 AI agent 用：文本接口和 MCP

[← 返回 README](../../README.zh-CN.md) · [English](../agents.md)

和网页同一套数据，给 Claude 这类 agent 用：HTTP 纯文本（8786 端口），或者 MCP 工具（8788 端口）。和 dashboard 其他部分一样只读：要做的操作以命令的形式给出来，由人确认后执行。

## 文本接口（8786 端口）

监听 `text_port`（默认 8786，`0` = 不开；网页端口下的 `/text/...` 也一样），`allow_from` 同样生效。
`curl -s localhost:8786/` 会给出一段说明，没有上下文的 agent 也能上手：这是什么、怎么读、快速上手步骤、各种状态的意思、预计时间不准不能当硬依据。所有回答都是 TSV：第一行 `# <接口> generated=... clusterA=ok(age 12m) clusterB=STALE(age 41h: ...) help=GET /help`，第二行 `#` + 固定列名，一行一条、不截断、空值 `-`，最后可能有 `# summary:`。`?fmt=json` 给 jq，`?fmt=text`
是以前给人看的对齐格式，`?respect_view=1` 按网页上的隐藏 / 折叠设置过滤。

```bash
curl -s localhost:8786/status                          # 每个集群：数据多旧 / 为什么旧，我在跑 / 在排 / 等依赖 / 挂起 / 不会开始的数量
curl -s "localhost:8786/jobs?path=myproject/run1&state=ended&since=6h"   # 还有 name=<通配> cluster= partition= qos= state=running|pending|depend|held|never|failed|all
curl -s "localhost:8786/dirs?path=myproject"           # 按工作目录汇总（跨集群按最后两级目录对上）：集群、依赖链、头尾
curl -s "localhost:8786/attention?path=myproject"      # 挂起（+ release 命令）、不会开始、快超时、超时 / 失败 / OOM、重复、双交一边已开始（+ scancel）、哪里有空闲
curl -s "localhost:8786/capacity?cluster=mycluster"    # 每个分区：按节点大小的空闲节点 / CPU / GPU，我的 job 按大小分，额度用了 / 还剩，sdiag 回填深度
curl -s "localhost:8786/estimate?cluster=mycluster&like=123456"   # Slurm 自己的开始时间估计（sbatch --test-only，不会提交）
curl -s "localhost:8786/job/mycluster/123456?read=1"   # 一个 job + 它的目录（文本）
curl -s "localhost:8786/suggest?cpus=64&time_h=24"     # 新 job 交到哪里最快开始（文本；粗略的模型）
curl -s "localhost:8786/report?plugin=carbon&days=30"  # 插件报告
curl -s -X POST "localhost:8786/refresh?cluster=mycluster" # 刷新一个集群（或全部），等刷完再输出 /status
```

已结束的 job 带 `cpu_eff`（CPU 时间 / (实际时长 × CPU 数)；超线程节点满载时约 0.5）、`max_rss_mb` 和
`mem_eff`（峰值 / 申请的内存）。`POST /refresh` 有频率限制：每个集群每 `agent_refresh_min_minutes`（默认 2）分钟最多真的 ssh 一次，agent 循环轮询也不会压到调度器。集群可以在 `config.yaml` 里写 `path_aliases`，让软链接的两种路径都能被 `path=` 匹配。

## MCP 服务器（8788 端口）

和 8786 同一套数据，包成 [MCP](https://modelcontextprotocol.io) 工具，Claude Code 之类的 agent 可以直接当工具调用，不用先读说明再拼 curl。
Streamable HTTP 传输、直接回 JSON、不需要额外依赖；`config.yaml` 的 `mcp_port`（默认 8788，`0` = 不开），`allow_from` 同样生效。

```bash
claude mcp add --transport http hpc http://127.0.0.1:8788/mcp
```

工具：`hpc_guide`、`hpc_status`、`hpc_jobs`、`hpc_dirs`、`hpc_attention`、`hpc_capacity`、`hpc_job`、`hpc_estimate`、`hpc_refresh`，参数和输出和 8786 对应的接口一样（`fmt: "json"` 返回 JSON）。
