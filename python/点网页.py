# 点网页.py —— 按「名字」点网页按钮（DOM 语义），不靠坐标；点完验地址/内容是否变
# 用法: python 点网页.py --text 投稿 [--exact] [--url 先导航到某页]

import os, sys, json, time

# ==== DPI 感知（2026-11-20 知鱼知乐补）：保证坐标与截图同坐标系 ====
try:
    import ctypes as _dpi_ct
    try:
        _dpi_ct.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        _dpi_ct.windll.user32.SetProcessDPIAware()
except Exception:
    pass
# ==== DPI 结束 ====
# 2026-11-19：两档模式——careful 时点后必须验到 URL/新标签/内容变化，否则算失败（fast 只报警告）
MODE = os.environ.get("SHRE_MODE", "fast")
from websockets.sync.client import connect
BASE = r"D:\嘎嘎大鱼"

LIST_JS = r"""(() => {
  const want = %s;
  const els = [...document.querySelectorAll("a,button,[role=button],div,li,span")];
  return els.filter(e => {
    const t = (e.innerText || e.value || "").trim();
    const r = e.getBoundingClientRect();
    return r.width > 8 && r.height > 8 && t.includes(want) && t.length <= want.length + 6 && r.width * r.height <= 0.25 * innerWidth * innerHeight;
  }).slice(0, 15).map(e => {
    const r = e.getBoundingClientRect();
    return { text: (e.innerText||"").trim().slice(0,24), tag: e.tagName,
             href: e.getAttribute ? (e.getAttribute("href")||"") : "",
             x: Math.round(r.left + r.width/2), y: Math.round(r.top + r.height/2),
             w: Math.round(r.width), h: Math.round(r.height) };
  });
})()"""

FIND_JS = r"""(() => {
  const want = %s, exact = %s;
  const els = [...document.querySelectorAll("a,button,[role=button],div,li,span")];
  const cands = els.filter(e => {
    const t = (e.innerText || e.value || e.getAttribute("aria-label") || "").trim();
    const r = e.getBoundingClientRect();
    if (r.width < 8 || r.height < 8) return false;
    if (t.length > want.length + 6) return false;
    if (r.width * r.height > 0.25 * innerWidth * innerHeight) return false;
    return exact ? t === want : t.includes(want);
  });
  cands.sort((a,b) => a.getBoundingClientRect().width*a.getBoundingClientRect().height - b.getBoundingClientRect().width*b.getBoundingClientRect().height);
  const hit = cands[0];
  if (!hit) return null;
  const r = hit.getBoundingClientRect();
  return { x: Math.round(r.left + r.width/2), y: Math.round(r.top + r.height/2),
           text: (hit.innerText||"").trim().slice(0,30), tag: hit.tagName,
           href: hit.getAttribute ? (hit.getAttribute("href")||"") : "" };
})()"""

def main():
    text = None
    if "--text" in sys.argv: text = sys.argv[sys.argv.index("--text") + 1]
    if not text: print("用法: 点网页.py --text 按钮名"); return 2
    if "--url" in sys.argv:
        import subprocess
        u = sys.argv[sys.argv.index("--url") + 1]
        subprocess.run([sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "导航.py"), u],
                       capture_output=True, timeout=300)
    import urllib.request
    d = json.loads(urllib.request.urlopen("http://127.0.0.1:9222/json", timeout=10).read().decode())
    page = [p for p in d if p.get("type") == "page"][0]
    ws = connect("ws://127.0.0.1:9222/devtools/page/" + page["id"], max_size=None, open_timeout=15, legacy=True)
    st = [0]
    def call(method, params=None):
        st[0] += 1; myid = st[0]
        ws.send(json.dumps({"id": myid, "method": method, "params": params or {}}))
        t0 = time.time()
        while time.time() - t0 < 25:
            m = json.loads(ws.recv())
            if m.get("id") == myid: return m
        return {}
    def js(expr):
        r = call("Runtime.evaluate", {"expression": expr, "returnByValue": True})
        return (r.get("result") or {}).get("result", {}).get("value")
    call("Page.enable")
    if "--list" in sys.argv:
        items = js(LIST_JS % json.dumps(text)) or []
        ws.close()
        print(json.dumps({"ok": True, "count": len(items), "items": items}, ensure_ascii=False)); return 0
    before = js("location.href")
    import urllib.request as _ur
    targets_before = {p.get("id") for p in json.loads(_ur.urlopen("http://127.0.0.1:9222/json", timeout=10).read().decode())}
    pos = js(FIND_JS % (json.dumps(text), "true" if "--exact" in sys.argv else "false"))
    if not pos:
        print(json.dumps({"ok": False, "why": "页面上没有这个文字的按钮：" + text}, ensure_ascii=False)); ws.close(); return 1
    for typ in ("mousePressed", "mouseReleased"):
        call("Input.dispatchMouseEvent", {"type": typ, "x": pos["x"], "y": pos["y"], "button": "left", "clickCount": 1})
    time.sleep(3)
    after = js("location.href")
    ws.close()
    import urllib.request as _ur2
    targets_after = {p.get("id") for p in json.loads(_ur2.urlopen("http://127.0.0.1:9222/json", timeout=10).read().decode())}
    new_tab = len(targets_after - targets_before) > 0
    changed = (before != after) or new_tab
    # 2026-11-19 真分支：careful 下「点了没变化」= 失败；fast 只报 changed=False 仍算点了
    if MODE == "careful" and not changed:
        print(json.dumps({"ok": False, "why": "careful 判失败：点后 URL/标签/内容都没变", "clicked": pos["text"], "tag": pos["tag"], "changed": False}, ensure_ascii=False))
        return 1
    print(json.dumps({"ok": True, "clicked": pos["text"], "tag": pos["tag"], "href": pos["href"][:60], "new_tab": new_tab,
                      "from": before, "to": after, "changed": changed}, ensure_ascii=False))
    return 0

if __name__ == "__main__": sys.exit(main())