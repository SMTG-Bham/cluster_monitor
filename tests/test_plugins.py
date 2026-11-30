"""
插件：
- 静态检查：所有内置插件的 MANIFEST 是字面量（不 import 就能读）、带 kind；appliesTo 和特征表一致；
  特征表里的正则在 Python 和 GNU grep -E 里都合法，而且不用 \\d（grep -E 不认）
- 按需加载：没开的插件不 import
- 端到端：在临时目录里造各种程序的作业目录（输出里放核对过的原文），用真的 shell 跑判类型 + 各插件，看结论
"""

import os
import re
import shutil
import subprocess
import tempfile
import unittest

from tests.helpers import ROOT

import jobfiles  # noqa: E402
import pluginhost  # noqa: E402

PLUGIN_DIR = os.path.join(ROOT, "plugins")
BUILTIN = sorted(d for d in os.listdir(PLUGIN_DIR) if os.path.isfile(os.path.join(PLUGIN_DIR, d, "__init__.py")))
HAVE_GREP = shutil.which("grep") is not None and shutil.which("bash") is not None


def all_regexes(mod):
    """插件模块里的特征表正则：SIGS（新格式 dict 或老格式 tuple）"""
    sigs = getattr(mod, "SIGS", {}) or {}
    for t, s in sigs.items():
        if isinstance(s, dict):
            rx = [s.get("done")] + [e[0] for e in s.get("errors", [])] + [w[0] for w in s.get("warns", [])]
        elif len(s) == 4:   # fem_status：(globs, done, errs, warns)
            rx = [s[1]] + [e[0] for e in s[2]] + [w[0] for w in s[3]]
        else:               # code_status：(done, errs, warns)
            rx = [s[0]] + [e[0] for e in s[1]] + [w[0] for w in s[2]]
        for r in rx:
            if r:
                yield t, r


class StaticTest(unittest.TestCase):
    def test_manifests_are_literal(self):
        for name in BUILTIN:
            m = pluginhost.static_manifest(os.path.join(PLUGIN_DIR, name, "__init__.py"))
            self.assertIsInstance(m, dict, f"{name}: MANIFEST must be a plain literal (read without importing)")
            self.assertIn("kind", m, name)
            self.assertEqual(m.get("name"), name, f"{name}: MANIFEST name should match the folder")

    def test_regexes_valid_in_python_and_grep(self):
        reg = pluginhost.Registry({"plugins_disabled": []})
        for name in BUILTIN:
            mod = reg.get(name).module
            for t, r in all_regexes(mod):
                re.compile(r)
                self.assertNotIn(r"\d", r, f"{name}/{t}: use [0-9], grep -E does not know \\d: {r}")
                if HAVE_GREP:
                    p = subprocess.run(["grep", "-aE", "-e", r], input="", capture_output=True, text=True)
                    self.assertNotEqual(p.returncode, 2, f"{name}/{t}: grep -E rejects {r}: {p.stderr}")

    def test_applies_to_matches_table(self):
        reg = pluginhost.Registry({"plugins_disabled": []})
        for name in BUILTIN:
            mod = reg.get(name).module
            if getattr(mod, "SIGS", None) and mod.MANIFEST.get("appliesTo"):
                self.assertEqual(sorted(mod.MANIFEST["appliesTo"]), sorted(mod.SIGS), name)

    def test_disabled_plugins_are_not_imported(self):
        reg = pluginhost.Registry({"plugins_disabled": ["vasp_progress", "carbon"]})
        self.assertFalse(reg.get("vasp_progress").loaded)
        self.assertFalse(reg.get("carbon").loaded)
        self.assertTrue(reg.get("job_type").loaded)
        self.assertIsNotNone(reg.why_off(reg.get("carbon")))

    def test_depends_greys_out(self):
        reg = pluginhost.Registry({"plugins_disabled": ["job_type"]})
        self.assertIsNotNone(reg.why_off(reg.get("vasp_status")))  # 依赖 job_type


def write(d, name, text=""):
    path = os.path.join(d, name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


# 目录名 -> (文件 {名字: 内容}, 期望的类型, 期望的结论)；结论 done = 正常结束，error / warn = 有问题
FIXTURES = {
    "vasp": ({"INCAR": "ENCUT = 520\n", "POSCAR": "x\n", "POTCAR": "x\n", "KPOINTS": "x\n", "vasp.out": "x\n"}, ["vasp"], None),
    "amber_ok": ({"prod.prmtop": "x", "mdin": " &cntrl\n  imin=0,\n /\n",
                  "mdout": "| Final Performance Info:\n|  Total wall time:   300 seconds\n"}, ["amber"], "done"),
    "amber_shake": ({"sys.parm7": "x", "mdout": " Coordinate resetting (SHAKE) cannot be accomplished,\n"}, ["amber"], "error"),
    "namd_err": ({"run.namd": "structure  sys.psf\nparameters par.prm\n",
                  "run.log": "FATAL ERROR: Atoms moving too fast\nEnd of program\n"}, ["namd"], "error"),
    "dlpoly": ({"CONTROL": "x", "FIELD": "x", "CONFIG": "x", "OUTPUT": " run terminated after 1000 steps (2.0 ps)\n"}, ["dl_poly"], "done"),
    "wrf_ok": ({"namelist.input": "x", "wrfinput_d01": "x", "rsl.error.0000": "d01 wrf: SUCCESS COMPLETE WRF\n"}, ["wrf"], "done"),
    "wrf_cfl": ({"wrfbdy_d01": "x", "rsl.error.0000": "     5 points exceeded v_cfl = 2 in domain d01\n"}, ["wrf"], "warn"),
    "psi4": ({"input.dat": "molecule h2o {\nO\n}\nenergy('scf')\n",
              "output.dat": "*** Psi4 exiting successfully. Buy a developer a beer!\n"}, ["psi4"], "done"),
    "turbomole": ({"control": "$coord\n", "coord": "x", "job.last": "    ****  ridft : all done  ****\n", "not.converged": ""},
                  ["turbomole"], "warn"),
    "xtb": ({"xtbrestart": "x", ".xtboptok": "", "xtb.out": " * finished run on 2024/01/01\n"}, ["xtb"], "done"),
    "crystal": ({"mgo.d12": "x", "mgo.out": " SCF ENDED - TOO MANY CYCLES\n EEEEEEEEEE TERMINATION  DATE\n"}, ["crystal"], "warn"),
    "lobster": ({"lobsterin": "x", "lobsterout": "abs. charge spilling:  7.21%\nfinished in 0 h 0 min 5 s of wall time\n"},
                ["lobster"], "warn"),
    "fluent": ({"case.cas.h5": "x", "run.trn": "Divergence detected in AMG solver: x-momentum\n"}, ["fluent"], "error"),
    "cesm": ({"env_run.xml": "x", "CaseStatus": "case.run starting\ncase.run error\ncase.run starting\ncase.run success\n"},
             ["cesm"], "done"),
    "nemo": ({"namelist_cfg": "x", "ocean.output": " W A R N I N G\n", "output.abort.nc": "x"}, ["nemo"], "error"),
    "qe_ph": ({"ph.in": " &inputph\n  tr2_ph=1e-14\n /\n", "ph.out": "     No convergence has been achieved\n"}, ["qe"], "warn"),
    "gamess": ({"h2o.inp": " $CONTRL SCFTYP=RHF $END\n", "h2o.log": " EXECUTION OF GAMESS TERMINATED NORMALLY\n"}, ["gamess"], "done"),
    "lammps": ({"in.melt": "units lj\natom_style atomic\n", "log.lammps": "LAMMPS (2 Aug 2023)\nERROR: Lost atoms: original 4000 current 3999\n"},
               ["lammps"], "error"),
    "openfoam": ({"system/controlDict": "x", "log.simpleFoam": "--> FOAM FATAL ERROR:\n"}, ["openfoam"], "error"),
    "cp2k": ({"run.inp": "&FORCE_EVAL\n&END\n", "run.out": " PROGRAM ENDED AT  2024\n"}, ["cp2k"], "done"),
    "empty": ({"notes.txt": "nothing to see\n"}, ["unknown"], None),
}


@unittest.skipUnless(HAVE_GREP, "needs bash and grep")
class EndToEndTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp(prefix="hpcdash-fixtures-")
        for name, (files, _, _) in FIXTURES.items():
            for f, text in files.items():
                write(os.path.join(cls.dir, name), f, text)
        cls.reg = pluginhost.Registry({"plugins_disabled": []})
        cls.dirs = [os.path.join(cls.dir, n) for n in FIXTURES]

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir, ignore_errors=True)

    def run_dirs(self, auto_only):
        blocks = pluginhost.shell_blocks(self.reg, {}, {"name": "t"}, auto_only=auto_only)
        cmd = jobfiles.build_cmd([(d, []) for d in self.dirs], [], 30, du_timeout=0, loop_file=None, plugin_blocks=blocks)
        self.assertLess(len(cmd), 128 * 1024, "one ssh argument must stay under the 128 KB limit")
        out = subprocess.run(["bash", "-c", cmd], capture_output=True, text=True)
        parsed = jobfiles.parse_output(out.stdout)
        res = {}
        for n, d in enumerate(self.dirs):
            rec = parsed.get(n) or {}
            r = pluginhost.run_analyze(self.reg, rec.get("plugins") or {}, {
                "config": {}, "cluster_cfg": {}, "cluster": "t", "dir": d, "jobs": [], "running": False,
                "files": [e["name"] for e in rec.get("ls", [])], "ls": rec.get("ls", []), "count": rec.get("count"), "size_kb": None})
            res[os.path.basename(d)] = pluginhost.health(r) or {}
        return res

    def test_detection_and_status(self):
        res = self.run_dirs(auto_only=False)
        for name, (_, types, level) in FIXTURES.items():
            with self.subTest(name):
                self.assertEqual(sorted(res[name].get("types") or []), sorted(types), res[name])
                if level:
                    self.assertEqual(res[name].get("level"), level, res[name])

    def test_auto_check_gives_same_conclusions(self):
        full, light = self.run_dirs(False), self.run_dirs(True)
        for name in FIXTURES:
            self.assertEqual(light[name].get("types"), full[name].get("types"), name)

    def test_works_in_posix_sh(self):
        sh = shutil.which("dash") or shutil.which("sh")
        jt = self.reg.get("job_type")
        cmd = jt.module.remote(jt.options({}), self.reg)
        out = subprocess.run([sh, "-c", cmd], cwd=os.path.join(self.dir, "vasp"), capture_output=True, text=True).stdout
        self.assertIn("@@TYPES  vasp", out)


if __name__ == "__main__":
    unittest.main()
