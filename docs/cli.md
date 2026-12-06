# Command line (`hpcjobs`)

[← README](../README.md) · [中文](zh/cli.md)

A terminal view of the running dashboard (standard library only, Python ≥ 3.8). Install it with
`install.py` (puts a small launcher in `~/.local/bin`, or `hpcjobs.cmd` in WindowsApps on Windows) or
with `pip install .` in this folder (installs just `hpcjobs.py`; the dashboard itself still runs from
this folder, and `install.py` records where that is in `~/.config/hpcjobs/home`).

```bash
hpcjobs                         # = hpcjobs show: compact overview that fits the terminal
hpcjobs show -F                 # everything: folded partitions, all job groups, just finished
hpcjobs show mycluster gpu      # one cluster, optionally one QoS or partition
hpcjobs status                  # is the service running, which clusters connect, last refresh
hpcjobs recommend               # where idle resources are within your limits, held jobs + release commands,
                                # model's fastest places (--cpus 128 --time 48 --gpus 1 -c mycluster)
hpcjobs refresh [cluster]       # refresh all or one cluster, then show
hpcjobs configure | restart | uninstall | web
```

It reads `/api/jobs` from the dashboard (address from `config.yaml`; override with `--url` or
`HPCJOBS_URL`). Colours are off when piped or with `NO_COLOR`; `HPCJOBS_LANG=en|zh` picks the language.
