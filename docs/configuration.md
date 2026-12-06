# Configuration

[← README](../README.md) · [中文](zh/configuration.md)

Settings live in `config.yaml` (yours, not in git); `config.example.yaml` lists every option with comments.
`python3 install.py` again opens configuration mode for clusters ([Install](install.md)). Several things can be
changed on the page itself and are written back to `config.yaml` with only the affected lines touched: hiding a
cluster or QoS (the eye in the top filters), plugin switches and settings (🧩 Plugins), automatic refresh.

## Common tweaks

- **Only some clusters**: set `enabled: false` (or delete) the others in `config.yaml`.
- **Automatic refresh**: the dropdown next to "Refresh" (off / 6 / 12 / 24 h, counted from
  the last refresh, manual ones included; saved in `.dashboard_settings.json`, which wins over
  `auto_refresh_minutes` in config.yaml). Refreshing more often gives the wait model better data.
- **Hide partitions**: partitions with no jobs are folded into "Other partitions"
  automatically; list more per cluster in `hide_partitions` (wildcards ok).
- **"Won't start" alerts**: pending jobs whose reason matches `never_run_reasons`
  (DependencyNeverSatisfied, PartitionTimeLimit, QOSMax*PerJob*, held, SGE Eqw … see
  config.example.yaml) get an alert at the top and no start estimate. For the ones you can
  release yourself (BadConstraints, often left behind when nodes were briefly down; your own
  holds; SGE hqw) the alert includes a click-to-copy command such as
  `scontrol release 1234,1235` (`release_command` in config.yaml to change it).
- **Waiting on dependencies**: in "mine" counts, jobs waiting on dependencies aren't counted
  as pending; they're shown in brackets, split by the head of their dependency chain: after
  running if it is running (they're next), after pending if it is still queued, e.g.
  `4 (+8) / 417 (+384)`.
- **More files**: add patterns to `inspect_files`, e.g. `OSZICAR`, `slurm-{id}.out`.
- **Dependency history incomplete**: increase `history_hours` (sacct range); too large
  makes each refresh slower.
- **Parallel refresh**: clusters are refreshed at the same time, `refresh_parallel` at once (`1` = one after another).
- **View from phone / other machines**: set `host` in `config.yaml` to `0.0.0.0` and use
  your workstation's LAN IP. Anyone on that network can then see your job names, paths
  and output files; restrict who can open it with `allow_from` (IPs / subnets, others get
  403), e.g. `allow_from: [127.0.0.1, "::1", 192.168.192.0/24]`, or with your firewall.
  The page can be installed as an app on the phone (Chrome only allows that over https or on localhost).
- **SGE output files**: SGE writes `jobname.o12345`; give that cluster its own
  `inspect_files` with `"*.o{id}"`.
- **Turn off scheduler features** per cluster: `disable: [cluster_load, backlog]`
  (see [How it works](how-it-works.md#schedulers-slurm--sge)).
