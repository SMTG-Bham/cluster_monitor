"""
LAMMPS 状态（不需要依赖，直接读 log 和输入）
============================================
- 找 log：第一行是 'LAMMPS (' 的那个（log.lammps 或 *.log / log.*）；输入：小于 100 KB、有 run / minimize 的 in.* / *.in / *.lmp
- 进度：thermo 输出最后一行的 Step ÷ 输入里所有 run 的步数之和（多段 run、reset_timestep 时只是粗略）
- 最近几行 thermo：温度、势能 / 总能（网页上画成小折线）
- 报错：ERROR 行按下面的表给处理建议（Lost atoms、Out of range atoms、Bond atoms missing、Non-numeric coords……）；
  Dangerous builds > 0 给警告；在跑但 log 很久没写也警告
- 结束：'Total wall time' 出现 = 正常跑完
"""

import re

from pluginapi import finding, grep_catalog

MANIFEST = {
    "name": "lammps_status",
    "displayName": "LAMMPS status",
    "version": "1.0.0",
    "description": "LAMMPS without dependencies: progress (thermo step vs the run lengths in the input), last temperature / energies, "
                   "ERROR catalogue with hints (lost atoms, out of range atoms, bond atoms missing, non-numeric coords, "
                   "neighbor list overflow), dangerous builds, stale log, finished.",
    "author": "cluster_monitor",
    "category": "lammps",
    "tags": ["lammps", "md", "thermo", "log.lammps"],
    "kind": "folder",
    "depends": ["job_type"],
    "appliesTo": ["lammps"],
    "auto": True,
    "requires": {"remote": {"commands": ["grep", "tail", "stat", "find"]}},
    "settings": {
        "last_rows": {"type": "number", "default": 10, "description": "how many thermo rows to show"},
        "stale_minutes": {"type": "number", "default": 60, "description": "warn when a running job's log hasn't changed for this many minutes"},
    },
}

CATALOG = [
    (r"ERROR.*Lost atoms", "error", "lost atoms", "timestep too large, bad starting geometry or overlapping atoms; look at thermo just before it"),
    (r"ERROR.*Out of range atoms", "error", "out of range atoms (PPPM)", "atoms moved too far: smaller timestep, check pair coefficients / charges"),
    (r"ERROR.*Bond atoms? .*missing", "error", "bond atoms missing", "larger comm_modify cutoff / neighbor skin, or the molecule is blowing up"),
    (r"ERROR.*Non-numeric atom coords", "error", "non-numeric atom coordinates (simulation blew up)", "smaller timestep, minimise first, check the force field"),
    (r"ERROR.*Neighbor list overflow", "error", "neighbor list overflow", "neigh_modify one / page larger"),
    (r"ERROR.*(Unknown|Unrecognized|Illegal)", "error", "input syntax error", "check the command named in the ERROR line"),
    (r"ERROR.*(Cannot open|Could not open)", "error", "cannot open a file", "check file names / paths in the input"),
    (r"ERROR", "error", "LAMMPS error", "see the ERROR line in the log"),
]


def remote(options):
    n = int(options.get("last_rows") or 10)
    return rf"""
log=""
for f in $(ls -t log.lammps *.log log.* 2>/dev/null | head -n 20); do
  if head -n 1 "$f" 2>/dev/null | grep -q '^LAMMPS ('; then log="$f"; break; fi
done
[ -z "$log" ] && [ -f log.lammps ] && log=log.lammps
inp=$(find . -maxdepth 1 -type f -size -100k \( -name 'in.*' -o -name '*.in' -o -name '*.lmp' -o -name '*.lammps' \) -print0 2>/dev/null \
      | xargs -0 -r grep -lE '^[[:space:]]*(run|minimize)[[:space:]]' 2>/dev/null | head -n 1)
echo "log $log"
echo "input $inp"
[ -n "$inp" ] && grep -E '^[[:space:]]*(run|minimize|timestep)[[:space:]]' "$inp" | sed 's/^/inp /'
if [ -n "$log" ]; then
  echo "log_age_s $(( $(date +%s) - $(stat -c %Y "$log") ))"
  grep -E '^[[:space:]]*Step[[:space:]]' "$log" | tail -n 1 | sed 's/^/header /'
  tail -n 600 "$log" | grep -E '^[[:space:]]*[0-9]+([[:space:]]+[-+0-9.eE]+)+[[:space:]]*$' | tail -n {n} | sed 's/^/row /'
  grep -E 'ERROR|Dangerous builds|Total wall time|Loop time of' "$log" | tail -n 12 | sed 's/^/msg /'
fi
"""


def analyze(ctx):
    header, rows, msgs, runs, summary = [], [], [], 0, {}
    for line in ctx["output"].splitlines():
        key, _, val = line.partition(" ")
        if key == "log":
            summary["log"] = val or None
        elif key == "inp":
            m = re.match(r"\s*run\s+(\d+)", val)
            if m:
                runs += int(m.group(1))
        elif key == "log_age_s" and val.strip().lstrip("-").isdigit():
            summary["log_age_min"] = round(int(val) / 60)
        elif key == "header":
            header = val.split()
        elif key == "row":
            rows.append(val.split())
        elif key == "msg":
            msgs.append(val)
    findings = grep_catalog(msgs, CATALOG)
    if len(findings) > 1:  # 有更具体的就不要那条笼统的 "LAMMPS error"
        findings = [f for f in findings if f["message"] != "LAMMPS error"]
    finished = any("Total wall time" in m for m in msgs)
    if header and rows:
        col = {h: i for i, h in enumerate(header)}
        num = lambda r, k: float(r[col[k]]) if k in col and col[k] < len(r) else None
        step = num(rows[-1], "Step")
        if step is not None:
            summary["step"] = int(step)
            if runs:
                summary["total_steps"] = runs
                summary["progress_pct"] = round(100 * min(step / runs, 1), 1)
        for k, label in (("Temp", "temp_last_rows"), ("PotEng", "poteng_last_rows"), ("E_pair", "epair_last_rows"), ("TotEng", "toteng_last_rows")):
            vals = [num(r, k) for r in rows if num(r, k) is not None]
            if vals:
                summary[label] = vals
    dangerous = [int(m.group(1)) for x in msgs for m in [re.search(r"Dangerous builds\s*=\s*(\d+)", x)] if m]
    if dangerous and dangerous[-1] > 0:
        findings.append(finding("warn", f"dangerous builds = {dangerous[-1]} (neighbor lists rebuilt too late)",
                                "neigh_modify every 1 delay 0 check yes, or a larger skin"))
    age, stale = summary.get("log_age_min"), ctx["options"].get("stale_minutes", 60)
    if ctx["running"] and age is not None and age > stale:
        findings.append(finding("warn", f"running but the log has not changed for {age} min (> {stale})",
                                "check the node; output may be buffered (thermo_modify flush yes) or the job hung"))
    summary["finished"] = finished
    levels = {f["level"] for f in findings}
    status = "error" if "error" in levels else "warn" if "warn" in levels else "done" if finished and not ctx["running"] else \
        "ok" if ctx["running"] else None
    return {"summary": {k: v for k, v in summary.items() if v not in (None, "", [])}, "findings": findings, "status": status}
