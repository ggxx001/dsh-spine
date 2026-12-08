# 启发.py —— 不靠模板的几何启发：找「输入框 / 弹窗遮罩 / 关闭钮」候选（脊髓层的通用性来源）
# 用法: python 启发.py <截图> [--json]
import sys, os, json
import cv2, numpy as np

def imread_u(p): return cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)

def boxes(mask, min_w, min_h, max_ratio=40):
    cnts, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    out = []
    for c in cnts:
        x, y, w, h = cv2.boundingRect(c)
        if w < min_w or h < min_h: continue
        ar = w / float(h)
        if ar < 1.5 or ar > max_ratio: continue
        out.append([int(x), int(y), int(w), int(h)])
    return out

def find_input_box(img):
    """输入框：下 40% 里「细边框、又宽又扁」的矩形（轮廓填充率低＝只是描边）。
    2026-11-18 实测：加膨胀会把所有线连成整屏，必须不膨胀、按描边轮廓找。"""
    H, W = img.shape[:2]
    top = int(H * 0.60)
    roi = img[top:, :]
    g = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
    cands = []
    for lo, hi in ((50, 150), (80, 200), (30, 90)):
        e = cv2.Canny(g, lo, hi)
        cnts, _ = cv2.findContours(e, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
        for c in cnts:
            x, y, w, h = cv2.boundingRect(c)
            if w < W * 0.15 or not (20 <= h <= 200): continue
            if w / float(h) < 2.5: continue
            if cv2.contourArea(c) / (w * h + 1e-6) > 0.5: continue   # 实心块不算输入框
            cands.append([x, y + top, w, h])
    keep = []
    for b in sorted(cands, key=lambda z: -z[2] * z[3]):
        dup = False
        for k2 in keep:
            ix = max(0, min(b[0] + b[2], k2[0] + k2[2]) - max(b[0], k2[0]))
            iy = max(0, min(b[1] + b[3], k2[1] + k2[3]) - max(b[1], k2[1]))
            if ix * iy > 0.6 * min(b[2] * b[3], k2[2] * k2[3]):
                dup = True; break
        if not dup: keep.append(b)
    return keep[:3]

def find_overlay(img):
    """弹窗：整屏中央、面积占比 8%-90% 的亮块（遮罩/对话框）"""
    H, W = img.shape[:2]
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    _, th = cv2.threshold(g, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    cand = boxes(th, int(W * 0.25), int(H * 0.15), max_ratio=6)
    out = []
    for x, y, w, h in cand:
        area = w * h / float(W * H)
        if 0.08 <= area <= 0.9 and w < W * 0.98:
            out.append([x, y, w, h, round(area, 3)])
    out.sort(key=lambda b: -b[4])
    return out[:3]

def find_close_btn(img, rect):
    """关闭钮：给定窗口/弹窗矩形，找右上角 40x40 内的小方块（×）"""
    x, y, w, h = rect[:4]
    x1, y1 = max(0, x + w - 60), max(0, y + 8)
    roi = img[y1:y1 + 44, x1:x1 + 56]
    if roi.size == 0: return None
    r = [[x1, y1, roi.shape[1], roi.shape[0]]]
    return r

def main():
    if len(sys.argv) < 2: print("用法: 启发.py <截图>"); return 2
    img = imread_u(sys.argv[1])
    if img is None: print("读不到图"); return 1
    H, W = img.shape[:2]
    r = {"size": [W, H], "input_box": find_input_box(img), "overlay": find_overlay(img)}
    if r["overlay"]: r["close_btn"] = find_close_btn(img, r["overlay"][0])
    print(json.dumps(r, ensure_ascii=False))
    return 0

if __name__ == "__main__": sys.exit(main())