"""
测试用：开一个无头 Chrome，通过 DevTools 协议（websocket）点按钮、按键、读页面里的值。
需要 google-chrome / chromium 和 websocket-client（pip install websocket-client）；没有就 available() 返回 False，测试跳过。
"""

import json
import shutil
import socket
import subprocess
import tempfile
import time
import urllib.request

try:
    import websocket  # websocket-client
except ImportError:
    websocket = None

CHROME = next((shutil.which(n) for n in ("google-chrome", "chromium", "chromium-browser") if shutil.which(n)), None)


def available():
    return CHROME is not None and websocket is not None


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Page:
    def __init__(self):
        self.profile = tempfile.mkdtemp(prefix="hpcdash-chrome-")
        port = free_port()
        self.proc = subprocess.Popen([CHROME, "--headless=new", "--disable-gpu", "--no-first-run", "--hide-scrollbars",
                                      f"--remote-debugging-port={port}", f"--user-data-dir={self.profile}", "about:blank"],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        tabs = None
        for _ in range(100):
            try:
                tabs = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=1))
                break
            except Exception:
                time.sleep(0.1)
        if not tabs:
            self.close()
            raise RuntimeError("headless Chrome did not start")
        self.ws = websocket.create_connection([t for t in tabs if t["type"] == "page"][0]["webSocketDebuggerUrl"], timeout=30)
        self.n = 0
        self.errors = []   # 页面里的 JavaScript 异常
        self.cmd("Runtime.enable")

    def cmd(self, method, **params):
        self.n += 1
        self.ws.send(json.dumps({"id": self.n, "method": method, "params": params}))
        while True:
            r = json.loads(self.ws.recv())
            if r.get("method") == "Runtime.exceptionThrown":
                d = r["params"]["exceptionDetails"]
                self.errors.append(d.get("exception", {}).get("description") or d.get("text"))
            if r.get("id") == self.n:
                if "error" in r:
                    raise RuntimeError(f"{method}: {r['error']}")
                return r.get("result", {})

    def js(self, expr):
        r = self.cmd("Runtime.evaluate", expression=expr, returnByValue=True, awaitPromise=True)
        if "exceptionDetails" in r:
            raise RuntimeError(r["exceptionDetails"].get("exception", {}).get("description", expr))
        return r["result"].get("value")

    def wait(self, expr, timeout=10):
        """等到页面里 expr 为真，返回它的值"""
        end = time.time() + timeout
        while time.time() < end:
            v = self.js(expr)
            if v:
                return v
            time.sleep(0.1)
        raise AssertionError(f"timed out waiting for: {expr}")

    def size(self, w, h, scale=1):
        self.cmd("Emulation.setDeviceMetricsOverride", width=w, height=h, deviceScaleFactor=scale, mobile=w < 700)

    def go(self, url):
        self.cmd("Page.enable")
        self.cmd("Page.navigate", url=url)

    def click(self, selector, index=0):
        """真的鼠标点击（按下 + 松开）在元素中间"""
        pos = self.js(f"""(() => {{ const e = document.querySelectorAll({json.dumps(selector)})[{index}];
            if (!e) return null; e.scrollIntoView({{block: "nearest"}}); const b = e.getBoundingClientRect();
            return [b.x + b.width / 2, b.y + b.height / 2]; }})()""")
        if not pos:
            raise AssertionError(f"no element {selector}[{index}]")
        for t in ("mousePressed", "mouseReleased"):
            self.cmd("Input.dispatchMouseEvent", type=t, x=pos[0], y=pos[1], button="left", clickCount=1)
        time.sleep(0.15)

    def key(self, key, code, vk):
        for t in ("keyDown", "keyUp"):
            self.cmd("Input.dispatchKeyEvent", type=t, key=key, code=code, windowsVirtualKeyCode=vk,
                     text=key if t == "keyDown" and len(key) == 1 else "")
        time.sleep(0.15)

    def close(self):
        try:
            self.proc.kill()
            self.proc.wait(5)
        except Exception:
            pass
        shutil.rmtree(self.profile, ignore_errors=True)
