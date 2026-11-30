"""在集群上、job 的工作目录里执行（用 config.yaml 里这个集群的 plugin_python，默认 python3）。
用 pymatgen 读 OSZICAR / vasprun.xml / INCAR，最后打印一行 '@@JSON {...}'（前面 pymatgen 的警告之类不影响）。"""
import json
import os
import warnings

warnings.filterwarnings("ignore")
opt = json.loads(os.environ.get("HPC_PLUGIN_OPTIONS") or "{}")
n = int(opt.get("last_steps") or 10)
out = {}

try:
    from pymatgen.io.vasp.inputs import Incar
    if os.path.exists("INCAR"):
        inc = Incar.from_file("INCAR")
        out.update(EDIFFG=inc.get("EDIFFG"), NSW=inc.get("NSW"), NELM=inc.get("NELM", 60), IBRION=inc.get("IBRION"))
except Exception as e:  # noqa: BLE001
    out["incar_error"] = f"{type(e).__name__}: {e}"

try:
    from pymatgen.io.vasp.outputs import Oszicar
    if os.path.exists("OSZICAR"):
        osz = Oszicar("OSZICAR")
        st = osz.ionic_steps
        out["n_ionic"] = len(st)
        out["F"] = [s.get("F") for s in st[-n:]]
        out["dE"] = [s.get("dE") for s in st[-n:]]
        # 每个离子步用了几个电子步（最后几个）：一直顶到 NELM 说明 SCF 不收敛
        out["n_elec"] = [len(e) for e in osz.electronic_steps[-n:]]
except Exception as e:  # noqa: BLE001
    out["oszicar_error"] = f"{type(e).__name__}: {e}"

mx = float(opt.get("vasprun_max_mb") or 50)
if os.path.exists("vasprun.xml"):
    size_mb = os.path.getsize("vasprun.xml") / 1e6
    out["vasprun_mb"] = round(size_mb, 1)
    if size_mb < mx:
        try:
            import numpy as np
            from pymatgen.io.vasp.outputs import Vasprun
            v = Vasprun("vasprun.xml", parse_dos=False, parse_eigen=False, parse_projected_eigen=False,
                        parse_potcar_file=False, exception_on_bad_xml=False)  # 还在跑的 job 的 xml 是不完整的
            out["fmax"] = [round(float(np.max(np.linalg.norm(s["forces"], axis=1))), 4)
                           for s in v.ionic_steps[-n:] if s.get("forces") is not None]
        except Exception as e:  # noqa: BLE001
            out["vasprun_error"] = f"{type(e).__name__}: {e}"[:200]

print("@@JSON " + json.dumps(out))
