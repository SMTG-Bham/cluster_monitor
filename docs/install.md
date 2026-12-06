# Install and run

[← README](../README.md) · [中文](zh/install.md)

## Before you start

- Python 3.8 or newer on the computer that runs the dashboard. The server needs Flask and PyYAML (`install.py`
  installs them); scikit-learn is optional, for the wait model.
- `ssh <cluster>` logs in without typing a password: an ssh key with an agent, or a key without a passphrase. Host
  aliases, ProxyJump and jump hosts in `~/.ssh/config` are used as they are.
- Clusters with 2FA work while your 2FA login is still valid; the dashboard never types a code for you (see
  [How it works](how-it-works.md#ssh-and-2fa)).

## install.py

```bash
cd cluster_monitor
python3 install.py
```

`install.py` is interactive (standard library only, any python3 works):
1. picks the Python that will run the dashboard and checks / installs flask + pyyaml
2. optionally reads `~/.ssh/config`, optionally SSHes to each Host to test which have Slurm
   (only `command -v sbatch`; hosts asking for 2FA/password are skipped, nothing is typed),
   and lets you pick the clusters
3. asks for the listen address, port, auto refresh, history hours, folder size alert and
   whether to collect wait-time data, then writes `config.yaml` from `config.example.yaml`
   (comments kept; an existing config.yaml is backed up first)
4. optionally installs a service that starts it automatically (see below)
5. optionally installs the `hpcjobs` command (see [Command line](cli.md))

Running `install.py` again when `config.yaml` already exists opens **configuration mode**: it lists
the clusters and lets you add more from `~/.ssh/config` (optionally testing each for Slurm / SGE),
add an ssh alias by hand, enable / disable or delete a cluster, or regenerate everything. Only the
affected lines of `config.yaml` change (comments are kept, a backup is made first); if the service
is installed it offers to restart it. `hpcjobs configure` does the same.

`config.yaml` is your own file and not tracked by git (the repo ships `config.example.yaml`),
so pulling updates never conflicts with your settings. You can also copy
`config.example.yaml` to `config.yaml` and edit it by hand. Run manually with
`python app.py`, then open `http://127.0.0.1:8787` (port set in config.yaml).

## Run as a service (start automatically)

`python3 install.py` offers this as its last step; `python3 install.py --restart` restarts it
after you change code or config.yaml, and `python3 install.py --uninstall` removes it. Stop any
manually started `python app.py` first, or the port will clash. What it sets up depends on the OS:

| | What | Starts | Restart on crash | Logs |
|---|---|---|---|---|
| Linux | systemd service `hpc-dashboard` (needs `sudo`) | at boot | yes | `journalctl -u hpc-dashboard -f` |
| macOS | launchd agent `~/Library/LaunchAgents/local.hpc-dashboard.plist` (no sudo) | at login | yes | `dashboard.log` |
| Windows | `hpc-dashboard.cmd` in your Startup folder, runs `pythonw` (no admin) | at login | no | `dashboard.log` |

All three run as your own user with your `~/.ssh/config` and keys. On Linux a system service
can't reach your desktop ssh-agent, so the keys must not have a passphrase; on macOS the agent
runs in your login session and can use the agent / keychain. On Linux you can also restart with
`sudo systemctl restart hpc-dashboard`.

## Windows and 2FA

With Windows' built-in OpenSSH (`OpenSSH_for_Windows`) the helper is
`ssh_askpass_abort.cmd` + `ssh_askpass_abort.py`, which find the `ssh.exe` that asked and kill it
before it can send anything, so 2FA clusters work the same as on Linux while the 2FA is still
valid. Windows' OpenSSH sends an *empty* answer whenever the askpass helper fails, so the dashboard
first self-tests the helper and falls back to key / ssh-agent logins only (`BatchMode=yes`; 2FA
clusters then show "2FA needed") if the ssh on PATH isn't Win32-OpenSSH (e.g. Git for Windows'),
or the helper can't run; set `CM_SSH_BATCHMODE=1` to force that. If the helper starts but its
python doesn't, it never answers and just waits for the ssh timeout. Also, Windows' OpenSSH
has no `ControlMaster`, so connection sharing in `~/.ssh/config` doesn't apply there.
