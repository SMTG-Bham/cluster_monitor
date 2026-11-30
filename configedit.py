"""
改 config.yaml 里 clusters: 列表的小工具（只用标准库；app.py 和 install.py 共用）
====================================================================================
只动要改的那几行，其它内容和注释原样保留。不是完整的 YAML 解析：认的是
install.py / config.example.yaml 生成的那种写法——

    clusters:
      - name: young
        ssh_host: young
        enabled: true

每个集群一段，从 "- name: X" 开始，到下一行缩进不超过 "-" 的非空行为止。
"""

import json
import re

ITEM_RE = re.compile(r"(\s*)-\s+name:\s*(['\"]?)(.*?)\2\s*(#.*)?$")


def _indent(line):
    return len(line) - len(line.lstrip(" "))


def scalar(v):
    """写进 YAML 的单个值：true/false、数字原样，简单字符串不加引号，其它用 JSON 引号"""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    v = str(v)
    return v if re.fullmatch(r"[A-Za-z0-9_./-]+", v) and v.lower() not in ("true", "false", "yes", "no", "null", "on", "off") \
        else json.dumps(v, ensure_ascii=False)


def clusters(lines):
    """[{name, start, end, base, keys: {键: 原文值}}]；start = "- name" 那行，end = 段尾（不含段尾空行）"""
    start = next((i for i, ln in enumerate(lines) if re.match(r"clusters:\s*(#.*)?$", ln)), None)
    if start is None:
        return []
    out = []
    i = start + 1
    while i < len(lines):
        ln = lines[i].rstrip("\n")
        if ln.strip() and not ln.startswith((" ", "#", "\t", "-")):
            break  # 出了 clusters: 段
        m = ITEM_RE.match(ln)
        if not m:
            i += 1
            continue
        base = len(m.group(1))
        end = i + 1
        while end < len(lines) and (not lines[end].strip() or _indent(lines[end]) > base):
            end += 1
        while end > i + 1 and not lines[end - 1].strip():
            end -= 1
        keys = {}
        for k in range(i + 1, end):
            km = re.match(r"\s*([A-Za-z_][\w-]*)\s*:\s*(.*?)\s*(#.*)?$", lines[k].rstrip("\n"))
            if km and _indent(lines[k]) == base + 2:
                keys[km.group(1)] = km.group(2).strip("\"'")
        out.append({"name": m.group(3), "start": i, "end": end, "base": base, "keys": keys})
        i = end
    return out


def section_end(lines):
    """clusters: 段最后一个集群之后、下一个顶层内容之前的位置（新集群插在这里）"""
    cs = clusters(lines)
    if cs:
        return cs[-1]["end"]
    start = next((i for i, ln in enumerate(lines) if re.match(r"clusters:\s*(#.*)?$", ln)), None)
    if start is None:
        raise ValueError("no clusters: section")
    return start + 1


def set_keys(text, cluster, updates):
    """updates = {键: 值}；列表写成 [a, b]，字典写成 {"a": "b"}，其它用 scalar()；None / 空列表 / 空字典 = 删掉这个键"""
    lines = text.splitlines(keepends=True)
    c = next((x for x in clusters(lines) if x["name"] == cluster), None)
    if c is None:
        raise ValueError(f"cluster {cluster} not found in config.yaml")
    item, end, key_ind = c["start"], c["end"], c["base"] + 2
    for key, vals in updates.items():
        if vals is None or vals == [] or vals == {}:
            new = []
        elif isinstance(vals, dict):  # {"a": "b"} 写成 JSON 那样的一行（也是合法 YAML）
            new = [" " * key_ind + f"{key}: " + json.dumps(vals, ensure_ascii=False) + "\n"]
        elif isinstance(vals, (list, tuple)):
            new = [" " * key_ind + f"{key}: [" + ", ".join(json.dumps(v, ensure_ascii=False) for v in vals) + "]\n"]
        else:
            new = [" " * key_ind + f"{key}: {scalar(vals)}\n"]
        k = next((i for i in range(item + 1, end) if _indent(lines[i]) == key_ind
                  and re.match(rf"{re.escape(key)}\s*:", lines[i].strip())), None)
        if k is None:
            lines[end:end] = new
            end += len(new)
            continue
        e = k + 1  # 原来是多行写法的也一起换掉
        while e < end and lines[e].strip() and (_indent(lines[e]) > key_ind
                                                or (_indent(lines[e]) == key_ind and lines[e].lstrip().startswith("- "))):
            e += 1
        lines[k:e] = new
        end += len(new) - (e - k)
    return "".join(lines)


def add_cluster(text, name, ssh_host, scheduler=None):
    lines = text.splitlines(keepends=True)
    if any(c["name"] == name for c in clusters(lines)):
        raise ValueError(f"cluster {name} already exists")
    at = section_end(lines)
    block = [f"  - name: {scalar(name)}\n", f"    ssh_host: {scalar(ssh_host)}\n", "    enabled: true\n"]
    if scheduler:
        block.append(f"    scheduler: {scalar(scheduler)}\n")
    if at > 0 and lines[at - 1].strip() and not lines[at - 1].rstrip().endswith("clusters:"):
        block.insert(0, "\n")
    lines[at:at] = block
    return "".join(lines)


def remove_cluster(text, name):
    lines = text.splitlines(keepends=True)
    c = next((x for x in clusters(lines) if x["name"] == name), None)
    if c is None:
        raise ValueError(f"cluster {name} not found in config.yaml")
    s, e = c["start"], c["end"]
    while s > 0 and lines[s - 1].strip().startswith("#") and _indent(lines[s - 1]) == c["base"]:
        s -= 1  # 紧挨着上面的注释（"# 旧的 MMM Hub Young（SGE）"）一起删
    while e < len(lines) and not lines[e].strip():
        e += 1
        break  # 顺带删掉后面一个空行
    del lines[s:e]
    return "".join(lines)


def set_top_list(text, key, vals):
    """改顶层的一个列表键（如 plugins_disabled: [a, b]）：有就换掉那一行（多行写法连着换），没有就加在最后；空列表删掉"""
    return set_top_value(text, key, list(vals))


def set_top_value(text, key, vals):
    """改顶层的一个键：列表 / 字典写成一行 JSON（也是合法 YAML），其它用 scalar()；空的 / None 删掉这个键"""
    lines = text.splitlines(keepends=True)
    if vals is None or vals == [] or vals == {}:
        new = []
    elif isinstance(vals, (list, dict)):
        new = [f"{key}: " + json.dumps(vals, ensure_ascii=False) + "\n"]
    else:
        new = [f"{key}: {scalar(vals)}\n"]
    k = next((i for i, ln in enumerate(lines) if re.match(rf"{re.escape(key)}\s*:", ln)), None)
    if k is None:
        if new and lines and not lines[-1].endswith("\n"):
            lines[-1] += "\n"
        return "".join(lines + new)
    e = k + 1
    while e < len(lines) and lines[e].strip() and (lines[e].startswith((" ", "\t")) or lines[e].lstrip().startswith("- ")):
        e += 1
    lines[k:e] = new
    return "".join(lines)
