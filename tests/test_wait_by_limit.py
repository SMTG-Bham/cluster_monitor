"""
waitlog.wait_by_limit：按申请时限分组的实际等待（饼图旁边"过去按时限"那行）。
只在两组以上、每组够多、差别明显时给；排队中 / 没观察到开始的、太久以前的不算。
"""

import unittest
from datetime import datetime, timedelta

from tests.helpers import load_app

load_app()
import waitlog  # noqa: E402

NOW = datetime(2026, 12, 7, 3, 0)


def job(cluster, part, lim_h, wait_h, days_ago=5, censored="0", k=0):
    el = (NOW - timedelta(days=days_ago, hours=k)).strftime("%Y-%m-%dT%H:%M:%S")   # k：第几批（每批隔 1 小时）
    return {"cluster": cluster, "partition": part, "run_partition": part, "time_limit_h": str(lim_h),
            "wait_from_eligible_h": str(wait_h), "eligible": el, "censored": censored}


class WaitByLimitTest(unittest.TestCase):
    def test_short_limit_waits_less(self):
        rows = ([job("sulis", "gpulowpri", 12, w, k=k) for k, w in enumerate((0.1, 0.2, 0.4, 0.5, 3, 0.3, 0.4, 0.2, 0.6, 1.0))]
                + [job("sulis", "gpulowpri", 24, w, k=k) for k, w in enumerate((20, 30, 36, 40, 50, 18, 37, 60, 45, 33, 36))]
                + [job("sulis", "gpulowpri", 24, 0.1, days_ago=200)]          # 太久以前
                + [job("sulis", "gpulowpri", 24, 0.1, censored="1")])         # 没观察到开始
        out = waitlog.wait_by_limit(rows, now=NOW)["sulis"]["gpulowpri"]
        self.assertEqual([(x["limit_h"], x["n"], x["batches"]) for x in out], [(12.0, 10, 10), (24.0, 11, 11)])
        self.assertLess(out[0]["median"], 1)
        self.assertGreater(out[1]["median"], 30)

    def test_nothing_when_similar_or_too_few(self):
        similar = [job("young", "cpu", 12, 5, k=k) for k in range(10)] + [job("young", "cpu", 24, 6, k=k) for k in range(10)]
        few = [job("young", "gpu", 12, 0.1, k=k) for k in range(9)] + [job("young", "gpu", 48, 30, k=k) for k in range(10)]
        # 14 个 job 但只有 4 批（一起交的）：不够
        batchy = ([job("bb", "icelake", 120, 0.0, k=k % 4) for k in range(14)]
                  + [job("bb", "icelake", 24, 10, k=k) for k in range(20)])
        self.assertEqual(waitlog.wait_by_limit(similar + few + batchy, now=NOW), {})


if __name__ == "__main__":
    unittest.main()
