# How it works

[← README](../README.md) · [中文](zh/how-it-works.md)

How it is built and the rules it keeps (read-only, no secrets, ssh only when you ask, plugins ...) are in
[DESIGN.md](DESIGN.md).

## The page and ssh are decoupled

Every remote operation goes into one background task queue; a progress bar at the top shows what the backend is
doing. Opening the page shows the last data immediately (kept across restarts), without waiting for ssh. **No
automatic refresh by default**: data is fetched when you click "Refresh"; set it on the page or with
`auto_refresh_minutes` in config.yaml if you want it automatic.

Each refresh runs **one ssh session per cluster**, all clusters at the same time (`refresh_parallel`, `1` = one after
another), with:
- `squeue --me -o ...`: your current pending/running jobs (QoS, dependencies, estimated start)
- `sacct -X --starttime=now-Nhours ...`: jobs that finished in the last N hours
- `squeue -t RUNNING,PENDING -o '%q|%T'` (all users): cluster-wide running/pending per QoS
- `sacctmgr show assoc / show qos`: which QoS you can use and their limits
  (rarely changes; queried every 30 minutes by default)
- `squeue --all` + `sinfo`: the queue backlog estimate (logic from godot.py, see `backlog.py`);
  heavier, fetched at most every 5 minutes by default

## ssh and 2FA

**This is plain `ssh <host> <command>`, not an API/REST connection**, so:
- your machine must be able to log in to each login node with an ssh key (key + agent,
  or a key without passphrase)
- clusters with 2FA work while the 2FA is still valid. The program **never** types
  a code for you: as soon as the server actually prompts for input, `ssh_askpass_abort.sh` (Windows: `.cmd`)
  kills ssh (nothing is sent, so no failed attempts pile up), the page shows "2FA needed"
  and automatic retries pause for 10 minutes. Log in once with `ssh <cluster>` in a terminal,
  then click "Refresh"
- Host aliases, ProxyJump, jump hosts etc. from your `~/.ssh/config` are used

## Schedulers (Slurm / SGE)

Each cluster in `config.yaml` can set `scheduler: slurm` (default) or `scheduler: sge`.
Every scheduler is a subclass of `schedulers/base.py:Scheduler` (`schedulers/slurm.py`,
`schedulers/sge.py`) that says which commands to run, how to parse them, and which
**features** it supports; the page only shows what a cluster supports:

| feature | Slurm | SGE |
|---|---|---|
| your jobs | squeue | `qstat -u $USER -r -xml` + `qstat -j` (project, folder, `-hold_jid`) |
| finished jobs (`history`) | sacct | tail of the `accounting` file (`accounting_file`, `accounting_tail_mb`) |
| cluster-wide counts (`cluster_load`) | squeue all users | `qstat -u '*' -ext`, per project |
| QoS list & limits (`qos_info`) | sacctmgr | — (QoS panel groups by project, no limit columns) |
| backlog estimate (`backlog`) | squeue + sinfo | — |
| scheduler's estimated start (`est_start`) | squeue | — |
| partition nodes / CPUs, AllowQos (`partition_info`) | sinfo + scontrol | — (partition table groups your jobs by PE) |

Turn features off per cluster with `disable: [cluster_load, backlog]`, e.g. for a cluster
that hides other users' jobs (this is also auto-detected: if the cluster-wide counts equal
your own, they are shown as hidden). Older Slurm versions are detected and features they lack are switched off,
with a note on the card. SGE has no "eligible" time; it is taken as the end of
the last `-hold_jid` predecessor. Adding PBS means writing one more subclass and
registering it in `schedulers/__init__.py`.

## Known limitations

- Dependencies are only resolved within one cluster (Slurm has no cross-cluster dependencies).
- Slurm drops satisfied dependencies from squeue's `%E` and sacct doesn't record them, so a
  started/finished job no longer shows what it depended on; this is why jobs are grouped by name.
- Grouping is by name only: two jobs with different names aren't grouped even if one depends
  on the other (the dependency column still shows and links it); conversely, unrelated jobs
  with the same name are grouped.
- Array job (`123_4`) dependencies are matched by the integer id; complex array dependency
  expressions (on some indices only) aren't resolved per index.
- No authentication. It listens on 127.0.0.1 by default; if you open it to 0.0.0.0, put it
  behind a firewall rule, an ssh tunnel or a reverse proxy with authentication.
