# 学习弧.py —— 探针 → 挑一个候选 → 点一次 → 验 → 记成正式元素（--dry 只解析不点）
# 用法: python 学习弧.py --tag DSH --index 3 --name 插件工坊 [--dry]
import os, sys, json, time, argparse, subprocess, urllib.request
HERE = os.path.dirname(os.path.abspath(__file__))
BASE = r"D:\嘎嘎大鱼"
PY = r"C:\Users\28579\AppData\Local\Programs\Python\Python311\python.exe"
ELEM = os.path.join(BASE, "训练", "ui-detect", "elements")
LEARNED = os.path.join(HERE, "学习到的元素.json")
NO_WIN = 0x08000000
ENV = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")

def probe(tag, want=30, window=None):
    # 2026-11-19：带窗口名探，避免把背景窗口的候选当成目标界面的
    cmd = [PY, os.path.join(HERE, "探针.py"), "--tag", tag, "--want", str(want)]
    if window: cmd += ["--window", window]
    out = subprocess.run(cmd,
                         capture_output=True, text=True, encoding="utf-8", errors="replace",
                         env=ENV, creationflags=NO_WIN, timeout=300)
    for line in (out.stdout or "").splitlines():
        if line.strip().startswith("{"): return json.loads(line)
    return {"ok": False, "error": (out.stderr or "")[-160:]}

def gate():
    out = subprocess.run(["pwsh", "-NoProfile", "-STA", "-File", os.path.join(HERE, "动作.ps1"), "-Action", "probe"],
                         capture_output=True, text=True, encoding="utf-8", errors="replace",
                         env=ENV, creationflags=NO_WIN, timeout=60)
    return "gate ok=True" in ((out.stdout or "") + (out.stderr or ""))

def act(*args):
    out = subprocess.run(["pwsh", "-NoProfile", "-STA", "-File", os.path.join(HERE, "动作.ps1")] + list(args),
                         capture_output=True, text=True, encoding="utf-8", errors="replace",
                         env=ENV, creationflags=NO_WIN, timeout=120)
    return out.returncode == 0, ((out.stdout or "") + (out.stderr or "")).strip()[-120:]

def hash_now():
    from PIL import ImageGrab
    p = os.path.join(ELEM, "_h.png")
    os.makedirs(ELEM, exist_ok=True)
    ImageGrab.grab(all_screens=True).save(p)
    out = subprocess.run([PY, os.path.join(HERE, "脊髓.py"), "hash", p], capture_output=True, text=True,
                         encoding="utf-8", errors="replace", env=ENV, creationflags=NO_WIN, timeout=120)
    try: return json.loads((out.stdout or "").strip().splitlines()[-1]).get("hash")
    except Exception: return None

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", required=True)
    ap.add_argument("--window", default="")
    ap.add_argument("--index", type=int, required=True, help="候选序号（从 1 开始，看 manifest）")
    ap.add_argument("--name", default="")
    ap.add_argument("--dry", action="store_true")
    a = ap.parse_args()
    r = probe(a.tag, window=(a.window or None))
    if not r.get("ok"): print(json.dumps({"ok": False, "probe": r}, ensure_ascii=False)); return 1
    d = os.path.join(ELEM, a.tag)
    man = json.load(open(os.path.join(d, "manifest.json"), encoding="utf-8"))
    items = man["items"]
    if not (1 <= a.index <= len(items)):
        print(json.dumps({"ok": False, "error": "序号越界，候选 %d 个" % len(items)}, ensure_ascii=False)); return 1
    it = items[a.index - 1]
    x, y, w, h = it["box"]
    wr = man.get("window_rect")
    if wr:                      # 探针存的是窗口相对坐标，点击要加窗口偏移
        x, y = x + wr[0], y + wr[1]
    cx, cy = x + w // 2, y + h // 2
    name = a.name or os.path.splitext(it["file"])[0]
    res = {"ok": True, "tag": a.tag, "index": a.index, "name": name, "box": it["box"], "center": [cx, cy], "score": it["score"]}
    if a.dry:
        res["dry"] = True; print(json.dumps(res, ensure_ascii=False)); return 0
    if not gate():
        res.update(ok=False, why="让位闸不过（她刚动过键鼠）"); print(json.dumps(res, ensure_ascii=False)); return 3
    h0 = hash_now()
    ok, msg = act("-Action", "click", "-X", str(cx), "-Y", str(cy))
    time.sleep(1.2)
    h1 = hash_now()
    changed = (h0 != h1)
    res.update(clicked=ok, changed=changed, note=msg)
    if ok and changed:
        try:
            data = json.load(open(LEARNED, encoding="utf-8"))
        except Exception:
            data = {"items": []}
        data.setdefault("items", []).append({
            # 2026-11-19 修：原来漏了 tag 和 status，导致按 tag 统计查不到（tag=null）
            "tag": a.tag, "status": "active",
            "name": name, "template": os.path.join(d, it["file"]), "box": it["box"],
            "center": [cx, cy], "learned_at": time.strftime("%Y-%m-%dT%H:%M:%S+08:00"),
            "used_count": 1, "last_used": time.strftime("%Y-%m-%dT%H:%M:%S+08:00"), "from": "probe"})
        json.dump(data, open(LEARNED, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        res["recorded"] = True
    print(json.dumps(res, ensure_ascii=False))
    return 0 if (ok and changed) else 1

if __name__ == "__main__": sys.exit(main())