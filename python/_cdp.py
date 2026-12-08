# _cdp.py —— 极简 CDP 客户端（websockets 同步版，不依赖 playwright）
import base64, json, time, urllib.request
from websockets.sync.client import connect

def http_json(port, path):
    with urllib.request.urlopen("http://127.0.0.1:%d%s" % (port, path), timeout=5) as r:
        return json.loads(r.read().decode("utf-8"))

def targets(port=9222):
    return http_json(port, "/json")

def pick_page(port=9222, url_part=None):
    """挑一个 page target；给了 url_part 就按 url 过滤"""
    ts = [t for t in targets(port) if t.get("type") == "page"]
    if url_part:
        hit = [t for t in ts if url_part in (t.get("url") or "")]
        if hit: return hit[0]
    return ts[0] if ts else None

class CDP:
    def __init__(self, ws_url, timeout=30):
        self.ws = connect(ws_url, max_size=64 * 1024 * 1024, open_timeout=timeout)
        self.i = 0

    def send(self, method, **params):
        self.i += 1
        mid = self.i
        self.ws.send(json.dumps({"id": mid, "method": method, "params": params}))
        while True:
            msg = json.loads(self.ws.recv())
            if msg.get("id") == mid:
                if "error" in msg: raise RuntimeError(str(msg["error"]))
                return msg.get("result", {})

    def eval(self, expr, await_promise=False):
        r = self.send("Runtime.evaluate", expression=expr, returnByValue=True, awaitPromise=await_promise)
        if "exceptionDetails" in r.get("result", {}): pass
        return r.get("result", {}).get("value")

    def goto(self, url, wait=3.0):
        self.send("Page.enable")
        self.send("Page.navigate", url=url)
        time.sleep(wait)

    def wait_for(self, js_expr, timeout=30, interval=0.5):
        """轮询直到 js_expr 为真；返回 True/False"""
        end = time.time() + timeout
        while time.time() < end:
            try:
                if self.eval(js_expr): return True
            except Exception: pass
            time.sleep(interval)
        return False

    def shot(self, path):
        d = self.send("Page.captureScreenshot", format="png").get("data")
        if not d: raise RuntimeError("截图失败")
        with open(path, "wb") as f: f.write(base64.b64decode(d))
        return path

    def set_file(self, selector, path):
        doc = self.send("DOM.getDocument", depth=0)["root"]["nodeId"]
        n = self.send("DOM.querySelector", nodeId=doc, selector=selector).get("nodeId")
        if not n: raise RuntimeError("找不到文件输入框：" + selector)
        self.send("DOM.setFileInputFiles", files=[path], nodeId=n)

    def close(self):
        try: self.ws.close()
        except Exception: pass