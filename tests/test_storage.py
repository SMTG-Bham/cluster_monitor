"""SQLite 存储：基本操作、加列、和 CSV 模式结果一致、第一次导入、导出、备份里没有正在写的数据库"""

import csv
import os
import shutil
import tarfile
import tempfile
import unittest
from datetime import datetime

from tests.helpers import ROOT  # noqa: F401

import storage  # noqa: E402
import waitlog  # noqa: E402


@unittest.skipUnless(storage.available(), "no sqlite3")
class StoreTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.s = storage.Store(os.path.join(self.d, "t.sqlite"))

    def tearDown(self):
        self.s.close()
        shutil.rmtree(self.d, ignore_errors=True)

    def test_upsert_select_and_new_columns(self):
        self.s.table("jobs", ["c", "id", "v"], key=("c", "id"))
        self.s.upsert("jobs", [{"c": "a", "id": "1", "v": 1}, {"c": "a", "id": "2", "v": None}])
        self.s.upsert("jobs", [{"c": "a", "id": "1", "v": "x"}])
        rows = {r["id"]: r for r in self.s.select("jobs")}
        self.assertEqual(rows["1"]["v"], "x")
        self.assertEqual(rows["2"]["v"], "")              # 空值和 CSV 一样是 ""
        self.s.table("jobs", ["c", "id", "v", "new"], key=("c", "id"))   # 加列
        self.assertEqual(self.s.select("jobs")[0]["new"], "")

    def test_kv_with_odd_keys(self):
        self.s.kv_write({"a\tb\x1fc": "1", "plain": "2"})
        self.s.kv_write({"plain": "3"}, delete=["a\tb\x1fc"])
        self.assertEqual(self.s.kv_all(), {"plain": "3"})

    def test_backup_copy(self):
        self.s.table("t", ["x"])
        self.s.append("t", [{"x": "1"}])
        dest = os.path.join(self.d, "copy.sqlite")
        self.s.backup(dest)
        copy = storage.Store(dest)
        self.assertEqual(copy.count("t"), 1)
        copy.close()


def fake_result(cluster, jobs):
    return {"name": cluster, "ok": True, "jobs": jobs, "qos": [{"name": "normal", "all_running": 3, "all_pending": 4,
                                                               "mine_running": 1, "mine_pending": 1}]}


JOBS = {
    "1": {"id": "1", "state": "PENDING", "reason": "(Priority)", "partition": "cpu", "qos": "normal", "cpus": 4,
          "submit": "2026-11-30T09:00:00", "eligible": "2026-11-30T09:00:00", "req_tres": "cpu=4,mem=8G,node=1", "live": True},
    "2": {"id": "2", "state": "COMPLETED", "partition": "cpu", "qos": "normal", "cpus": 8, "nodelist": "n1",
          "submit": "2026-11-29T09:00:00", "start": "2026-11-29T10:00:00", "end": "2026-11-29T12:00:00",
          "cpu_eff": 0.9, "max_rss_mb": 100, "mem_req_mb": 8000, "live": False},
}


@unittest.skipUnless(storage.available(), "no sqlite3")
class WaitLogTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()

    def open(self, d, sqlite):
        wl = waitlog.WaitLog(d, sqlite=sqlite)
        self.addCleanup(wl.close)
        return wl

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def fill(self, wl):
        wl.update(fake_result("demo", JOBS), now=datetime(2026, 11, 30, 10))
        wl.update(fake_result("demo", JOBS), now=datetime(2026, 11, 30, 11))

    def test_sqlite_and_files_give_the_same_answers(self):
        a = self.open(os.path.join(self.d, "files"), False)
        b = self.open(os.path.join(self.d, "db"), True)
        for wl in (a, b):
            self.fill(wl)
        now = datetime(2026, 11, 30, 12)
        self.assertEqual(a.history(now=now), b.history(now=now))
        self.assertEqual(a.trends(7, now=now), b.trends(7, now=now))
        self.assertEqual(len(a.snapshot_rows("qos")), len(b.snapshot_rows("qos")))
        # 重新打开（重启）后还在，cpu_eff 记下来了
        b2 = self.open(os.path.join(self.d, "db"), True)
        self.assertEqual(b2.rows[("demo", "2")]["cpu_eff"], "0.9")
        self.assertEqual(b2.rows[("demo", "1")]["seen_pending"], "1")

    def test_import_csv_once_and_export(self):
        d = os.path.join(self.d, "wl")
        self.fill(self.open(d, False))              # 先有 CSV（老版本的数据）
        b = self.open(d, True)                       # 第一次用 SQLite：导入
        self.assertEqual(len(b.rows), 2)
        self.assertEqual(b.store.count("qos_snapshots"), 2)
        b.update(fake_result("demo", JOBS), now=datetime(2026, 11, 30, 12))
        b3 = self.open(d, True)                      # 再开不会重复导入
        self.assertEqual(b3.store.count("qos_snapshots"), 3)
        out = b3.export_csv(os.path.join(self.d, "export"))
        with open(out[0]) as f:
            self.assertEqual(len(list(csv.DictReader(f))), 2)
        path, _ = waitlog.make_backup(d, os.path.join(self.d, "bk"), keep=2)
        names = tarfile.open(path).getnames()
        self.assertFalse([n for n in names if ".sqlite" in n], names)   # 正在写的数据库不打包


if __name__ == "__main__":
    unittest.main()
