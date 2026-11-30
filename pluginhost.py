"""
插件：按计算程序检查 job（思路参考 VS Code 的扩展）
=====================================================
每个插件是 plugins/ 下的一个 Python 子包，启动时动态扫描、建索引（插件中心可以搜索）：

    plugins/vasp_status/__init__.py      MANIFEST = {...} + remote(options) + analyze(ctx)
    plugins/vasp_progress/__init__.py    + remote.py（在集群上跑的脚本，MANIFEST["remote"]["script"]）

MANIFEST 的字段（全部见 plugins/README.md）：
    name, displayName, version, description, author, category（插件中心分组）, tags（搜索用）,
    kind:      folder = 读 job 工作目录时跑（remote + analyze）
               jobs   = 每次刷新在本机看 job 列表（alerts(ctx) / patch_alerts(alerts, ctx) / analyze_jobs(ctx)）
    depends:   依赖的插件（它们关了，这个也不生效），比如 ["job_type"]
    appliesTo: 只对这些计算类型跑（job_type 插件判出来的，比如 ["vasp"]）；不写 = 用 markers 判断
    markers:   目录里有其中任何一个才跑（没有 appliesTo 时用）
    exports:   这个插件的输出里 '@@TYPES a b' 这一行设成后面插件能看到的作业类型（job_type 用）
    auto:      便宜、可以在刷新后自动检查在跑 job 时跑（job_type 的 auto_check_running 打开时）
    detect:    给 job_type 补充判定规则（见 plugins/job_type）
    requires:  {"local": [...], "remote": {"python": [...], "commands": [...]}}，installHint
    remote:    {"script": "remote.py", "interpreter": "python" | "sh", "timeout": 秒}
    settings:  {key: {type, default, description}}，插件中心里当输入框，存进 config.yaml 的 plugin_options

从哪里加载：仓库里的 plugins/、~/.config/hpcjobs/plugins/（Windows 是 %APPDATA%\\hpcjobs\\plugins）、
config.yaml 的 plugin_dirs、pip 包的入口点（group = "hpc_dashboard.plugins"）。同名的后加载的覆盖先加载的。
单个 .py 文件（模块里写 MANIFEST 或 NAME / MARKERS / OPTIONS / remote / analyze）也可以。

按需加载：启动时只用 ast 读每个插件的 MANIFEST（不执行插件代码），插件中心照样能列出、搜索全部插件；
只有开着的插件才 import（启动时、或在插件中心打开时），关着的插件的代码和它 import 的库（pymatgen 之类）都不加载。
所以 MANIFEST 最好写成字面量（不调用函数）；不是字面量、或者没写 kind 的，只好启动时直接 import。

安全：插件的 Python 在本机运行，它的脚本在你的集群账户下运行。只装你信得过的插件；dashboard 不会自己下载插件或依赖。
"""

import ast
import importlib.util
import inspect
import json
import os
import shlex
import sys
import threading
import traceback

APP_DIR = os.path.dirname(os.path.abspath(__file__))
LEVELS = ("error", "warn", "info")
TYPE_VAR = "HPC_JOB_TYPE"


def user_dir():
    base = os.environ.get("APPDATA") if os.name == "nt" else (os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"))
    return os.path.join(base or os.path.expanduser("~"), "hpcjobs", "plugins")


def _load(path, tag, package_dir=None):
    """导入一个插件模块；子包的话允许包里 from . import xxx"""
    modname = f"hpc_plugins.{tag}"
    spec = importlib.util.spec_from_file_location(modname, path, submodule_search_locations=[package_dir] if package_dir else None)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[modname] = mod
    spec.loader.exec_module(mod)
    return mod


def static_manifest(path):
    """不执行代码，读出文件里的 MANIFEST = {...}（必须是字面量，还要写了 kind）；读不出返回 None（只好 import）"""
    try:
        with open(path, encoding="utf-8") as f:
            tree = ast.parse(f.read(), path)
        for node in tree.body:
            if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "MANIFEST" for t in node.targets):
                m = ast.literal_eval(node.value)
                return m if isinstance(m, dict) and m.get("kind") in ("folder", "jobs") else None
    except (OSError, SyntaxError, ValueError):
        return None
    return None


class Plugin:
    def __init__(self, source, module=None, folder=None, manifest=None, init_path=None, tag=None):
        """module 给了 = 已经 import；否则 manifest + init_path，用到时（module 属性）才 import"""
        self.source, self.folder = source, folder
        self._module, self._init_path, self._tag, self.load_error = module, init_path, tag, None
        self._load_lock = threading.Lock()
        g = (lambda k, d=None: getattr(module, k, d)) if module is not None else (lambda k, d=None: d)
        m = dict(manifest if manifest is not None else (g("MANIFEST", None) or {}))
        self.manifest = m
        self.name = str(m.get("name") or g("NAME") or os.path.splitext(os.path.basename(source.rstrip("/")))[0])
        self.display = str(m.get("displayName") or self.name)
        self.version = str(m.get("version") or "")
        self.description = str(m.get("description") or g("DESCRIPTION", "") or ((module.__doc__ or "") if module is not None else "").strip().split("\n")[0])
        self.author = str(m.get("author") or "")
        self.category = str(m.get("category") or "other")
        self.tags = [str(x) for x in m.get("tags") or []]
        self.kind = str(m.get("kind") or ("jobs" if any(callable(g(k)) for k in ("alerts", "patch_alerts", "analyze_jobs")) else "folder"))
        self.depends = [str(x) for x in m.get("depends") or []]
        self.applies = [str(x).lower() for x in m.get("appliesTo") or []]
        self.markers = [str(x) for x in (m.get("markers") or g("MARKERS") or ([] if self.applies else ["*"]))]
        self.exports = bool(m.get("exports"))
        self.auto = bool(m.get("auto"))
        self.detect = list(m.get("detect") or [])
        # "report": {"title": ...}：jobs 插件可以给一份报告（report(ctx)，按需算，比如过去 job 的碳足迹）
        self.report = dict(m["report"]) if isinstance(m.get("report"), dict) else None
        req = m.get("requires") or {}
        self.req_local = [str(x) for x in req.get("local") or []]
        self.req_remote_py = [str(x) for x in (req.get("remote") or {}).get("python") or []]
        self.req_remote_cmd = [str(x) for x in (req.get("remote") or {}).get("commands") or []]
        self.install_hint = m.get("installHint") or {}
        rem = m.get("remote") or {}
        self.script = None
        if rem.get("script") and folder:
            with open(os.path.join(folder, rem["script"]), encoding="utf-8") as f:
                self.script = f.read()
        self.interpreter = rem.get("interpreter") or ("python" if (rem.get("script") or "").endswith(".py") else "sh")
        self.timeout = rem.get("timeout")
        self.settings = {k: dict(v) if isinstance(v, dict) else {"default": v} for k, v in (m.get("settings") or {}).items()}
        for k, v in (g("OPTIONS") or {}).items():
            self.settings.setdefault(k, {"default": v})
        self.missing_local = [p for p in self.req_local if importlib.util.find_spec(p.split(">")[0].split("=")[0].strip()) is None]
        self.remote_missing = {}  # 集群 -> 上次检查缺的集群上的依赖

    @property
    def loaded(self):
        return self._module is not None

    @property
    def module(self):
        """第一次用到时才 import（开着的插件启动时就 load，见 Registry.load_enabled）"""
        if self._module is None:
            with self._load_lock:
                if self._module is None:
                    if self.load_error:
                        raise RuntimeError(self.load_error)
                    try:
                        self._module = _load(self._init_path, self._tag, self.folder)
                    except Exception as e:  # noqa: BLE001
                        self.load_error = f"{type(e).__name__}: {e}"
                        raise
        return self._module

    def options(self, config):
        base = {k: v.get("default") for k, v in self.settings.items()}
        return {**base, **((config.get("plugin_options") or {}).get(self.name) or {})}

    def call(self, fn_name, *args):
        try:
            mod = self.module
        except Exception:  # noqa: BLE001  加载失败已经记在 load_error，插件中心会显示
            return None
        fn = getattr(mod, fn_name, None)
        return fn(*args) if callable(fn) else None

    def remote_cmd(self, config, cluster_cfg, registry):
        opts = self.options(config)
        py = (cluster_cfg or {}).get("plugin_python") or config.get("plugin_python") or "python3"
        fn = getattr(self.module, "remote", None)
        if callable(fn):  # remote(options) 或 remote(options, registry)（job_type 要拿别的插件的判定规则）
            return fn(opts, registry) if len(inspect.signature(fn).parameters) >= 2 else fn(opts)
        if self.script is None:
            return ""
        env = "HPC_PLUGIN_OPTIONS=" + shlex.quote(json.dumps(opts))
        if self.interpreter == "python":
            return f"{env} {py} - <<'HPC_PLUGIN_EOF'\n{self.script}\nHPC_PLUGIN_EOF"
        return f"{env} sh -s <<'HPC_PLUGIN_EOF'\n{self.script}\nHPC_PLUGIN_EOF"

    def deps_check(self, config, cluster_cfg):
        if not (self.req_remote_py or self.req_remote_cmd):
            return ""
        py = (cluster_cfg or {}).get("plugin_python") or config.get("plugin_python") or "python3"
        checks = [f"{py} -c 'import {p}' >/dev/null 2>&1 || {{ echo '@@MISSING python:{p}'; miss=1; }}" for p in self.req_remote_py]
        checks += [f"command -v {shlex.quote(c)} >/dev/null 2>&1 || {{ echo '@@MISSING command:{c}'; miss=1; }}" for c in self.req_remote_cmd]
        return "miss=0; " + "; ".join(checks) + "; "

    def info(self):
        return {"name": self.name, "displayName": self.display, "version": self.version, "description": self.description,
                "author": self.author, "category": self.category, "kind": self.kind, "tags": self.tags,
                "depends": self.depends, "appliesTo": self.applies, "applies": self.applies, "markers": self.markers, "auto": self.auto,
                "exports": self.exports, "detect_rules": len(self.detect), "report": self.report,
                "source": self.source, "settings": self.settings, "install_hint": self.install_hint,
                "requires": {"local": self.req_local, "remote_python": self.req_remote_py, "remote_commands": self.req_remote_cmd},
                "missing_local": self.missing_local, "remote_missing": self.remote_missing,
                "loaded": self.loaded, "load_error": self.load_error}


class Registry:
    """动态索引：扫描插件目录 + 入口点；enabled() 按 plugins_disabled 和依赖过滤（网页上改了马上生效）"""

    def __init__(self, config):
        self.config = config
        self.lock = threading.Lock()
        self.all, self.errors = [], []
        self.reload()

    def dirs(self):
        return [os.path.join(APP_DIR, "plugins"), user_dir()] + [os.path.expanduser(d) for d in (self.config.get("plugin_dirs") or [])]

    def reload(self):
        found, errors = {}, []
        for d in self.dirs():
            if not os.path.isdir(d):
                continue
            for fn in sorted(os.listdir(d)):
                path = os.path.join(d, fn)
                try:
                    if os.path.isdir(path) and os.path.isfile(os.path.join(path, "__init__.py")):
                        init, tag, folder = os.path.join(path, "__init__.py"), fn, path
                    elif fn.endswith(".py") and not fn.startswith("_"):
                        init, tag, folder = path, os.path.splitext(fn)[0], None
                    else:
                        continue
                    m = static_manifest(init)
                    # MANIFEST 是字面量：先不 import；否则只好现在 import 才知道它是什么
                    p = Plugin(path, folder=folder, manifest=m, init_path=init, tag=tag) if m else Plugin(path, _load(init, tag, folder), folder)
                    found[p.name] = p
                except Exception as e:  # noqa: BLE001  一个插件坏了不影响别的
                    errors.append((path, f"{type(e).__name__}: {e}"))
        try:
            from importlib.metadata import entry_points
            eps = entry_points()
            group = eps.select(group="hpc_dashboard.plugins") if hasattr(eps, "select") else eps.get("hpc_dashboard.plugins", [])
            for ep in group:
                try:
                    obj = ep.load()
                    p = Plugin(f"entry point {ep.name}", obj, os.path.dirname(getattr(obj, "__file__", "") or "") or None)
                    found[p.name] = p
                except Exception as e:  # noqa: BLE001
                    errors.append((f"entry point {ep.name}", f"{type(e).__name__}: {e}"))
        except Exception:  # noqa: BLE001
            pass
        with self.lock:
            self.all, self.errors = [p for _, p in sorted(found.items())], errors
        self.load_enabled()

    def load_enabled(self):
        """把开着的插件 import 进来（启动时、插件中心打开一个插件时）；加载失败的记进 errors，插件变成不生效"""
        for p in self.all:
            if not p.loaded and not p.load_error and self.why_off(p) is None:
                try:
                    p.module
                except Exception:  # noqa: BLE001
                    self.errors.append((p.source, p.load_error))

    def get(self, name):
        return next((p for p in self.all if p.name == name), None)

    def why_off(self, p, seen=None):
        """插件为什么不生效（None = 生效）：自己被关了 / 本机缺依赖 / 依赖的插件没开"""
        seen = (seen or set()) | {p.name}
        if p.name in set(self.config.get("plugins_disabled") or []):
            return "disabled"
        if p.missing_local:
            return "missing local: " + ", ".join(p.missing_local)
        if p.load_error:
            return "load error: " + p.load_error
        for d in p.depends:
            q = self.get(d)
            if not q:
                return f"needs plugin {d} (not installed)"
            if d not in seen and self.why_off(q, seen):
                return f"needs plugin {d}"
        return None

    def is_enabled(self, name):
        p = self.get(name)
        return (name not in set(self.config.get("plugins_disabled") or [])) if p is None else self.why_off(p) is None

    def enabled(self, kind=None):
        """生效的插件，导出作业类型的（job_type）排在前面"""
        ps = [p for p in self.all if self.why_off(p) is None and (kind is None or p.kind == kind)]
        return sorted(ps, key=lambda p: (not p.exports, p.name))

    def option(self, name, key, default=None):
        p = self.get(name)
        opts = p.options(self.config) if p else ((self.config.get("plugin_options") or {}).get(name) or {})
        v = opts.get(key)
        return default if v is None else v

    def reports(self):
        """生效的、带报告的插件（MANIFEST 里有 "report"）"""
        return [p for p in self.enabled("jobs") if p.report]

    def detect_rules(self):
        """所有生效插件补充的 job_type 判定规则"""
        return [r for p in self.enabled() for r in p.detect]


def shell_blocks(registry, config, cluster_cfg=None, auto_only=False):
    """每个读目录的插件一段：导出类型的先跑（设 $HPC_JOB_TYPE），appliesTo 的按类型跑，否则按 markers；
    先查集群上的依赖，齐了才跑；带超时和输出上限"""
    max_bytes = int(config.get("plugin_output_kb", 64)) * 1024
    out = []
    for p in registry.enabled("folder"):
        if auto_only and not p.auto:
            continue
        timeout = int(((config.get("plugin_options") or {}).get(p.name) or {}).get("timeout") or p.timeout
                      or config.get("plugin_timeout_seconds", 20))
        try:
            cmd = p.remote_cmd(config, cluster_cfg, registry) or "true"
        except Exception as e:  # noqa: BLE001
            cmd = f"echo {shlex.quote('remote() failed: ' + str(e))}"
        run = f"timeout {timeout} sh -c {shlex.quote(cmd)} 2>&1 </dev/null | head -c {max_bytes}"
        deps = p.deps_check(config, cluster_cfg)
        if p.exports:  # 输出存下来，'@@TYPES ...' 那一行设成后面插件看得到的类型
            out.append(f"__o=$( {run} ); echo '@@PLUGIN {p.name}'; printf '%s\\n' \"$__o\"; echo '@@ENDPLUGIN'; "
                       f"export {TYPE_VAR}=\"$(printf '%s\\n' \"$__o\" | sed -n 's/^@@TYPES //p' | tail -n 1)\"")
            continue
        body = f"{deps}if [ \"$miss\" = 0 ]; then {run}; fi" if deps else run
        block = f"echo '@@PLUGIN {p.name}'; ( {body} ); echo; echo '@@ENDPLUGIN'"
        if p.applies:
            pats = "|".join(f'*" {t} "*' for t in p.applies)
            out.append(f"case \" ${TYPE_VAR} \" in {pats}) {block};; esac")
        else:
            markers = " ".join(m if any(ch in m for ch in "*?[") else shlex.quote(m) for m in p.markers)
            out.append(f"if [ -n \"$(ls -d -- {markers} 2>/dev/null | head -n 1)\" ]; then {block}; fi")
    return out


def run_analyze(registry, raw, ctx_base):
    """raw: {插件名: 输出文本}。-> {插件名: {summary, findings, description, status, raw}}"""
    out = {}
    cluster, cfg = ctx_base.get("cluster"), ctx_base.get("config") or {}
    types = []
    for name, text in raw.items():  # 先拿到判出来的类型，给后面的插件
        p = registry.get(name)
        if p and p.exports:
            for ln in text.splitlines():
                if ln.startswith("@@TYPES "):
                    types = ln[8:].split()
    for name, text in raw.items():
        p = registry.get(name)
        if not p:
            continue
        missing = [ln.split(" ", 1)[1].strip() for ln in text.splitlines() if ln.startswith("@@MISSING ")]
        p.remote_missing[cluster] = missing
        if missing:
            hint = p.install_hint.get("remote") or ("pip install --user " + " ".join(m.split(":", 1)[1] for m in missing if m.startswith("python:")))
            py = (ctx_base.get("cluster_cfg") or {}).get("plugin_python") or cfg.get("plugin_python") or "python3"
            out[name] = {"summary": {}, "description": p.description, "raw": text[-500:], "findings": [{
                "level": "info", "message": f"{name} needs {', '.join(missing)} on {cluster} (python: {py}); skipped",
                "action": f"on {cluster}: {hint}   (or set plugin_python for {cluster} in config.yaml to an env that has it)"}]}
            continue
        ctx = {k: v for k, v in ctx_base.items() if k not in ("config", "cluster_cfg")}
        ctx.update(output=text, options=p.options(cfg), types=types)
        try:
            res = (p.call("analyze", ctx) if callable(getattr(p.module, "analyze", None)) else json.loads(text)) or {}
            findings = []
            for f in res.get("findings") or []:
                lv = str(f.get("level", "info")).lower()
                findings.append({"level": lv if lv in LEVELS else "info", "message": str(f.get("message", ""))[:500],
                                 "action": str(f.get("action", ""))[:300] or None})
            summ = {}
            for k, v in (res.get("summary") or {}).items():
                summ[str(k)] = [x for x in v if isinstance(x, (int, float))][-50:] if isinstance(v, (list, tuple)) else v
            out[name] = {"summary": summ, "findings": findings, "description": p.description,
                         "status": res.get("status")}  # ok / warn / error / done：作业状态前的图标
        except Exception as e:  # noqa: BLE001  插件的 bug 只变成一条提示
            tb = traceback.extract_tb(sys.exc_info()[2])[-1]
            out[name] = {"summary": {}, "description": p.description, "findings": [{
                "level": "info", "action": None,
                "message": f"plugin {name} crashed: {type(e).__name__}: {e} ({os.path.basename(tb.filename)}:{tb.lineno})"}]}
        out[name]["raw"] = text[-2000:]
    return out


def health(results):
    """一个目录里各插件的结果合成一个状态（作业状态前的图标）：
    error（有 error）> warn（有 warn）> ok（判出类型、有插件检查过、没问题）> done（正常结束）；没检查过 None"""
    if not results:
        return None
    jt = (results.get("job_type") or {}).get("summary") or {}
    types = [t for t in str(jt.get("types") or "").split() if t]
    level, notes, checked, done = None, [], False, False
    rank = {"error": 3, "warn": 2}
    for name, r in results.items():
        if name == "job_type":
            continue
        checked = checked or bool(r.get("summary") or r.get("status"))
        done = done or r.get("status") == "done"
        for f in r.get("findings") or []:
            if f["level"] in rank:
                notes.append(f"{name}: {f['message']}")
                if rank[f["level"]] > rank.get(level, 0):
                    level = f["level"]
        st = r.get("status")
        if st in rank and rank[st] > rank.get(level, 0):
            level = st
    if level is None:
        level = "done" if done else ("ok" if checked else None)
    return {"types": types, "level": level, "notes": notes[:6]}
