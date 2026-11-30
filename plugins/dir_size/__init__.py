"""目录太大 / 文件太多（只对读过的目录有数）。原来是 dashboard 自带的检查，搬成插件后可以开关、改阈值。"""

MANIFEST = {
    "name": "dir_size",
    "displayName": "Big folders / too many files",
    "version": "1.1.0",
    "description": "Warn when a job's work folder is bigger than warn_gb or has more than max_files entries (only for folders that have been read).",
    "author": "cluster_monitor",
    "category": "general",
    "tags": ["folder", "size", "files", "quota", "du"],
    "kind": "jobs",
    "settings": {
        "warn_gb": {"type": "number", "default": 30, "description": "folder size alert (GB); default from dir_size_warn_gb"},
        "max_files": {"type": "number", "default": 50, "description": "entry count alert; default from dir_files_warn"},
    },
}


def alerts(ctx):
    cfg, opt = ctx["config"], ctx["options"]
    limit_kb = float(cfg.get("plugin_options", {}).get("dir_size", {}).get("warn_gb") or cfg.get("dir_size_warn_gb") or opt["warn_gb"]) * 1024 * 1024
    limit_files = int(cfg.get("plugin_options", {}).get("dir_size", {}).get("max_files") or cfg.get("dir_files_warn") or opt["max_files"])
    by_dir = {}
    for j in ctx["jobs"]:
        if j.get("workdir"):
            by_dir.setdefault(ctx["dir_key"](j["cluster"], j["workdir"]), []).append(j["id"])
    out = []
    for dk, ins in sorted(ctx["inspect"].items()):
        if dk not in by_dir:
            continue
        cluster, d = ctx["split_key"](dk)
        size, count = ins.get("size_kb"), ins.get("count")
        if size and size > limit_kb:
            out.append({"type": "big_dir", "cluster": cluster, "dir": d, "size_kb": size, "jobs": sorted(by_dir[dk])})
        if limit_files and count and count > limit_files:
            out.append({"type": "many_files", "cluster": cluster, "dir": d, "count": count, "jobs": sorted(by_dir[dk])})
    return out
