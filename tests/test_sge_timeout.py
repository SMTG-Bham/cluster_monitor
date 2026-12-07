"""
SGE：跑到时限（h_rt）被杀的 job 要记成 TIMEOUT，不是 CANCELLED。
SGE 记的 ru_wallclock 常比 h_rt 少一两分钟（h_rt=86400 记成 86290），以前只留 5 秒余量，被当成了"被杀 = 取消"。
已经存进 waitlog 的旧记录（只限 SGE 集群）在启动时改过来。
"""

import os
import sqlite3
import tempfile
import unittest

from tests.helpers import load_app

load_app()
import waitlog  # noqa: E402
from schedulers import sge  # noqa: E402


def rec(wall, exit_status=137, failed=100, start="1760968596"):
    return {"start_time": start, "exit_status": str(exit_status), "failed": str(failed), "ru_wallclock": str(wall)}


class SgeTimeoutTest(unittest.TestCase):
    def test_killed_near_h_rt_is_timeout(self):
        self.assertEqual(sge.acct_state(rec(86290), 86400), "TIMEOUT")    # 差 110 秒
        self.assertEqual(sge.acct_state(rec(40000), 86400), "CANCELLED")  # 半路 qdel
        self.assertEqual(sge.acct_state(rec(86290, 0, 0), 86400), "COMPLETED")
        self.assertEqual(sge.acct_state(rec(0, start="0"), 86400), "CANCELLED")  # 没开始

    def test_stored_rows_fixed_on_load(self):
        d = tempfile.mkdtemp(prefix="hpcdash-wl-")
        w = waitlog.WaitLog(d)
        rows = [
            {"cluster": "old", "jobid": "1", "state": "CANCELLED", "start": "2026-10-20T14:56:36", "end": "2026-10-21T14:54:46", "time_limit_h": "24.0"},
            {"cluster": "old", "jobid": "2", "state": "CANCELLED", "start": "2026-10-20T14:56:36", "end": "2026-10-20T20:00:00", "time_limit_h": "24.0"},
            {"cluster": "old", "jobid": "3", "state": "CANCELLED", "start": "", "end": "2026-10-20T20:00:00", "time_limit_h": "24.0"},
        ]
        rows.append({"cluster": "slurmy", "jobid": "4", "state": "CANCELLED", "start": "2026-10-20T14:56:36", "end": "2026-10-21T14:56:00", "time_limit_h": "24.0"})
        w.store.upsert("jobs", rows)
        w2 = waitlog.WaitLog(d)
        self.assertEqual(w2.fix_sge_timeouts({"old"}), 1)
        self.assertEqual([w2.rows[("old", k)]["state"] for k in "123"], ["TIMEOUT", "CANCELLED", "CANCELLED"])
        self.assertEqual(w2.rows[("slurmy", "4")]["state"], "CANCELLED")   # 不是 SGE 的不动（Slurm 说取消就是取消）
        db = sqlite3.connect(os.path.join(d, waitlog.DB_NAME))   # 也写回了 SQLite
        self.assertEqual(db.execute("select state from jobs where jobid='1'").fetchone()[0], "TIMEOUT")
        self.assertEqual(waitlog.WaitLog(d).fix_sge_timeouts({"old"}), 0)   # 再跑一次没有要改的


if __name__ == "__main__":
    unittest.main()
