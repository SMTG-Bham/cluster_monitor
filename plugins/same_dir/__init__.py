"""好几个 job 同时在同一个目录里跑（一般是 dependency 没设对）；同一个 array 的不同 task 共用目录是正常的，不算。"""

from pluginapi import ACTIVE, base_jid

MANIFEST = {
    "name": "same_dir",
    "displayName": "Several jobs in one folder",
    "version": "1.1.0",
    "description": "Warn when jobs that are not tasks of the same array run in the same folder at the same time (usually a missing dependency).",
    "author": "cluster_monitor",
    "category": "general",
    "tags": ["folder", "dependency", "duplicate"],
    "kind": "jobs",
}


def alerts(ctx):
    running = {}
    for j in ctx["jobs"]:
        if j["state"] in ACTIVE and j.get("workdir"):
            running.setdefault((j["cluster"], j["workdir"]), []).append(j)
    return [{"type": "same_dir", "cluster": c, "dir": d, "jobs": sorted(j["id"] for j in js), "stale": any(j.get("stale") for j in js)}
            for (c, d), js in sorted(running.items()) if len({base_jid(j["id"]) for j in js}) > 1]
