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
        w = p.js("""(() => { const g = [...document.querySelectorAll('#ovGrid [data-pie="demo|cpu"] .gshrink')];
                     return g.map(c => parseFloat(getComputedStyle(c).getPropertyValue('--w1'))); })()""")
        self.assertEqual(len(w), 1)
        self.assertAlmostEqual(w[0], 10.97, places=1)   # 径向：动画从满粗缩到这个粗细
        self.assertEqual(p.js("getComputedStyle(document.querySelector('.gshrink')).animationName"), "greenShrink")
        self.assertEqual(p.errors, [])

    def test_queue_order_line(self):
        p = self.load()
        p.js("localStorage.setItem('hpcdash.lang', JSON.stringify('en'))")
        p.go(self.url)
        p.wait("typeof lastData !== 'undefined' && !!lastData && !!fullData")
        # 卡片底部只写排位：demo 里 fairshare 比我高的 2 个人（bob、carol），我排第 3 / 3
        foot = p.js("document.querySelector('#ovGrid .card-foot').textContent")
        self.assertIn("fairshare rank 3 / 3", foot)
        self.assertNotIn("queue order", foot)
        # 点 ? 展开：原始值表格、排队计算（别人排队的 job 之间主要差在 fairshare）
        p.click('#ovGrid [data-fs-toggle="demo"]')
        more = p.js("document.querySelector('#ovGrid .card-foot .fs-more').textContent")
        self.assertIn("queue order: fairshare only", more)
        self.assertIn("LevelFS", more)
        self.assertEqual(p.errors, [])

    def test_quota_ring_without_node_info(self):
        p = self.load()
        p.js("localStorage.setItem('hpcdash.lang', JSON.stringify('en'))")
        p.go(self.url)
        p.wait("typeof lastData !== 'undefined' && !!lastData && !!fullData")
        # 假装 demo2 看不到节点（像 bluebear 不让用 sinfo）：cpu 分区画额度圆环（QoS normal 每人 cpu=512）
        sub = p.js("""(() => { for (const d of [lastData, fullData]) for (const c of d.clusters) if (c.name === 'demo2')
                         for (const x of Object.values(c.overview.partitions)) { delete x.cpus; delete x.nodes; delete x.gpus; }
                       renderOverview();
                       return [...document.querySelectorAll('[data-pie="demo2|cpu"] svg text')].map(e => e.textContent); })()""")
        self.assertIn("quota", sub)
        self.assertEqual(p.errors, [])

    def test_total_ring_when_only_totals_known(self):
        p = self.load()
        p.js("localStorage.setItem('hpcdash.lang', JSON.stringify('en'))")
        p.go(self.url)
        p.wait("typeof lastData !== 'undefined' && !!lastData && !!fullData")
        # 像 bluebear：没有 sinfo，只有 scontrol 的总数 → 我占多少（64 / 768 = 8%），其余"不知道"
        txt = p.js("""(() => { for (const d of [lastData, fullData]) for (const c of d.clusters) if (c.name === 'demo2')
                         for (const x of Object.values(c.overview.partitions)) { x.cpus = {total: 768}; delete x.nodes; delete x.gpus; }
                       renderOverview();
                       const pie = document.querySelector('[data-pie="demo2|cpu"]');
                       return [[...pie.querySelectorAll('svg text')].map(e => e.textContent),
                               pie.querySelectorAll('circle[stroke="var(--c-unknown)"]').length]; })()""")
        self.assertEqual(txt, [["8%", "mine"], 1])
        # 同一个 QoS（normal，cpu=512）的额度被 gpu 分区里在跑的 job（8 核）占着：cpu 这圈里 8 核标红
        red = p.js("document.querySelectorAll('[data-pie=\"demo2|cpu\"] circle[stroke=\"var(--bad)\"]').length")
        self.assertEqual(red, 1)
        # 额度里还能再要的：512 − 在跑 72 − 排队 64 = 376 核（金色）
        gold = p.js("""(() => { const c = document.querySelector('[data-pie="demo2|cpu"] circle[stroke="var(--gold)"]');
                       return c ? c.dataset.tip.split('\\n')[0] : null; })()""")
        self.assertIn("376 / 768", gold)
        self.assertEqual(p.errors, [])

    def test_pies_grouped_by_qos(self):
        p = self.load()
        # demo：QoS normal 有每人上限（cpu=512）→ 一个 QoS 标题，额度写在标题里，两个分区的圆环在它下面
        heads = p.js("[...document.querySelectorAll('#ovGrid .card')][0].querySelectorAll('.qg-h').length")
        self.assertEqual(heads, 1)
        self.assertEqual(p.js("document.querySelector('.qg-h b').textContent"), "normal")
        self.assertEqual(p.js("[...document.querySelectorAll('#ovGrid .card')][0].querySelectorAll('.qgroup .pie').length"), 2)
        self.assertEqual(p.errors, [])

    def test_qos_filter_has_a_chip(self):
        p = self.load()
        all_jobs = p.js("lastData.jobs.length")
        # 点 QoS 组的标题 = Jobs 只看这个 QoS（和表格里点 QoS 行一样），"Jobs"旁边出现能取消的标签
        p.click('#ovGrid .qg-h[data-qos="demo|normal"]')
        self.assertEqual(p.js("filters.qos"), "demo|normal")
        self.assertTrue(p.js("document.getElementById('qosChip').style.display !== 'none'"))
        self.assertTrue(p.js("[...document.querySelectorAll('#ganttWrap text.lab')].every(e => e.textContent.startsWith('demo ·'))"))
        p.click("#qosChip")
        self.assertEqual(p.js("filters.qos"), "")
        self.assertEqual(p.js("document.getElementById('qosChip').style.display"), "none")
        self.assertEqual(p.js("lastData.jobs.length"), all_jobs)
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
