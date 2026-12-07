# Using the page

[← README](../README.md) · [中文](zh/page.md)

## Charts first, numbers on demand

The QoS cards, Wait prediction, Jobs and Wait history sections show charts by default; the **Details** button next
to each heading switches that section to the tables (remembered per browser). Hover any mark for its numbers.
- QoS cards: node usage per partition with your counts and the expected wait, grouped by QoS (each partition under
  the QoS you use there); the group header carries the QoS's per-user quota. Hover or tap a ring for the details.
  Each ring, clockwise from 12 o'clock:
  - green = your running jobs: one segment per job, thinner = less of its time limit left (on a log scale, so a job
    about to end is still visible); each segment keeps shrinking in width to that and back;
  - gold = idle and within your limits: it keeps filling clockwise, and the slower it fills, the more jobs would be
    ahead of a job you submit now;
  - grey = idle but beyond your limits; blue = other users;
  - red = unusable: down, drained, in maintenance or a reservation, or idle that Slurm has set aside for
    higher-priority queued jobs.

  The percentage in the middle is "in use" out of what can be used (red left out), and stays at 99% or below while
  anything is idle. On clusters that hide node usage (no `sinfo`) the ring uses the partition's total from
  `scontrol` (cores, or cards for GPU partitions): green = yours, gold = how much more your QoS quota lets you ask
  for on this node type (limit − running − queued; whether nodes are idle isn't visible, so it doesn't animate),
  red = the part of the QoS's shared per-user quota that your jobs in other partitions already hold, dark blue = unknown (used by others or idle), and the centre is
  your share. Without even a total, it shows your per-user quota in that QoS: green = running, yellow =
  queued (faint = the same QoS in other partitions), grey = quota still free.

  For Slurm clusters that show other users' jobs, a **position** strip per partition (where your queued jobs stand)
  over a histogram of other users' priorities.
- Wait prediction: what the page predicted for each job vs how long it actually waited.
- Jobs: a timeline, one row per name group: running time (faded = left until the time
  limit) and the predicted start window; click a row to jump to it in the table.
- Wait history: one time axis for your jobs (running / queued), your decayed usage (what
  fairshare looks at), your jobs' priority when queued, and the actual waits
  (`/api/trends`).

## Top bar

- **Filters**: the cluster and QoS lists are multi-select (All / Invert / Clear; click a name to show only that)
  and filter the whole page (alerts, suggestion, overview, jobs); the QoS list shows only the ticked clusters. The
  eye on a row hides that cluster / QoS for good (saved to `config.yaml`, also hidden from agents and `hpcjobs`).
  The state list filters the job table.
- **Search**: the magnifier opens the search box (or press `/`; Esc clears it). Expanded rows and filters are
  remembered in the browser.
- **Refresh** queues a refresh in the background and returns immediately; the data updates when the progress bar
  finishes. The dropdown next to it sets automatic refresh.
- Switch between English / 中文 at the top right (remembered in the browser).

## QoS / partitions / backlog

One card per cluster, a tree: QoS → the partitions it can use.
- In Slurm a **partition** is a set of nodes (where a job runs) and a **QoS** is a set of
  rules (per-user caps, max wall time, priority). A job picks one QoS and one or more
  partitions, so they are many-to-many, not nested. Each QoS row lists the partitions it
  can use: from the partition's `AllowQos` / `DenyQos` (`scontrol show partition`); with
  `AllowQos=ALL`, from combinations actually seen (all users' jobs + your own, including
  finished ones), or every partition if you only have one QoS. Partitions under no QoS go
  to "Other partitions" (collapsed). Override per cluster with
  `qos_partitions: {gpu: [gpu-a100]}`
- QoS row: Mine / Cluster = running / pending in this QoS (Cluster says "hidden" on
  clusters that only show your own jobs), MaxWall, and the sacctmgr limits (MaxJobs /
  MaxSubmit / MaxTRES per user); reaching the running / submit cap is flagged
- Partition row (click ▶ on the QoS): Mine / Cluster for this QoS in this partition, nodes
  and CPUs allocated / idle / total (`sinfo`; only totals from `scontrol` where sinfo is
  forbidden), expected wait, time limit, and the partition's own QoS with its limits
  (a partition QoS such as `part_compute`), which apply to every job in it
- Expected wait: bold = the model's median for a typical job of yours submitted now, small
  text = q20–q80, "≤ X" = the backlog estimate as an upper bound (hover for CPU / GPU
  Local – Global)
- Backlog = sum of (remaining time × cores/GPUs) over all jobs ÷ total cores/GPUs, i.e.
  "how long to clear the current work if it packed perfectly"; range Local – Global (this
  partition only – including partitions sharing the same nodes). In practice it is an upper
  bound: on the two clusters we checked, no batch out of 50 waited more than 36% of it. Under the table: GPU pools
  and "line cutters" (other users' jobs submitted after your earliest pending job in the
  same partition but already running, usually via backfill). Clusters that hide other
  users' jobs can't be estimated; the footer says so
- Click a QoS row to filter the job table to that QoS, a partition row to filter by
  partition (click the chip next to "Jobs" to clear). A pending job listing several
  partitions is counted in each. The QoS list is discovered automatically (sacctmgr assoc);
  you can also list them under each cluster in config.yaml (`qos:`), with optional notes

## Finished since last refresh

Above the job table: every job that ended between a cluster's previous successful refresh and this one, whether it
completed, failed, was cancelled or timed out, with its exit code (`sacct` ExitCode / SGE exit_status). Problems are
listed first; click a row to jump to it in the job table. The state filter has a matching "Finished since last
refresh" option. A job that was running last time but is now in neither the queue nor the history is listed as
"vanished".

## Job table

- Jobs with the **same name** on a cluster (usually one dependency chain, or repeated
  submissions) share one row; `×N` is the count, click ▶ to see each one. The collapsed
  row shows the "current" job: running > next pending > last one; the small tags count
  the states in the group (R running, PD pending, CD completed, F failed, CA cancelled,
  TO timeout…)
- Order: groups with running jobs first, then pending, then finished
- The "Dependencies" column shows e.g. `afterok #12345`; the dot is the state colour of
  the job depended on, click it to jump there
- For pending jobs the "Time" column shows Slurm's estimated start (`est.`) and a wait
  range from the backlog (`backlog`, bottleneck resource; hover for CPU/GPU details). Jobs
  stuck on limits like `AssocGrpJobsLimit` / `QOSMaxGRESPerUser` show "limit-blocked":
  your own (or your group's) quota is full, regardless of how busy the cluster is
- If a cluster is unreachable the last data stays visible (greyed out) and the card says
  how old it is
- Click a Job ID to copy it (handy for `scancel` or `--dependency=afterok:ID`)
- Hover a name for full details (raw dependency string, submit/start/end times etc.)

## Expanding a job: its folder

Expanding a group (or a single job) makes the backend read each job's working folder
(squeue `%Z` / sacct `WorkDir`): `ls -lt`, then for each pattern in `inspect_files`
(default `vasp.out`, `Slab*.log`, slurm output `*{id}*.out*`) the newest matching file is
tailed + grepped. Each job gets an extra line: path (click to copy), number of files,
progress from the output (for VASP: ionic step / F / dE / electronic step), and what the
[plugins](plugins.md) found (converged or not, last error); "Details"
shows the full `ls -lt` and tail. Results are cached; "Re-read" reads again. A folder
shared by several jobs is read once (each job only adds its own slurm output) and the
other jobs in that folder are listed.

## Alerts

At the top of the page:
- same folder: several jobs (different job ids; tasks of one array don't count) RUNNING
  in the same folder at once, usually a wrong dependency. Based on squeue only, no need
  to expand
- won't start: pending jobs whose reason means they never will (see
  [Configuration](configuration.md)); the ones you can release yourself come with a click-to-copy command
- folder too large: `du -sk` of a read folder exceeds `dir_size_warn_gb` (default 30G)
- too many files: a read folder has more than `dir_files_warn` entries (default 50)
- slow LOOP: the folder has an `OUTCAR` (only its last 5 MB is grepped for `LOOP`); the
  latest electronic step's cpu / real time is shown next to the ionic step, and a still
  running job is flagged when real > 1.1 × cpu **and** real > cpu + 5 s (waiting on
  communication / IO), or real > 1000 s. Thresholds: `loop_warn_ratio`,
  `loop_warn_extra_seconds`, `loop_warn_real_seconds`
- click a job id to jump to it, click a path to copy it
