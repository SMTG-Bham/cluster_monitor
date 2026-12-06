# 等待时间数据和预测

[← 返回 README](../../README.zh-CN.md) · [English](../wait-prediction.md)

所有预测的时间都只是粗估，用来参考往哪交，不能当时间表。

## 记录了什么（waitlog/）

每次刷新会把每个 job 的请求资源、第一次看到它排队时的集群状态（QoS 排队数、积压估计、
Slurm 自己的预计开始时间、原因、优先级）和最终等了多久记下来，另外追加 QoS / 分区的状态快照。列的含义见 [waitlog/README.md](../../waitlog/README.md)。不想记就写 `waitlog: false`。

**存储**：默认存在 `waitlog/waitlog.sqlite`，页面缓存在 `.dashboard_cache.sqlite`（SQLite，Python 自带，不用装）。刷新时只写变了的行，有事务，后台写的时候网页照样能读。第一次用 SQLite 时会自动导入已有的 CSV / JSON（原文件不动）。CSV 是导出的副本：每次备份前导出一次（所以备份里是 CSV），或者 `python waitlog.py export [目录]`。`config.yaml` 里写 `storage: files`
（或者 Python 没有 `sqlite3`）就用普通的 CSV / JSON 文件。

- **大小上限**：`waitlog/` 文件夹超过 `waitlog_max_mb`（默认 500 MB）就不再写入，页面上会提醒。
- **备份**：点"立即刷新"时，如果最新的备份已经超过 `waitlog_backup_days`（默认 7）天，就把 `waitlog/` 打包成 `waitlog_backups/waitlog-YYYYmmdd-HHMMSS.tar.gz`，只保留最新的
  `waitlog_backup_keep`（默认 10）份。自动刷新不会备份；上次备份之后没有变化也不会再备份。

## 排队历史

页面最下面的"排队历史"（默认收起）读的就是这些数据：按 集群 × QoS 统计已经开始的 job
数和等待时间（开始 − 可以排队的时间）的中位数 / P25–P75 / P90 / 最长，下面列出以前的 job
（提交 / 开始 / 结束时间），可以搜索。它有自己的集群选择，不跟顶上的筛选。

## 排队预测（predictor.py）

"排队预测"（在 QoS 树下面，默认收起）里点**训练 / 更新模型**，就用 waitlog 的数据训练一个小模型（几秒；需要 scikit-learn，存到 `models/wait_model.pkl`，启动时自动加载）。之后：

- Jobs 表"时间"列里每个排队的 job 多一个紫色的**模型**预计开始时间（鼠标悬停看 q20–q80
  范围）。还在等依赖的 job：开始时间 = 前置 job 结束（开始 + 时限，偏保守）+ 预测的排队时间；
- "预测交到哪里"：填核数 / GPU / 节点 / 时长，按最近一次刷新的排队状态，把所有放得下的
  QoS + 分区按预计排队时间排好。最快的那个也会显示在页面上方的横幅里。

模型：scikit-learn HistGradientBoosting，分位数损失（q20 / q50 / q80），每个集群一组（数据太少的集群用全局模型），QoS / 分区是特征。输入：申请的资源，以及 job **可以排队那一刻**的状态（QoS 和分区的运行 / 排队数、积压估计、Slurm 的估计和原因、已经排了多久、有没有 / 等了多久依赖），你最近的用量（按 7 天半衰期衰减的核时，从 waitlog 里你自己的 job 算出来：fairshare 就是看它）、正在跑的核数、几点 / 星期几。等待一律从 eligible 算起。一起交的一批 job 只算一份，越旧的数据权重越小（`wait_model_half_life_days`）。每次训练都会按天滚动回测（最近 21 天，每天用之前的数据重训、预测当天的 job；4 核约 35 秒），和"历史分位数"比，哪个集群历史分位数更准就用它；回测表在页面上能看到。历史数据不到 3 批的预测显示成灰色（"数据少"）。刷新越频繁（`auto_refresh_minutes: 15`），数据越好。
`python predictor.py` 训练并打印回测（不保存）。

## 排位和最坏估计

能看到别人 job 的 Slurm 集群，QoS 卡片上每个分区有一条排位条：你排队的 job 按优先级排在第几。它的时间刻度是最坏估计：前面所有 job 都跑满时限、没有 backfill，按 log 刻度（1 小时、6 小时、1 天、1 周……）。
