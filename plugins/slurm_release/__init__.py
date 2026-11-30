"""被挂起、自己能放出来的 job（JobHeldUser、没有预计开始时间的 BadConstraints、SGE hold）：在提醒里给出放出命令
（Slurm 默认 scontrol release，SGE qrls，config.yaml 的 release_command 可以改）。"""

MANIFEST = {
    "name": "slurm_release",
    "displayName": "Release hints for held jobs",
    "version": "1.1.0",
    "description": "For held jobs you can release yourself (JobHeldUser, BadConstraints with no start estimate, SGE hold), show the release command (scontrol release / qrls, or release_command from config.yaml).",
    "author": "cluster_monitor",
    "category": "slurm",
    "tags": ["held", "release", "scontrol", "BadConstraints", "JobHeldUser"],
    "kind": "jobs",
}


def patch_alerts(alerts, ctx):
    for a in alerts:
        if a.get("type") == "never_run" and a.get("held") and not a.get("release"):
            s = ctx["scheduler_for"](a["cluster"])
            a["release"] = s.release_command(a["reason"], a["jobs"]) if s else None
