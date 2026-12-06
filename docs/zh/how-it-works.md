# 原理

[← 返回 README](../../README.zh-CN.md) · [English](../how-it-works.md)

设计思路和必须遵守的原则（只读、不碰密码 / 2FA、只在你要求时 ssh、插件化……）见 [DESIGN.md](../DESIGN.md)（英文）。

## 网页和 ssh 是解耦的

所有远程操作都放进一个后台任务队列，网页上方的进度条显示后台正在干什么。打开网页时直接显示上一次的数据（重启也还在），不用等 ssh。**默认不自动刷新**，点"立即刷新"才去拉；想自动刷新就在页面上设，或者在 config.yaml 里设
`auto_refresh_minutes`。

每次刷新，对每个集群**一次 ssh**，各集群同时进行（`refresh_parallel`，设成 `1` 就一个接一个），跑这几条命令：
- `squeue --me -o ...` 拿当前排队/运行中的作业（含 QoS、依赖、预计开始时间）
- `sacct -X --starttime=now-Nhours ...` 拿最近 N 小时内已结束的作业
- `squeue -t RUNNING,PENDING -o '%q|%T'`（所有用户）统计每个 QoS 全集群的运行/排队数
- `sacctmgr show assoc / show qos`：你能用哪些 QoS、每个 QoS 的限额（这个基本不变，默认 30 分钟才查一次）
- `squeue --all` + `sinfo`：排队积压估计（逻辑来自 godot.py，见 `backlog.py`），比较重，默认 5 分钟才拉一次

## ssh 和 2FA

**这不是通过 API/REST 连集群，就是普通的 `ssh <host> <command>`**，所以：
- 需要你本机能用 ssh key 登录各集群登录节点（ssh key + agent，或者 key 没设密码）
- 需要 2FA 的集群：2FA 在有效期内就能直接用。程序**不会**替你输验证码——服务器一旦真的弹出输入提示，`ssh_askpass_abort.sh`（Windows 上是 `.cmd`）会立刻把 ssh 杀掉（什么都不发，不会累积失败次数），网页上显示"需要 2FA"，并且 10 分钟内不再自动重试。这时在终端里 `ssh <集群>` 登录一次，再点网页上的"立即刷新"就好
- 会用到你 `~/.ssh/config` 里已经配置好的 Host 别名、ProxyJump、跳板机等设置

## 调度系统（Slurm / SGE）

`config.yaml` 里每个集群可以写 `scheduler: slurm`（默认）或 `scheduler: sge`。每种调度系统是 `schedulers/base.py:Scheduler` 的一个子类（`schedulers/slurm.py`、
`schedulers/sge.py`），负责跑什么命令、怎么解析、支持哪些**功能**；页面只显示这个集群支持的：

| 功能 | Slurm | SGE |
|---|---|---|
| 自己的 job | squeue | `qstat -u $USER -r -xml` + `qstat -j`（project、工作目录、`-hold_jid`） |
| 已结束的 job（`history`） | sacct | tail `accounting` 文件（`accounting_file`、`accounting_tail_mb`） |
| 全集群统计（`cluster_load`） | squeue 所有用户 | `qstat -u '*' -ext`，按 project |
| QoS 和限额（`qos_info`） | sacctmgr | 没有（QoS 面板按 project 分组，不显示限额列） |
| 排队积压（`backlog`） | squeue + sinfo | 没有 |
| 调度器预计开始时间（`est_start`） | squeue | 没有 |
| 分区的节点 / CPU、AllowQos（`partition_info`） | sinfo + scontrol | 没有（分区表按你的 job 的 PE 统计） |

单个集群可以用 `disable: [cluster_load, backlog]` 关掉某些功能，比如看不到别人 job 的集群（这个也会自动识别：全集群数字和你自己的一样时显示为"隐藏"）。老版本的 Slurm 会自动识别，没有的功能自动关掉，卡片上写明。SGE 没有 eligible（可以开始排队的）时间，用 `-hold_jid` 依赖里最后一个结束的时间来补。以后要加 PBS，就再写一个子类，登记到 `schedulers/__init__.py`。

## 已知限制

- Dependency 目前只处理同一个集群内部的作业 id（Slurm 本身也不支持跨集群 dependency）。
- Slurm 在依赖满足之后会把它从 squeue 的 `%E` 里去掉，sacct 也不记录 dependency，所以已经跑起来/跑完的 job 看不到它当初依赖谁，这也是为什么按名字分组。
- 分组只看名字：名字不同的两个 job 即使有依赖关系也不会收到一起（依赖列里能看到、能点过去）；反过来，名字相同但没关系的 job 也会被收到一起。
- Array job（`123_4` 这种）依赖解析是按整数 id 匹配的，正常情况没问题，但非常复杂的 array 依赖表达式（比如依赖某个 array 里的部分 index）不会精细区分到具体 index。
- 没做鉴权，默认只监听 127.0.0.1；如果开 0.0.0.0，建议加防火墙规则、走 ssh 隧道，或者加一层带认证的反向代理。
