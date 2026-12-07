"""
Regenerate the README screenshots (the pie charts on the cluster cards)
======================================================================
docs/img/pies.png (English) and docs/img/pies.zh-CN.png (Chinese). Demo data only: clusterA is the fake cluster of
the tests (tests/fakecluster.py), clusterB is defined below. A throw-away dashboard runs on a free local port with a
temporary config and data folder; nothing connects to a cluster and your config.yaml is not touched.

Not part of the dashboard: needs the server's Python packages, google-chrome / chromium and websocket-client.
    python tools/readme_shots.py [--out docs/img]
"""

import argparse
import base64
import copy
import json
import os
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from tests import cdp, fakecluster as fc  # noqa: E402

CONFIG = """
clusters:
  - name: clusterA
    ssh_host: a-host
  - name: clusterB
    ssh_host: b-host
waitlog: true
wait_model: false
auto_refresh_minutes: 0
history_hours: 48
"""
WIDTH = 1160   # CSS px: three pies per row with the text unwrapped
SCALE = 2

# clusterB: standard (mine green: one job nearly done = thin, one just started = thick; idle within my limit gold;
# one node set aside by Slurm for a higher-priority job and drained nodes red; others blue),
# himem (full, mine queued), debug (mostly idle)
B = copy.deepcopy(fc.SECTIONS)
SQ = "{id}|{p}|{name}|alice|{st}|{el}|{tl}|1|{r}|normal|{sub}|{start}|{c}|N/A|/home/alice/proj/{name}|{pr}|(null)|4000M"
B["SQUEUE"] = [
    SQ.format(id=5001, p="standard", name="scan_01", st="RUNNING", el="21:40:00", tl="1-00:00:00", r="n0101", sub="2026-11-29T11:00:00", start="2026-11-29T12:20:00", c=128, pr=1000),
    SQ.format(id=5002, p="standard", name="scan_02", st="RUNNING", el="1:05:00", tl="1-00:00:00", r="n0102", sub="2026-11-30T08:00:00", start="2026-11-30T08:55:00", c=128, pr=1000),
    SQ.format(id=5003, p="himem", name="big_mem", st="PENDING", el="0:00", tl="2-00:00:00", r="(Resources)", sub="2026-11-30T07:00:00", start="N/A", c=128, pr=1200),
    SQ.format(id=5004, p="himem", name="big_mem2", st="PENDING", el="0:00", tl="2-00:00:00", r="(Priority)", sub="2026-11-30T07:10:00", start="N/A", c=128, pr=1100),
]
B["SACCT"] = [
    "4990|quick_test|COMPLETED|debug|normal|d01|0:20:00|1:00:00|2026-11-30T05:00:00|2026-11-30T05:01:00|2026-11-30T05:21:00|billing=64,cpu=64,mem=250G,node=1|2026-11-30T05:00:00|/home/alice/proj/t|0:0",
    "5001|scan_01|RUNNING|standard|normal|n0101|03:10:00|1-00:00:00|2026-11-30T06:00:00|2026-11-30T06:50:00|Unknown|billing=128,cpu=128,mem=500G,node=1|2026-11-30T06:00:00|/home/alice/proj/scan_01|0:0",
]
B["SACCT_EFF"] = ["4990|20:00:00||64"]
B["LOAD"] = ["   61 normal|standard|RUNNING", "  140 normal|standard|PENDING", "    8 normal|himem|RUNNING",
             "   12 normal|himem|PENDING", "    2 normal|debug|RUNNING"]
B["PART"] = ["standard*|up|1-00:00:00|71/3/6/80|4500/236/384/5120",
             "himem|up|2-00:00:00|8/0/0/8|1024/0/0/1024",
             "debug|up|1:00:00|1/3/0/4|64/192/0/256"]
B["PINFO"] = [
    "PartitionName=standard AllowGroups=ALL AllowAccounts=ALL AllowQos=ALL Default=YES MaxTime=1-00:00:00 State=UP TotalCPUs=5120 TotalNodes=80",
    "PartitionName=himem AllowGroups=ALL AllowAccounts=ALL AllowQos=ALL Default=NO MaxTime=2-00:00:00 State=UP TotalCPUs=1024 TotalNodes=8",
    "PartitionName=debug AllowGroups=ALL AllowAccounts=ALL AllowQos=ALL Default=NO MaxTime=01:00:00 State=UP TotalCPUs=256 TotalNodes=4",
]
# per node: node|partition|gres|gres_used|state|cpus A/I/O/T (the page rebuilds partition counts from these)
B["PGPU"] = ([f"n{i:04d}|standard*|(null)|(null)|alloc|64/0/0/64" for i in range(101, 171)]
             + [f"n{i:04d}|standard*|(null)|(null)|idle|0/64/0/64" for i in range(171, 174)]
             + ["n0174|standard*|(null)|(null)|mix-|20/44/0/64"]
             + [f"n{i:04d}|standard*|(null)|(null)|drain|0/0/64/64" for i in range(175, 181)]
             + [f"h{i:02d}|himem|(null)|(null)|alloc|128/0/0/128" for i in range(1, 9)]
             + ["d01|debug|(null)|(null)|alloc|64/0/0/64"] + [f"d{i:02d}|debug|(null)|(null)|idle|0/64/0/64" for i in range(2, 5)])
B["QOS"] = ["normal|20|50|2-00:00:00|cpu=768"]
B["SPRIO"] = [
    "6001|himem|bob|3000|100|0|2000|100|0|800|0|normal",
    "5003|himem|alice|1200|100|0|300|100|0|700|0|normal",
    "5004|himem|alice|1100|100|0|200|100|0|700|0|normal",
    "6002|himem|carol|900|100|0|100|100|0|700|0|normal",
]
B["PDREASON"] = ["5003|Resources", "5004|Priority", "6001|Priority", "6002|Priority"]
B["BL_NODES"] = ([f"n{i:04d}|standard*|(null)" for i in range(101, 181)] + [f"h{i:02d}|himem|(null)" for i in range(1, 9)]
                 + [f"d{i:02d}|debug|(null)" for i in range(1, 5)])
B["BL_CAPS"] = ["standard*|4500/236/384/5120", "himem|1024/0/0/1024", "debug|64/192/0/256"]
B["BL_JOBS"] = [
    "5001|standard|RUNNING|128|N/A|1-00:00:00|2:20:00|alice|proj",
    "5002|standard|RUNNING|128|N/A|1-00:00:00|22:55:00|alice|proj",
    "7001|standard|RUNNING|4180|N/A|1-00:00:00|9:00:00|bob|projb",
    "7002|standard|PENDING|2048|N/A|1-00:00:00|1-00:00:00|carol|projc",
    "7003|himem|RUNNING|1024|N/A|2-00:00:00|30:00:00|bob|projb",
    "6001|himem|PENDING|256|N/A|2-00:00:00|2-00:00:00|bob|projb",
    "5003|himem|PENDING|128|N/A|2-00:00:00|2-00:00:00|alice|proj",
    "5004|himem|PENDING|128|N/A|2-00:00:00|2-00:00:00|alice|proj",
    "6002|himem|PENDING|128|N/A|2-00:00:00|2-00:00:00|carol|projc",
    "7004|debug|RUNNING|64|N/A|1:00:00|0:40:00|carol|projc",
]


# keep only the card headers and the pies; stop the gold fill where it is full and the green where it shows the time left
ONLY_PIES = """(() => {
  document.getAnimations().forEach(a => { a.pause();
    a.currentTime = a.effect.getComputedTiming().duration * 0.7; });
  document.querySelectorAll('#ovGrid .card').forEach(card => {
    card.querySelectorAll(':scope > .card-foot, :scope > details').forEach(e => e.style.display = 'none');
    const v = card.querySelector(':scope > .viz');
    if (v) [...v.children].forEach(k => { if (!k.classList.contains('pies') && !k.classList.contains('qgroups')) k.style.display = 'none'; });
  });
  const r = document.getElementById('ovGrid').getBoundingClientRect();
  return JSON.stringify({x: r.left, y: r.top + window.scrollY, w: r.width, h: r.height});
})()"""


def fake_ssh():
    a, b = fc.FakeSSH(), fc.FakeSSH(B)
    return lambda host, cmd, timeout: (b if host == "b-host" else a)(host, cmd, timeout)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--out", default=os.path.join(ROOT, "docs", "img"))
    args = ap.parse_args()
    if not cdp.available():
        sys.exit("needs google-chrome / chromium and websocket-client")
    d = tempfile.mkdtemp(prefix="hpcdash-shots-")
    with open(os.path.join(d, "config.yaml"), "w") as f:
        f.write(CONFIG)
    os.environ["HPCDASH_CONFIG"] = os.path.join(d, "config.yaml")
    os.environ["HPCDASH_DATA_DIR"] = d
    import app
    from werkzeug.serving import WSGIRequestHandler, make_server

    class Quiet(WSGIRequestHandler):
        def log_request(self, *a, **k):
            pass
    app.run_ssh = fake_ssh()
    app.backend.run_refresh({"kind": "refresh", "label": "", "steps": 2, "only": None, "force": True, "manual": False})
    srv = make_server("127.0.0.1", 0, app.app, threaded=True, request_handler=Quiet)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_port}/"
    os.makedirs(args.out, exist_ok=True)
    p = cdp.Page()
    try:
        p.size(WIDTH, 1200, SCALE)
        for lang, name in (("en", "pies.png"), ("zh", "pies.zh-CN.png")):
            p.go(url)
            p.js(f"localStorage.setItem('hpcdash.lang', JSON.stringify('{lang}'))")
            p.go(url)
            p.wait("typeof lastData !== 'undefined' && !!lastData && !!fullData")
            time.sleep(1)
            box = json.loads(p.js(ONLY_PIES))
            r = p.cmd("Page.captureScreenshot", format="png", captureBeyondViewport=True,
                      clip={"x": box["x"] - 8, "y": box["y"] - 4, "width": box["w"] + 16, "height": box["h"] + 12, "scale": 1})
            path = os.path.join(args.out, name)
            with open(path, "wb") as f:
                f.write(base64.b64decode(r["data"]))
            print("wrote", os.path.relpath(path, ROOT))
        if p.errors:
            print("JavaScript errors on the page:", p.errors)
    finally:
        p.close()
        srv.shutdown()


if __name__ == "__main__":
    main()
