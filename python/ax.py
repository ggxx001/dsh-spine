# -*- coding: utf-8 -*-
"""ax.py —— 用 CDP 的 Accessiblity 树认名字、用 Input 点（DSH/Electron/Chromium 专用）
用法：
  python ax.py status
  python ax.py find --name 对话 [--role tab] [--port 9222]
  python ax.py click --name 对话 [--role tab] [--port 9222] [--dry]
坐标说明：CDP 里的坐标是页面 CSS 像素，点击用 Input.dispatchMouseEvent 直接投递给页面，
不换算屏幕物理像素、不移动真实鼠标。
"""
import argparse, json, os, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _cdp

def port_of(a):
    return int(a.port or os.environ.get("SPINE_AX_PORT") or 9222)

def node_rect(c, node):
    bid = node.get("backendDOMNodeId")
    if not bid: return None
    try:
        m = c.send("DOM.getBoxModel", backendNodeId=bid)["model"]["border"]
        xs, ys = m[0::2], m[1::2]
        return [int(min(xs)), int(min(ys)), int(max(xs) - min(xs)), int(max(ys) - min(ys))]
    except Exception:
        return None

def find(a):
    t0 = time.time()
    p = port_of(a)
    page = _cdp.pick_page(p)
    if not page:
        return {"ok": False, "why": "端口 %d 上没有 page target" % p}
    c = _cdp.CDP(page["webSocketDebuggerUrl"])
    c.send("Accessibility.enable"); c.send("DOM.enable")
    nodes = c.send("Accessibility.getFullAXTree").get("nodes") or []
    want = (a.name or "").strip()
    hits = []
    for n in nodes:
        nm = str((n.get("name") or {}).get("value") or "").strip()
        rl = str((n.get("role") or {}).get("value") or "")
        ign = bool(n.get("ignored"))
        if ign or not nm: continue
        if want and nm != want: continue
        if a.role and rl != a.role: continue
        hits.append({"name": nm, "role": rl, "rect_css": node_rect(c, n), "node_id": n.get("nodeId")})
    hits = [h for h in hits if h["rect_css"]]
    return {"ok": bool(hits), "port": p, "page": page.get("title"), "ms": int((time.time()-t0)*1000),
            "count": len(hits), "hits": hits[:8]}

def click(a):
    t0 = time.time()
    p = port_of(a)
    f = find(a)
    if not f.get("ok"):
        return {"ok": False, "why": f.get("why") or ("没找到名字 %r 的可点元素" % a.name), "candidates": f.get("hits", [])}
    h = f["hits"][0]
    x, y, w, hh = h["rect_css"]
    cx, cy = x + w // 2, y + hh // 2
    if a.dry:
        return {"ok": True, "dry": True, "name": h["name"], "role": h["role"], "at_css": [cx, cy],
                "ms": int((time.time()-t0)*1000), "port": p}
    page = _cdp.pick_page(p)
    c = _cdp.CDP(page["webSocketDebuggerUrl"])
    for typ in ("mouseMoved", "mousePressed", "mouseReleased"):
        c.send("Input.dispatchMouseEvent", type=typ, x=cx, y=cy, button="left", clickCount=1, buttons=1 if typ != "mouseReleased" else 0)
        time.sleep(0.02)
    return {"ok": True, "name": h["name"], "role": h["role"], "at_css": [cx, cy], "ms": int((time.time()-t0)*1000), "port": p}

def status(a):
    p = port_of(a)
    try:
        v = _cdp.http_json(p, "/json/version")
        ts = [t for t in _cdp.targets(p) if t.get("type") == "page"]
        return {"ok": True, "port": p, "browser": v.get("Browser"), "pages": [{"title": t.get("title"), "url": (t.get("url") or "")[:80]} for t in ts]}
    except Exception as e:
        return {"ok": False, "port": p, "why": "连不上：%s" % e}

def main(argv):
    ap = argparse.ArgumentParser()
    ap.add_argument("verb", choices=["status", "find", "click"])
    ap.add_argument("--name"); ap.add_argument("--role"); ap.add_argument("--port")
    ap.add_argument("--dry", action="store_true")
    a = ap.parse_args(argv)
    fn = {"status": status, "find": find, "click": click}[a.verb]
    print(json.dumps(fn(a), ensure_ascii=False))
    return 0

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
