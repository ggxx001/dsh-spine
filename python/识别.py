# 识别.py —— 不训模型的变化识别：把「变了什么」分成几类（本地、0 token）
# 用法: python 识别.py <前一张> <后一张> [--json]
# 输出: label ∈ {无变化, 弹窗出现, 弹窗消失, 页面切换, 内容滚动, 视频/动画, 打字/局部变化}
import sys, os, json
import cv2, numpy as np

def rd(p): return cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)

def overlay_mask(img):
    """中央大块亮区（弹窗/对话框）的近似：Otsu 后找中央、面积 6%-80% 的块"""
    H, W = img.shape[:2]
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    _, th = cv2.threshold(g, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    cnts, _ = cv2.findContours(th, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    best = None
    for c in cnts:
        x, y, w, h = cv2.boundingRect(c)
        area = w * h / float(W * H)
        cx, cy = x + w / 2.0, y + h / 2.0
        central = abs(cx - W / 2) < W * 0.25 and abs(cy - H / 2) < H * 0.3
        if central and 0.06 <= area <= 0.8 and w < W * 0.97:
            if best is None or area > best[0]: best = (area, [x, y, w, h])
    return best

def band_energy(g):
    """按 16 条横带算边缘密度，用来看「是整片变还是局部变」"""
    e = cv2.Canny(g, 60, 160)
    H = e.shape[0]
    bs = H // 16
    return [int(e[i * bs:(i + 1) * bs].sum() // 255) for i in range(16)]

def classify(a_path, b_path):
    a, b = rd(a_path), rd(b_path)
    if a is None or b is None: return {"ok": False, "error": "图读不到"}
    if a.shape != b.shape: b = cv2.resize(b, (a.shape[1], a.shape[0]))
    ga = cv2.cvtColor(a, cv2.COLOR_BGR2GRAY); gb = cv2.cvtColor(b, cv2.COLOR_BGR2GRAY)
    diff = cv2.absdiff(ga, gb)
    changed = float((diff > 12).mean())
    ha = cv2.calcHist([a], [0, 1, 2], None, [8, 8, 8], [0, 256, 0, 256, 0, 256]); cv2.normalize(ha, ha)
    hb = cv2.calcHist([b], [0, 1, 2], None, [8, 8, 8], [0, 256, 0, 256, 0, 256]); cv2.normalize(hb, hb)
    cut = float(cv2.compareHist(ha, hb, cv2.HISTCMP_BHATTACHARYYA))
    oa, ob = overlay_mask(a), overlay_mask(b)
    ea, eb = band_energy(ga), band_energy(gb)
    bands_changed = sum(1 for x, y in zip(ea, eb) if abs(x - y) > max(20, 0.25 * max(x, y)))
    m = cv2.resize(diff, (160, 90))
    motion = float(m.mean())
    label, conf, why = "无变化", 0.9, "像素差 %.3f%%" % (changed * 100)
    if changed < 0.002:
        pass
    elif ob and (not oa or ob[0] > oa[0] * 1.5):
        label, conf, why = "弹窗出现", 0.7, "中央亮块 面积 %.1f%%" % (ob[0] * 100)
    elif oa and not ob:
        label, conf, why = "弹窗消失", 0.7, "中央亮块不见了"
    elif cut > 0.35:
        label, conf, why = "页面切换", 0.8, "直方图差 %.2f" % cut
    elif bands_changed >= 6 and motion > 2:
        label, conf, why = "内容滚动", 0.6, "%d/16 条横带同时变 运动 %.1f" % (bands_changed, motion)
    elif motion > 5:
        label, conf, why = "视频/动画", 0.6, "运动 %.1f" % motion
    else:
        label, conf, why = "打字/局部变化", 0.5, "像素差 %.2f%% 运动 %.2f" % (changed * 100, motion)
    return {"ok": True, "label": label, "conf": conf, "why": why,
            "features": {"changed_pct": round(changed * 100, 3), "cut": round(cut, 3), "motion": round(motion, 2), "bands_changed": bands_changed,
                         "overlay_before": bool(oa), "overlay_after": bool(ob)}}

def main():
    if len(sys.argv) < 3: print(__doc__ or "用法见文件头"); return 2
    print(json.dumps(classify(sys.argv[1], sys.argv[2]), ensure_ascii=False))
    return 0

if __name__ == "__main__": sys.exit(main())