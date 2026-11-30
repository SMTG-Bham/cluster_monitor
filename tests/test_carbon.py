"""碳足迹插件：公式按手算核对；超线程；有后续 job 的 TIMEOUT 不算白费；内存写法"""

import importlib.util
import os
import unittest
from datetime import datetime

from tests.helpers import ROOT

spec = importlib.util.spec_from_file_location("carbon_plugin", os.path.join(ROOT, "plugins", "carbon", "__init__.py"))
carbon = importlib.util.module_from_spec(spec)
spec.loader.exec_module(carbon)

DEFAULTS = {k: v["default"] for k, v in carbon.MANIFEST["settings"].items()}


def job(**kw):
    row = {"cluster": "c", "jobid": "1", "name": "j", "cpus": "10", "gpus": "0", "gpu_type": "", "mem": "100G", "nodes": "1",
           "start": "2026-11-01T00:00:00", "end": "2026-11-01T10:00:00", "state": "COMPLETED", "run_partition": "cpu",
           "dependency": ""}
    row.update(kw)
    return row


def report(rows, jobs=(), **opts):
    o = dict(DEFAULTS, **opts)
    return carbon.report({"history": rows, "jobs": list(jobs), "days": None, "options": o, "now": datetime(2026, 11, 30)})


class FormulaTest(unittest.TestCase):
    def test_hand_computed(self):
        # 10 h × (10 核 × 5 W + 100 GB × 0.5 W) × PUE 2 / 1000 = 2 kWh；× 100 g/kWh = 200 g
        r = report([job()], core_watts=5, mem_watts_per_gb=0.5, pue=2, carbon_intensity=100)
        row = r["tables"][0]["rows"][0]
        self.assertEqual(row[0], "c")
        self.assertAlmostEqual(row[4], 2.0)        # kWh
        self.assertAlmostEqual(row[5], 0.2)        # kgCO2e

    def test_measured_cpu_usage_and_smt(self):
        # sacct 实测使用率 0.25；每核 2 线程：在忙的物理核 = min(10/2, 10×0.25) = 2.5
        rows = [job(mem="0")]
        recent = [{"cluster": "c", "id": "1", "cpu_eff": 0.25}]
        r = report(rows, recent, core_watts=4, pue=1, carbon_intensity=1000, threads_per_core_by="c=2")
        self.assertAlmostEqual(r["tables"][0]["rows"][0][4], 10 * 2.5 * 4 / 1000)
        # 没有实测：按 cpu_usage_default（1）→ 物理核 5
        r = report(rows, core_watts=4, pue=1, carbon_intensity=1000, threads_per_core_by="c=2")
        self.assertAlmostEqual(r["tables"][0]["rows"][0][4], 10 * 5 * 4 / 1000)

    def test_gpu_table_and_overrides(self):
        self.assertEqual(carbon.gpu_watts([], "s", "ampere_a100", 250), 250)
        self.assertEqual(carbon.gpu_watts([], "b", "a100_80", 250), 300)
        self.assertEqual(carbon.gpu_watts([], "s", "lovelace_l40", 250), 300)
        self.assertEqual(carbon.gpu_watts(carbon.pairs("a100=400"), "s", "ampere_a100", 250), 400)
        self.assertEqual(carbon.gpu_watts(carbon.pairs("young/*=123"), "young", "", 250), 123)
        self.assertEqual(carbon.gpu_watts([], "x", "mystery", 222), 222)

    def test_per_cluster_rules(self):
        rules = carbon.pairs("bluebear/icelake*=6.94, sulis=3.52")
        self.assertEqual(carbon.match_cluster(rules, "bluebear", "icelake-shared"), 6.94)
        self.assertEqual(carbon.match_cluster(rules, "sulis", "compute"), 3.52)
        self.assertIsNone(carbon.match_cluster(rules, "bluebear", "sapphire-shared"))

    def test_mem_units(self):
        self.assertEqual(carbon.mem_gb("480G", 1, 1), 480)
        self.assertEqual(carbon.mem_gb("4000M", 1, 1), 4)
        self.assertEqual(carbon.mem_gb("4000Mc", 10, 1), 40)
        self.assertEqual(carbon.mem_gb("16Gn", 1, 2), 32)
        self.assertEqual(carbon.mem_gb("", 1, 1), 0)


class WasteTest(unittest.TestCase):
    def test_timeout_continued_is_not_wasted(self):
        rows = [job(jobid="10", state="TIMEOUT"), job(jobid="11", state="PENDING", start="", end="", dependency="afterany:10(unfulfilled)"),
                job(jobid="20", state="TIMEOUT"), job(jobid="30", state="FAILED")]
        r = report(rows, core_watts=10, pue=1, carbon_intensity=1000, mem_watts_per_gb=0)
        per_job = 10 * 10 * 10 / 1000 * 1000  # 1000 g
        by = {row[1]: row for row in r["tables"][2]["rows"]}
        self.assertEqual(by["10"][3]["en"], "TIMEOUT (continued)")
        self.assertEqual(r["tables"][0]["rows"][0][6], round(2 * per_job / 1000, 2))  # 20 和 30 白费
        self.assertIn("67%", r["cards"][3]["value"])

    def test_not_started_jobs_ignored_and_days_filter(self):
        rows = [job(jobid="1"), job(jobid="2", start="", state="CANCELLED"), job(jobid="3", end="2026-01-01T00:00:00", start="2025-12-31T00:00:00")]
        o = dict(DEFAULTS)
        r = carbon.report({"history": rows, "jobs": [], "days": 60, "options": o, "now": datetime(2026, 11, 30)})
        self.assertEqual(r["cards"][2]["value"], "1")

    def test_dependency_ids(self):
        f = carbon.DEP_ID.findall
        self.assertEqual(f("afterany:12345(unfulfilled)"), ["12345"])
        self.assertEqual(f("afterok:1:2,afterany:3_4"), ["1", "2", "3_4"])
        self.assertEqual(f("afterany:208394_*"), ["208394"])
        self.assertEqual(f("hold_jid 2338848"), ["2338848"])
        self.assertEqual(f("singleton"), [])


if __name__ == "__main__":
    unittest.main()
