"""
整体测试：假集群（tests/fakecluster.py）走一遍真的刷新流程（并行、解析、积压、排位、最坏估计、waitlog、缓存），
再查网页接口（8787）和 agent 接口（8786）。不连集群，配置和数据在临时目录。
"""

import gzip
import json
import time
import unittest

from tests import fakecluster
from tests.helpers import load_app

app = load_app()


def refresh_all(backend):
    task = {"kind": "refresh", "label": "", "steps": 2, "only": None, "force": True, "manual": False}
    backend.run_refresh(task)


class RefreshTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fake = fakecluster.FakeSSH()
        cls._orig = app.run_ssh
        app.run_ssh = cls.fake
        refresh_all(app.backend)
        cls.client = app.app.test_client()
        cls.text = app.text_app.test_client()

    @classmethod
    def tearDownClass(cls):
        app.run_ssh = cls._orig

    def state(self):
        return app.backend.get_state()

    def test_both_clusters_refreshed_once_each(self):
        hosts = sorted(h for h, _ in self.fake.calls if "SQUEUE" in _)
        self.assertEqual(hosts, ["demo-host", "demo2-host"])  # 每个集群一次 ssh
        for c in self.state()["clusters"]:
            self.assertTrue(c["ok"], c.get("error"))

    def test_jobs_parsed(self):
        jobs = {(j["cluster"], j["id"]): j for j in self.state()["jobs"]}
        self.assertEqual(jobs[("demo", "1001")]["state"], "RUNNING")
        self.assertEqual(jobs[("demo", "1002")]["state"], "PENDING")
        self.assertTrue(jobs[("demo", "1003")]["dep_wait"])        # 等依赖
        self.assertTrue(jobs[("demo", "1004")]["held"])            # 被 hold
        self.assertEqual(jobs[("demo", "990")]["state"], "COMPLETED")
        self.assertAlmostEqual(jobs[("demo", "990")]["cpu_eff"], 0.5, places=2)  # 320 h / (10 h × 64)

    def test_rank_and_worst_case(self):
        fs = app.backend.results["demo"]["fairshare"]
        mine = app.backend.results["demo"]["jobs"]["1002"]["prio"]["parts"]["cpu"]  # 每个 job 的排位放在 job 的 prio 里
        self.assertEqual(mine["ahead"], 2)       # bob 5000、carol 3000 在我（2500）前面
        self.assertEqual(mine["competing"], 3)
        wh = fs["partitions"]["cpu"]["worst_h"]
        self.assertEqual(len(wh), 4)            # 3 个别人 + 1
        self.assertEqual(wh, sorted(wh))        # 越往后越晚
        self.assertGreater(wh[2], 0)
        self.assertNotIn("order", fs)           # 内部用的排序表不发给网页

    def test_waitlog_and_sqlite(self):
        wl = app.backend.waitlog
        self.assertIsNotNone(wl.store)
        self.assertIn(("demo", "1001"), wl.rows)
        rows = wl.store.select("jobs", "WHERE cluster = ? AND jobid = ?", ("demo", "990"))
        self.assertEqual(rows[0]["cpu_eff"], "0.5")
        self.assertGreater(wl.store.count("qos_snapshots"), 0)

    def test_api_jobs_slim_gzip_etag(self):
        r = self.client.get("/api/jobs", headers={"Accept-Encoding": "gzip"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers.get("Content-Encoding"), "gzip")
        data = json.loads(gzip.decompress(r.data))
        self.assertIn("reports", data)
        for v in data["inspect"].values():   # 只有轻量字段
            self.assertLessEqual(set(v), set(app.INSPECT_SLIM))
        etag = r.headers["ETag"]
        r2 = self.client.get("/api/jobs", headers={"If-None-Match": etag})
        self.assertEqual(r2.status_code, 304)

    def test_inspect_detail(self):
        b = app.backend
        dk = app.dir_key("demo", "/home/alice/proj/a")
        b.inspect_dirs[dk] = {"dir": "/home/alice/proj/a", "exists": True, "ls": [{"name": "INCAR", "size": 1, "mtime": "x"}],
                              "files": [], "count": 1, "size_kb": 4, "at": "2026-11-30T10:00:00",
                              "health": {"level": "ok", "types": ["vasp"], "notes": []}}
        slim = self.client.get("/api/jobs").get_json()["inspect"]["demo:1001"]
        self.assertNotIn("ls", slim)
        self.assertEqual(slim["health"]["level"], "ok")
        full = self.client.post("/api/inspect_detail", json={"keys": ["demo:1001", "demo:nope"]}).get_json()
        self.assertEqual(list(full), ["demo:1001"])
        self.assertEqual(full["demo:1001"]["ls"][0]["name"], "INCAR")
        self.assertIn("1003", full["demo:1001"]["shared"])  # 同目录的别的 job

    def test_agent_api_conventions(self):
        for path in ("/status", "/jobs", "/attention", "/plugins", "/report"):
            lines = self.text.get(path).get_data(as_text=True).splitlines()
            self.assertTrue(lines[0].startswith("# " + path.strip("/").split("?")[0]), (path, lines[0]))
            self.assertIn("demo=ok(age", lines[0])
            self.assertTrue(lines[1].startswith("#"), path)
            cols = lines[1][1:].split("\t")
            for row in lines[2:]:
                if not row.startswith("#"):
                    self.assertEqual(len(row.split("\t")), len(cols), (path, row))

    def test_history_csv_export(self):
        import csv
        import io
        r = self.client.get("/api/history.csv?days=&cluster=demo")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.mimetype.startswith("text/csv"))
        self.assertIn("attachment", r.headers["Content-Disposition"])
        rows = list(csv.DictReader(io.StringIO(r.get_data(as_text=True).lstrip("\ufeff"))))
        self.assertTrue(rows)
        self.assertEqual({x["cluster"] for x in rows}, {"demo"})          # 按集群筛选
        self.assertIn("wait_from_eligible_h", rows[0])                    # waitlog 的全部列
        allr = list(csv.DictReader(io.StringIO(self.client.get("/api/history.csv").get_data(as_text=True).lstrip("\ufeff"))))
        self.assertEqual({x["cluster"] for x in allr}, {"demo", "demo2"})

    def test_carbon_report(self):
        rep = self.client.get("/api/report/carbon").get_json()
        self.assertTrue(rep["ok"])
        self.assertEqual([c for c in rep["tables"][0]["rows"] if c[0] == "demo"][0][1], 2)  # 990 和 991 跑完了
        txt = self.text.get("/report?plugin=carbon").get_data(as_text=True)
        self.assertIn("kgCO2e", txt.splitlines()[1])

    def test_cache_persists_in_sqlite(self):
        b = app.backend
        b.save_cache()
        kv = b.cache_store.kv_all()
        self.assertIn(app.cache_key("last_good", "demo"), kv)
        # 新的 Backend 从同一个数据目录读回来（相当于重启）
        b2 = app.Backend(app.config)
        self.assertEqual(sorted(b2.last_good), sorted(b.last_good))
        self.assertEqual(set(b2.last_good["demo"]["jobs"]), set(b.last_good["demo"]["jobs"]))

    def test_one_cluster_failing_does_not_stop_others(self):
        fake = fakecluster.FakeSSH(fail_hosts={"demo-host"})
        app.run_ssh = fake
        try:
            refresh_all(app.backend)
        finally:
            app.run_ssh = self.fake
        res = app.backend.results
        self.assertFalse(res["demo"]["ok"])
        self.assertTrue(res["demo"]["stale_since"])   # 显示上一次的数据，标成旧的
        self.assertTrue(res["demo2"]["ok"])
        refresh_all(app.backend)                       # 恢复
        self.assertTrue(app.backend.results["demo"]["ok"])


class IconsTest(unittest.TestCase):
    """页面和 PWA 清单里引用的图标都在，尺寸和写的一样（PNG 头里的宽高）"""

    def size(self, client, src):
        r = client.get("/" + src)
        self.assertEqual(r.status_code, 200, src)
        self.assertEqual(r.data[:8], b"\x89PNG\r\n\x1a\n", src)
        return f"{int.from_bytes(r.data[16:20], 'big')}x{int.from_bytes(r.data[20:24], 'big')}"

    def test_icons_exist_with_declared_sizes(self):
        import re
        client = app.app.test_client()
        html = client.get("/").get_data(as_text=True)
        links = re.findall(r'<link rel="icon" href="([^"]+)" sizes="([^"]+)"', html)
        self.assertGreaterEqual(len(links), 3)
        for src, sizes in links:
            self.assertEqual(self.size(client, src), sizes)
        for icon in client.get("/manifest.webmanifest").get_json()["icons"]:
            self.assertEqual(self.size(client, icon["src"]), icon["sizes"])
        logo = re.search(r'<h1><img src="([^"]+)"', html).group(1)  # 左上角的 logo
        self.size(client, logo)


class ParallelTest(unittest.TestCase):
    def test_clusters_run_at_the_same_time(self):
        slow = fakecluster.FakeSSH()

        def delayed(host, cmd, timeout):
            if "SQUEUE" in cmd:
                time.sleep(0.5)
            return slow(host, cmd, timeout)
        orig, app.run_ssh = app.run_ssh, delayed
        try:
            t = time.time()
            refresh_all(app.backend)
            took = time.time() - t
        finally:
            app.run_ssh = orig
        self.assertLess(took, 0.95, "two clusters with 0.5 s ssh each should overlap")


if __name__ == "__main__":
    unittest.main()
