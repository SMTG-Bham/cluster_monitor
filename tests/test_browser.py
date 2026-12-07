"""
在真的浏览器里点：假集群（demo、demo2）的数据，本机起一个 dashboard，无头 Chrome 通过 DevTools 协议操作页面。
- 顶上的集群 / QoS 筛选：勾选、全选 / 反选 / 清除、点名字只看它，整个页面跟着变（总览卡片、job 数），刷新页面还在；
  QoS 只列勾着的集群的；眼睛 = 写进 config.yaml 的隐藏
- 搜索：放大镜点开、Esc 收起、按 / 打开
- 手机宽度：下拉面板不伸出屏幕
没有 Chrome 或 websocket-client 就跳过。
"""

import threading
import unittest

from tests import cdp, fakecluster
from tests.helpers import load_app

app = load_app()

STATE = """JSON.stringify({
  btn: [...document.querySelectorAll(".dd-btn")].map(b => b.textContent),
  cards: [...document.querySelectorAll("#ovGrid [data-refresh]")].map(b => b.dataset.refresh),
  jobs: lastData.jobs.length, offC: filters.offC, offQ: filters.offQ})"""


@unittest.skipUnless(cdp.available(), "needs google-chrome / chromium and websocket-client")
class BrowserTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from werkzeug.serving import WSGIRequestHandler, make_server

        class Quiet(WSGIRequestHandler):
            def log_request(self, *a, **k):
                pass
        cls._orig = app.run_ssh
        app.run_ssh = fakecluster.FakeSSH()
        app.backend.run_refresh({"kind": "refresh", "label": "", "steps": 2, "only": None, "force": True, "manual": False})
        cls.server = make_server("127.0.0.1", 0, app.app, threaded=True, request_handler=Quiet)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.server.server_port}/"
        cls.page = cdp.Page()

    @classmethod
    def tearDownClass(cls):
        cls.page.close()
        cls.server.shutdown()
        app.run_ssh = cls._orig

    def load(self, w=1400, h=900, scale=1, clear=True):
        p = self.page
        p.size(w, h, scale)
        p.go(self.url)
        p.wait("typeof lastData !== 'undefined' && !!lastData && !!fullData")
        if clear:
            p.js("localStorage.removeItem('hpcdash.filters')")
            p.go(self.url)
            p.wait("typeof lastData !== 'undefined' && !!lastData && !!fullData")
        return p

    def state(self):
        import json
        return json.loads(self.page.js(STATE))

    def test_cluster_filter(self):
        p = self.load()
        s = self.state()
        self.assertEqual(s["cards"], ["demo", "demo2"])
        both = s["jobs"]
        p.click('[data-dd="clusterDD"]')
        p.click('#clusterDD [data-fc="demo"]')                      # 勾掉 demo
        s = self.state()
        self.assertEqual(s["cards"], ["demo2"])
        self.assertEqual(s["jobs"], both // 2)
        p.click('#clusterDD [data-ddact="invert"]')                 # 反选：只剩 demo
        self.assertEqual(self.state()["cards"], ["demo"])
        p.click('#clusterDD [data-ddact="none"]')                   # 清除
        s = self.state()
        self.assertEqual((s["cards"], s["jobs"]), ([], 0))
        p.click('#clusterDD [data-ddact="all"]')                    # 全选
        self.assertEqual(self.state()["cards"], ["demo", "demo2"])
        p.click('#clusterDD [data-pick="cluster"][data-v="demo2"]')  # 点名字：只看它，面板收起
        s = self.state()
        self.assertEqual((s["cards"], s["btn"][0]), (["demo2"], "demo2"))
        self.assertFalse(p.js("document.getElementById('clusterDD').classList.contains('open')"))
        # QoS 只列勾着的集群的
        p.click('[data-dd="qosDD"]')
        self.assertEqual(p.js("[...document.querySelectorAll('#qosDD [data-fq]')].map(e => e.dataset.fq)"), ["demo2|normal"])
        p.click('#qosDD [data-ddact="none"]')
        self.assertEqual(self.state()["jobs"], 0)
        p.click('#qosDD [data-ddact="all"]')
        # 刷新页面，筛选还在
        self.load(clear=False)
        s = self.state()
        self.assertEqual((s["cards"], s["offC"]), (["demo2"], ["demo"]))
        self.assertEqual(p.errors, [])

    def test_eye_hides_in_config(self):
        p = self.load()
        p.click('[data-dd="clusterDD"]')
        p.click('#clusterDD [data-vis-cluster="demo"]')
        p.wait("!document.querySelector('#ovGrid [data-refresh=\"demo\"]')")
        p.wait("fetch('api/jobs').then(r => r.json()).then(d => d.clusters.find(c => c.name === 'demo').visible === false)")
        self.assertTrue(p.js("document.querySelector('#clusterDD [data-fc=\"demo\"]').disabled"))
        p.click('#clusterDD [data-vis-cluster="demo"]')              # 恢复
        p.wait("fetch('api/jobs').then(r => r.json()).then(d => d.clusters.find(c => c.name === 'demo').visible === true)")
        p.wait("!!document.querySelector('#ovGrid [data-refresh=\"demo\"]')")   # 页面重画比接口晚一点
        self.assertEqual(self.state()["cards"], ["demo", "demo2"])

    def test_gold_fills_at_queue_speed(self):
        p = self.load()
        # demo 的 cpu：新交一个 job 前面有 2 个（bob 5000、carol 3000 > 我的 2500 − 排队时长 100）→ 1.6 + log2(3) 秒一轮
        dur = p.js("""(() => { const pie = document.querySelector('#ovGrid [data-pie="demo|cpu"] .gfill');
                     return pie ? getComputedStyle(pie).getPropertyValue('--dur').trim() : null; })()""")
        self.assertEqual(dur, "3.18s")
        self.assertEqual(p.js("getComputedStyle(document.querySelector('.gfill')).animationName"), "goldFill")
        self.assertFalse(p.js("!!document.querySelector('.viz .blink')"))
        # 绿色（我在跑的）按 job 分段，粗细 = 剩余时间：1001 跑了 1h / 48h，几乎满粗（11 × 0.997）
        w = p.js("""(() => { const g = [...document.querySelectorAll('#ovGrid [data-pie="demo|cpu"] circle')]
                       .filter(c => c.getAttribute('stroke') === 'var(--ok)' && c.classList.contains('gshrink'));
                     return g.map(c => parseFloat(getComputedStyle(c).strokeWidth)); })()""")
        self.assertEqual(len(w), 1)
        self.assertAlmostEqual(w[0], 10.97, places=1)
        self.assertEqual(p.js("getComputedStyle(document.querySelector('.gshrink')).animationName"), "greenShrink")
        self.assertEqual(p.errors, [])

    def test_backfill_out_of_reach_note(self):
        p = self.load()
        self.assertEqual(p.js("document.querySelectorAll('.rk-bf').length"), 0)   # sdiag：回填每轮看 120 个，前面只有 2 个
        # 假装回填每轮只看 1 个：demo 的 cpu 里我前面有 2 个 → 说明轮不到
        n = p.js("""(() => { for (const d of [lastData, fullData]) d.clusters.forEach(c => c.sched_stats = {bf_depth: 1, queue_len: 9});
                     renderOverview(); return document.querySelectorAll('.rk-bf').length; })()""")
        self.assertGreaterEqual(n, 1)
        self.assertEqual(p.errors, [])

    def test_search_icon(self):
        p = self.load()
        is_open = "document.getElementById('srch').classList.contains('open')"
        self.assertFalse(p.js(is_open))
        p.click("#searchBtn")
        self.assertTrue(p.js(is_open))
        self.assertEqual(p.js("document.activeElement.id"), "searchBox")
        p.key("Escape", "Escape", 27)
        self.assertFalse(p.js(is_open))
        p.key("/", "Slash", 191)
        self.assertTrue(p.js(is_open))

    def test_phone_panels_stay_on_screen(self):
        p = self.load(412, 800, 2)
        for dd in ("clusterDD", "qosDD"):
            p.click(f'[data-dd="{dd}"]')
            left, right, width = p.js(f"""(() => {{ const r = document.querySelector('#{dd} .dd-panel').getBoundingClientRect();
                return [r.left, r.right, document.documentElement.clientWidth]; }})()""")
            self.assertGreaterEqual(left, 0, dd)
            self.assertLessEqual(right, width, dd)
            p.click("h1")


if __name__ == "__main__":
    unittest.main()
