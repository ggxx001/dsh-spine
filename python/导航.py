# 导航.py —— 说一个页面名就去那儿；没记录的用 --learn 学一条（连「用哪个元素进的」一起记）
# 用法: python 导航.py 数据中心 | python 导航.py --all | python 导航.py 内容管理 --learn
import os, sys, json, time
BASE = r"D:\嘎嘎大鱼"
HERE = os.path.dirname(os.path.abspath(__file__))
ROUTES = os.path.join(BASE, "训练", "ui-detect", "创作者地图", "路由.json")
KNOWN = {
    "首页": "https://member.bilibili.com/platform/home",
    "投稿": "https://member.bilibili.com/platform/upload/video/frame",
    "创作学院": "https://member.bilibili.com/academy",
    "评论管理": "https://member.bilibili.com/platform/comment/article",
}

def load_routes():
    try: return json.load(open(ROUTES, encoding="utf-8"))
    except Exception: return {}

def save_routes(r):
    os.makedirs(os.path.dirname(ROUTES), exist_ok=True)
    json.dump(r, open(ROUTES, "w", encoding="utf-8"), ensure_ascii=False, indent=1)

def cdp():
    import urllib.request
    from websockets.sync.client import connect
    d = json.loads(urllib.request.urlopen("http://127.0.0.1:9222/json", timeout=10).read().decode())
    page = [x for x in d if x.get("type") == "page"][0]
    return connect("ws://127.0.0.1:9222/devtools/page/" + page["id"], max_size=None, open_timeout=15, legacy=True)

def call(ws, st, method, params=None):
    st[0] += 1; myid = st[0]
    ws.send(json.dumps({"id": myid, "method": method, "params": params or {}}))
    t0 = time.time()
    while time.time() - t0 < 25:
        m = json.loads(ws.recv())
        if m.get("id") == myid: return m
    return {}

def go(url):
    ws = cdp(); st = [0]
    call(ws, st, "Page.enable")
    call(ws, st, "Page.navigate", {"url": url})
    time.sleep(4)
    r = call(ws, st, "Runtime.evaluate", {"expression": "location.href", "returnByValue": True})
    final = (r.get("result") or {}).get("result", {}).get("value")
    ws.close()
    return final

def main():
    if len(sys.argv) < 2: print("用法: 导航.py <页面名> [--learn|--all]"); return 2
    if "--all" in sys.argv:
        print(json.dumps({"known": list(KNOWN), "learned": load_routes()}, ensure_ascii=False)); return 0
    name = sys.argv[1]
    routes = load_routes()
    if "--learn" in sys.argv:
        import subprocess
        go(KNOWN["首页"])
        r = subprocess.run([sys.executable, os.path.join(HERE, "点网页.py"), "--text", name, "--exact"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
        blob = ((r.stdout or "") + (r.stderr or "")).strip()
        info = None
        for line in blob.splitlines():
            line = line.strip()
            if line.startswith("{"):
                try: info = json.loads(line)
                except Exception: pass
        if info and info.get("changed"):
            routes[name] = {"url": info.get("to"),
                            "via": {"text": info.get("clicked"), "tag": info.get("tag"), "href": info.get("href")},
                            "at": time.strftime("%Y-%m-%dT%H:%M:%S+08:00")}
            save_routes(routes)
            print(json.dumps({"ok": True, "page": name, "route": routes[name]}, ensure_ascii=False))
            return 0
        print(json.dumps({"ok": False, "page": name, "why": "点了但没跳转", "log": blob[-160:]}, ensure_ascii=False))
        return 1
    url = KNOWN.get(name) or (routes.get(name) or {}).get("url")
    if not url:
        print(json.dumps({"ok": False, "why": "没记录这个页面的路由：" + name, "hint": "用 --learn 学一次"}, ensure_ascii=False))
        return 1
    final = go(url)
    ok = bool(final) and final.startswith("https://member.bilibili.com")
    print(json.dumps({"ok": ok, "page": name, "asked": url, "final": final}, ensure_ascii=False))
    return 0 if ok else 1

if __name__ == "__main__": sys.exit(main())