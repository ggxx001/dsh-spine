# 筛选.py —— 本地选代表帧 + 拼接触表（contact sheet）：N 帧 = 1 张图，token 只花一张
# 用法: python 筛选.py <视频> [--picks 12] [--cols 4] [--out 路径]
import sys, os, json, time
import cv2, numpy as np
BASE = r"D:\嘎嘎大鱼"
OUT = os.path.join(BASE, "训练", "ui-detect", "看片")

def imwrite_u(p, img):
    ok, b = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 85]);
    if ok: b.tofile(p)
    return ok

def ahash_small(gray):
    s = cv2.resize(gray, (8, 8), interpolation=cv2.INTER_AREA)
    return s > s.mean()

def pick_frames(path, picks=12, max_seconds=180):
    cap = cv2.VideoCapture(path)
    if not cap.isOpened(): return {"ok": False, "error": "打不开"}
    fps = cap.get(cv2.CAP_PROP_FPS) or 25
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    dur = min(total / fps if total else 0, max_seconds)
    step = max(1, int(fps / 2))  # 每 0.5 秒看一帧
    frames = []; i = 0; prev_hist = None; prev_hash = None; cuts = []
    while True:
        ok, fr = cap.read()
        if not ok: break
        if i % step: i += 1; continue
        t = i / fps
        if t > dur: break
        g = cv2.cvtColor(fr, cv2.COLOR_BGR2GRAY)
        small = cv2.resize(g, (160, 90))
        hist = cv2.calcHist([fr], [0, 1, 2], None, [8, 8, 8], [0, 256, 0, 256, 0, 256]); cv2.normalize(hist, hist)
        motion = float(np.abs(small.astype(np.int16) - prev_s.mean(axis=None) * 0).mean()) if False else 0.0
        cut = float(cv2.compareHist(prev_hist, hist, cv2.HISTCMP_BHATTACHARYYA)) if prev_hist is not None else 0.0
        h = ahash_small(g)
        dup = (prev_hash is not None and int(np.count_nonzero(h != prev_hash)) < 3)
        frames.append({"t": round(t, 2), "cut": round(cut, 3), "dup": dup, "gray": g, "bgr": fr})
        if cut > 0.35: cuts.append(t)
        prev_hist = hist; prev_hash = h; i += 1
    cap.release()
    if not frames: return {"ok": False, "error": "没解出帧"}
    # 选帧：先去重，再优先镜头切换点，其余均匀补
    uniq = [f for f in frames if not f["dup"]] or frames
    chosen = []
    for f in uniq:
        if f["cut"] > 0.35 and len(chosen) < picks: chosen.append(f)
    rest = [f for f in uniq if f not in chosen]
    if rest and len(chosen) < picks:
        need = picks - len(chosen)
        idx = np.linspace(0, len(rest) - 1, num=min(need, len(rest)))
        chosen += [rest[int(i)] for i in idx]
    chosen = sorted(chosen, key=lambda x: x["t"])[:picks]
    return {"ok": True, "duration": round(dur, 2), "cuts": [round(c, 2) for c in cuts], "picked": [f["t"] for f in chosen], "frames": chosen}

def sheet(frames, cols=4, cell_w=420, label=True):
    n = len(frames)
    rows = (n + cols - 1) // cols
    ar = 9 / 16
    cell_h = int(cell_w * ar)
    canvas = np.zeros((rows * cell_h, cols * cell_w, 3), dtype=np.uint8)
    for k, f in enumerate(frames):
        img = cv2.resize(f["bgr"], (cell_w, cell_h))
        if label:
            cv2.rectangle(img, (0, 0), (96, 26), (0, 0, 0), -1)
            cv2.putText(img, "%.1fs" % f["t"], (6, 19), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 1, cv2.LINE_AA)
        r, c = divmod(k, cols)
        canvas[r * cell_h:(r + 1) * cell_h, c * cell_w:(c + 1) * cell_w] = img
    return canvas

def main():
    if len(sys.argv) < 2: print("用法: 筛选.py <视频> [--picks 12] [--cols 4] [--out 路径]"); return 2
    path = sys.argv[1]
    picks = int(sys.argv[sys.argv.index("--picks") + 1]) if "--picks" in sys.argv else 12
    cols = int(sys.argv[sys.argv.index("--cols") + 1]) if "--cols" in sys.argv else 4
    r = pick_frames(path, picks)
    if not r.get("ok"): print(json.dumps(r, ensure_ascii=False)); return 1
    name = os.path.splitext(os.path.basename(path))[0]
    out = sys.argv[sys.argv.index("--out") + 1] if "--out" in sys.argv else os.path.join(OUT, name + "_接触表.jpg")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    imwrite_u(out, sheet(r["frames"], cols))
    brief = {"file": name, "duration": r["duration"], "cuts": r["cuts"], "picked": r["picked"], "sheet": out}
    print(json.dumps(brief, ensure_ascii=False))
    return 0

if __name__ == "__main__": sys.exit(main())