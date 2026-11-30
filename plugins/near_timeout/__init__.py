"""在跑的 job 用了 fraction 以上的时限，而且没有排队的 job 依赖它（链会断在这里）。"""

from pluginapi import ACTIVE, PENDING, base_jid, duration_s

MANIFEST = {
    "name": "near_timeout",
    "displayName": "Near the time limit",
    "version": "1.1.0",
    "description": "Warn when a running job has used more than a fraction of its time limit and no queued job depends on it (the chain stops here).",
    "author": "cluster_monitor",
    "category": "slurm",
    "tags": ["walltime", "timeout", "dependency", "chain"],
    "kind": "jobs",
    "settings": {"fraction": {"type": "number", "default": 0.9, "description": "warn above this fraction of the time limit; default from near_timeout_fraction"}},
}


def alerts(ctx):
    cfg = ctx["config"]
    frac = float(cfg.get("plugin_options", {}).get("near_timeout", {}).get("fraction") or cfg.get("near_timeout_fraction") or ctx["options"]["fraction"])
    by_cluster = {}
    for j in ctx["jobs"]:
        by_cluster.setdefault(j["cluster"], []).append(j)
    out = []
    for cluster, js in sorted(by_cluster.items()):
        followed = {d.get("id") for j in js if j["state"] in PENDING for d in j.get("deps") or []}
        near = []
        for j in js:
            if j["state"] not in ACTIVE or not j.get("live", True):
                continue
            used, lim = duration_s(j.get("time_used")), duration_s(j.get("time_limit"))
            if used and lim and used >= frac * lim and j["id"] not in followed and base_jid(j["id"]) not in followed:
                near.append({"id": j["id"], "left_min": round((lim - used) / 60), "dir": j.get("workdir") or ""})
        if near:
            out.append({"type": "near_timeout", "cluster": cluster, "jobs": [x["id"] for x in near], "detail": near,
                        "stale": any(j.get("stale") for j in js)})
    return out
