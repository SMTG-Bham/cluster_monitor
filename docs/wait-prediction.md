# Wait-time data and prediction

[← README](../README.md) · [中文](zh/wait-prediction.md)

All predicted times are rough. Treat them as a hint for where to submit, not as a schedule.

## What is recorded (waitlog/)

Every refresh writes each job's requested resources, the cluster state when it was first
seen pending (QoS queue counts, backlog estimate, Slurm's own estimated start, reason,
priority) and how long it finally waited, and appends QoS / partition state snapshots. The
columns are described in [waitlog/README.md](../waitlog/README.md). Turn it off with `waitlog: false`.

**Storage**: by default this lives in `waitlog/waitlog.sqlite` and the page cache in `.dashboard_cache.sqlite`
(SQLite, built into Python, nothing to install). A refresh writes only the rows that changed, writes are transactional,
and the page can read while the background writes. On the first start with SQLite the existing CSV / JSON files are
imported (and left untouched). The CSV files are exports: written before each backup (so backups contain CSV)
or on demand with `python waitlog.py export [dir]`. `storage: files` in `config.yaml` (or a Python without `sqlite3`)
keeps plain CSV / JSON files.

- **Size limit**: when the `waitlog/` folder grows past `waitlog_max_mb` (default 500 MB)
  nothing more is written to it and the page shows an alert.
- **Backups**: when you click "Refresh" and the newest backup is older than
  `waitlog_backup_days` (default 7) days, `waitlog/` is packed into
  `waitlog_backups/waitlog-YYYYmmdd-HHMMSS.tar.gz`; only the newest `waitlog_backup_keep`
  (default 10) are kept. Automatic refreshes never make a backup, and no new backup is made
  if nothing changed since the last one.

## Queue history

The "Queue history" section at the bottom of the page (collapsed by default) reads this
data: per cluster × QoS, how many jobs started and their median / P25–P75 / P90 / max wait
(start − eligible), plus a searchable list of past jobs with submit / start / end times. It has its own cluster
selector and does not follow the filters at the top. **Export CSV** downloads the queue records with the current filter (period, cluster, QoS, search): one row
per job, every waitlog column.

## Wait prediction (predictor.py)

The "Wait prediction" section (collapsed by default, under the QoS tree) trains a small
model on the waitlog data when you click **Train / update model** (a few seconds; needs
scikit-learn, saved to `models/wait_model.pkl` and loaded on start). After that:

- every pending job gets a purple **model** start estimate in the Jobs time column (hover
  for the q20–q80 range). Jobs still waiting on dependencies: start = predecessors' end
  (start + time limit, so conservative) + the predicted queue wait;
- "Where to submit": enter cores / GPUs / nodes / hours, and every QoS + partition that
  fits is ranked by predicted wait, using the latest refresh's queue state. The best one is
  also shown in a banner near the top of the page.

Model: scikit-learn HistGradientBoosting with quantile loss (q20 / q50 / q80), one per
cluster (global fallback for clusters with little data); QoS / partition are features.
Inputs: requested resources and the queue state when the job became eligible (QoS and
partition running / pending, backlog estimate, Slurm's estimate and reason, time already
waited, whether / how long it waited on dependencies), your recent usage (CPU-hours with a
7-day half-life, rebuilt from your own jobs in waitlog: what fairshare reacts to), cores you
have running, and the hour / weekday. Waits are always counted from eligible. Jobs submitted together count as one
sample; older data is down-weighted (`wait_model_half_life_days`). Each training run backtests day by day over the
last 21 days (retrain on everything before each day, predict that day's jobs; ~35 s on 4 cores) against
"historical quantiles" and uses those instead on clusters where they did better; the backtest table is
shown in the page. Predictions with under 3 batches of history are greyed out ("little
data"). Refreshing more often (`auto_refresh_minutes: 15`) gives the model much better data.
`python predictor.py` trains and prints the backtest without saving.

## Rank and worst case

For Slurm clusters that show other users' jobs, each partition on a QoS card has a position strip: where your queued
jobs stand in priority order. Its time axis is a worst case: every job ahead of you runs to its full time limit and
nothing is backfilled, on a log scale (1 h, 6 h, 1 d, 1 w …).

## Past waits by time limit

Under a partition's numbers on a QoS card you may see a line like `Past waits by time limit: 12h median 0.5h
(81 batches) · 24h median 45.4h (54 batches)`. It groups your own jobs that started in that partition over the last
60 days by the time limit they asked for. A batch submitted together (eligible in the same half hour) counts once.
The line only appears when there are at least two limits with 10 jobs and 5 batches each, and the slowest median is
at least 3× (and 1 h) longer than the fastest. A shorter limit waiting much less usually means backfill can fit it into
gaps before the nodes are needed by higher-priority jobs. It is not a controlled experiment (jobs with different
limits were often submitted at different times), so treat it as a hint.

The gold part of each ring fills clockwise; one cycle takes longer the more jobs would be ahead of a job submitted
now (from `sprio`). The card's last line gives your fairshare rank among users with queued jobs (e.g. `fairshare rank 40 / 45`); its `?`
opens the raw values per account (FairShare, LevelFS, share, usage) and what decides the queue order, e.g.
`queue order: fairshare only` or
`queue order: fairshare 77% · time queued 15%`: how much each part of the priority actually differs between the jobs
queued now (from `sprio`), or the configured weights when other users' jobs aren't visible. When it is fairshare only,
waiting doesn't move you up; only your recent usage decaying does.

`sbatch --test-only` is not used to suggest a time limit: on the clusters we checked it gave the same start for 30 min
and 47 h, so it doesn't seem to model backfill.
