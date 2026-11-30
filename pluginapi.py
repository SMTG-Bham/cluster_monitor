"""
给插件用的小工具（插件里 `from pluginapi import ...`）
=====================================================
插件是 plugins/ 下的一个 Python 子包（plugins/<名字>/__init__.py），模块里写 MANIFEST 字典和几个函数，
详见 plugins/README.md。这里放几个常用的东西，免得每个插件自己再写一遍。
"""

import re

ACTIVE = {"RUNNING", "COMPLETING", "CONFIGURING"}
PENDING = {"PENDING", "SUSPENDED", "REQUEUED", "REQUEUE_HOLD", "RESV_DEL_HOLD"}
LEVELS = ("error", "warn", "info")


def duration_s(s):
    """Slurm 时长 '1-02:03:04' / '02:03:04' / '03:04' -> 秒；UNLIMITED / 看不懂 -> None"""
    m = re.fullmatch(r"(?:(\d+)-)?(?:(\d+):)?(\d+):(\d+)", (s or "").strip())
    if not m:
        return None
    d, h, mi, se = (int(x) if x else 0 for x in m.groups())
    return ((d * 24 + h) * 60 + mi) * 60 + se


def base_jid(jid):
    """'123_4' / '123_[5-9]' -> '123'"""
    return str(jid).split("_")[0]


def L(zh, en):
    """两种语言的文字（网页按当前语言显示，8786 用英文）"""
    return {"zh": zh, "en": en}


def finding(level, message, action=None):
    """插件 analyze() 返回的一条问题"""
    return {"level": level if level in LEVELS else "info", "message": message, "action": action}


def kv_lines(text, prefix=None):
    """'key value' 一行一个 -> [(key, value)]；prefix 给了只要以它开头的行（比如 remote 输出里自己加的标记）"""
    out = []
    for line in text.splitlines():
        if prefix and not line.startswith(prefix):
            continue
        k, _, v = (line[len(prefix):] if prefix else line).strip().partition(" ")
        if k:
            out.append((k, v.strip()))
    return out


def grep_catalog(lines, catalog):
    """catalog = [(正则, 级别, 说明, 建议)]：在若干行里找，同一条只报一次 -> [finding]"""
    out, seen = [], set()
    for pat, level, msg, hint in catalog:
        rx = re.compile(pat)
        for ln in lines:
            if rx.search(ln) and msg not in seen:
                seen.add(msg)
                out.append(finding(level, msg, hint))
                break
    return out


# ---------------- 按"特征表"检查程序输出（code_status / fem_status 的通用版，新插件用） ----------------
# sigs = {type: {"files": [输出文件通配符，每个取最新的一个], "done": 正常结束的正则,
#                "errors": [(正则, 说明, 建议)], "warns": [(正则, 说明, 建议)],
#                "done_files" / "error_files" / "warn_files": [存在就说明结束 / 出错 / 警告的标记文件，可以带通配符],
#                "last_only": True = 只看最后一条匹配的行}}
# 正则同时给 grep -E（GNU，集群上）和 Python re 用：用 \s \w [0-9]，不要 \d。
# 有的程序出错后也会打印"结束"标志，所以先看报错：有报错就不算正常结束。
def _sig_union(s):
    return "|".join(f"({x})" for x in [s.get("done")] + [e[0] for e in s.get("errors", [])] + [w[0] for w in s.get("warns", [])] if x)


def sig_remote(sigs, options):
    """给 remote(options) 用：只读 $HPC_JOB_TYPE 里判出来的类型的文件，每个文件只取结尾 tail_lines 行里匹配的"""
    import shlex
    n = int(options.get("tail_lines") or 400)
    out = ["now=$(date +%s)"]
    for t, s in sigs.items():
        body = []
        if s.get("files"):
            files = " ".join(s["files"])
            body.append(f'for f in $(for g in {files}; do ls -t -- $g 2>/dev/null | head -n 1; done | sort -u); do '
                        f'[ -f "$f" ] || continue; echo "file {t} $f $(( now - $(stat -c %Y "$f") ))"; '
                        f'tail -n {n} -- "$f" | grep -aE {shlex.quote(_sig_union(s))} | tail -n 15 | sed "s/^/line {t} /"; done')
        for kind in ("done", "error", "warn"):
            for g in s.get(f"{kind}_files", []):
                body.append(f'for f in {g}; do [ -e "$f" ] && echo "flag {t} {kind} $f"; done')
        if body:
            out.append(f'case " $HPC_JOB_TYPE " in *" {t} "*) ' + "; ".join(body) + ";; esac")
    return "\n".join(out)


def sig_analyze(sigs, ctx):
    """给 analyze(ctx) 用：-> {summary, findings, status}"""
    lines, files, flags = {}, [], {}
    for ln in ctx["output"].splitlines():
        parts = ln.split(" ", 2)
        if parts[0] == "file" and len(parts) == 3:
            name, _, age = parts[2].rpartition(" ")
            files.append(f"{name} ({int(age) // 60} min ago)" if age.isdigit() else parts[2])
        elif parts[0] == "line" and len(parts) == 3:
            lines.setdefault(parts[1], []).append(parts[2])
        elif parts[0] == "flag" and len(parts) == 3:
            kind, _, name = parts[2].partition(" ")
            flags.setdefault(parts[1], {}).setdefault(kind, []).append(name)
    findings, done = [], False
    for t in sorted(set(lines) | set(flags)):
        s = sigs.get(t)
        if not s:
            continue
        got, fl = lines.get(t, []), flags.get(t, {})
        if s.get("last_only"):  # 状态文件里记着历次运行（比如 CESM 的 CaseStatus）：只看最后一条
            got = got[-1:]
        done = done or bool(fl.get("done")) or bool(s.get("done") and any(re.search(s["done"], x) for x in got))
        for level, table in (("error", s.get("errors", [])), ("warn", s.get("warns", []))):
            for rx, msg, hint in table:
                hit = next((x for x in got if re.search(rx, x)), None)
                if hit:
                    findings.append(finding(level, f"{t}: {msg} — {hit.strip()[:120]}", hint))
        for kind, level in (("error", "error"), ("warn", "warn")):
            if fl.get(kind):
                findings.append(finding(level, f"{t}: {', '.join(fl[kind][:3])} {'present' if len(fl[kind]) > 1 else 'exists'}",
                                        "see the program's output for why"))
    levels = {f["level"] for f in findings}
    status = "error" if "error" in levels else "warn" if "warn" in levels else "done" if done and not ctx["running"] else \
        "ok" if ctx["running"] else None
    return {"summary": {"files": ", ".join(files) or None, "finished_normally": done}, "findings": findings, "status": status}
