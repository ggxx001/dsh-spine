# -*- coding: utf-8 -*-
"""轨迹缓存（2026-11-28.13）：把「认字认出来的位置」记下来，下次先试缓存。

为什么：OCR 认一次 2–4 秒，UIA 一层 300–800ms；同一窗口同一句话反复认，纯浪费。
做的是最小可用的一件事——记住 (窗口标题, 文字) → 落点 + 一小块画面的指纹；
下次先用指纹验「这块还是原来那块吗」，验证过了就直接用坐标，不再重新识别。

边界（写清楚，别当万能）：
- 指纹是「窗口画面里那一小块」，不是控件身份；界面一改版就验不过，会自动退回识别层。
- 窗口标题变了、窗口尺寸变化超过 6% 就不认（宁可慢，别点错）。
- 只给 --by ocr / --by auto 的解析路径用；显式 --by uia/web 不走缓存。

CLI:
  python 轨迹.py list
  python 轨迹.py forget --name 点我改远处 [--window 远端变化]
  python 轨迹.py clear
"""
import hashlib
import io
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = r"D:\嘎嘎大鱼"
STORE = os.path.join(BASE, "工具", "界面反射", "轨迹")
CACHE = os.path.join(STORE, "元素缓存.json")
MAX_AGE_DAYS = 14
SIZE_TOL = 0.06
# 落点算法版本：凡是改了「怎么从识别结果算落点」，就换一个值，旧缓存自动作废。
# 2026-11-29 subword-1：一行里挤多个词时按字符位置取目标词中心（此前取整行中心，
# 实测点 Blender「文件」弹出的是「渲染」）。
ALGO = "subword-1"


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _load():
    try:
        with open(CACHE, "r", encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict) and isinstance(d.get("items"), dict):
            return d
    except Exception:
        pass
    return {"version": 1, "items": {}}


def _save(d):
    os.makedirs(STORE, exist_ok=True)
    tmp = CACHE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    os.replace(tmp, CACHE)


def _key(title, name):
    return "%s\u0001%s" % ((title or "").strip(), (name or "").strip())


def _anchor(win, box):
    """窗口画面里 box（屏幕坐标）那块 16×16 灰度指纹；拿不到返回 None。"""
    try:
        import 识屏 as _OCRm
        im, _meta = _OCRm.capture_window(int(win["hwnd"]))
        if im is None:
            return None
        wr = win.get("rect") or [0, 0, 0, 0]
        # 目标.py 的 rect 是 [l, t, w, h]；capture_window 返回的是整窗画面
        sx = im.width / float(wr[2] or 1)
        sy = im.height / float(wr[3] or 1)
        l = (box[0] - wr[0]) * sx
        t = (box[1] - wr[1]) * sy
        w = box[2] * sx
        h = box[3] * sy
        crop = im.crop((int(l), int(t), int(l + w), int(t + h))).convert("L").resize((16, 16))
        return hashlib.md5(crop.tobytes()).hexdigest()[:16]
    except Exception:
        return None


def remember(win, name, at, box, source="ocr"):
    """记一条 (窗口, 名字) 的落点。box:[l,t,w,h] 是该文字在屏幕上的框（也是指纹范围）。"""
    try:
        if not win or not name or not at or not box:
            return None
        anchor = _anchor(win, box)
        if not anchor:
            return None
        d = _load()
        wr = win.get("rect") or [0, 0, 0, 0]
        d["items"][_key(win.get("title"), name)] = {
            "window": win.get("title"), "name": name,
            "at": [int(at[0]), int(at[1])], "box": [int(v) for v in box],
            "win_rect": [int(v) for v in wr], "anchor": anchor,
            "source": source, "algo": ALGO, "hits": 1, "made": _now(), "used": _now(),
        }
        _save(d)
        return anchor
    except Exception:
        return None


def recall(win, name):
    """能不能直接用缓存：返回 {at, box, anchor, hits} 或 None。"""
    try:
        if not win or not name:
            return None
        d = _load()
        k = _key(win.get("title"), name)
        it = (d.get("items") or {}).get(k)
        if not it:
            return None
        if it.get("algo") != ALGO:
            return None
        # 过期
        try:
            made = time.mktime(time.strptime(it.get("made", ""), "%Y-%m-%dT%H:%M:%S"))
            if (time.time() - made) / 86400.0 > MAX_AGE_DAYS:
                return None
        except Exception:
            pass
        # 窗口尺寸变了就不认
        wr = win.get("rect") or [0, 0, 0, 0]
        ow = (it.get("win_rect") or [0, 0, 0, 0])[2] or 0
        oh = (it.get("win_rect") or [0, 0, 0, 0])[3] or 0
        if ow <= 0 or oh <= 0:
            return None
        if abs(wr[2] - ow) / float(ow) > SIZE_TOL or abs(wr[3] - oh) / float(oh) > SIZE_TOL:
            return None
        # 指纹验证
        a = _anchor(win, it.get("box") or [0, 0, 0, 0])
        if not a or a != it.get("anchor"):
            return None
        it["hits"] = int(it.get("hits") or 0) + 1
        it["used"] = _now()
        d["items"][k] = it
        _save(d)
        return {"at": it["at"], "box": it["box"], "anchor": it["anchor"], "hits": it["hits"],
                "made": it.get("made")}
    except Exception:
        return None


def forget(name=None, window=None):
    d = _load()
    gone = 0
    for k in list((d.get("items") or {}).keys()):
        t, n = k.split("\u0001")
        if (name is None or n == name) and (window is None or t == window):
            d["items"].pop(k, None)
            gone += 1
    _save(d)
    return gone


ELEM = os.path.join(STORE, "元素身份.json")
ELEM_TOL = 0.05  # 相对窗口的矩形，四个分量任一偏差超过 5% 就算「换了控件」


def _eload():
    try:
        with open(ELEM, "r", encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict) and isinstance(d.get("items"), dict):
            return d
    except Exception:
        pass
    return {"version": 1, "items": {}}


def _esave(d):
    os.makedirs(STORE, exist_ok=True)
    tmp = ELEM + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    os.replace(tmp, ELEM)


def elem_note(win, name, rel, tol=ELEM_TOL):
    """比对「这个控件还是上次那个吗」并按窗口比例记一笔。
    返回 same=True/False/None（首次），以及 before/after/delta。"""
    if not rel or len(rel) < 4:
        return {"ok": False, "why": "需要 rel=x,y,w,h（按窗口比例）"}
    rel = [round(float(x), 4) for x in rel[:4]]
    d = _eload()
    k = _key(win, name)
    it = (d.get("items") or {}).get(k)
    if not it:
        d.setdefault("items", {})[k] = {"window": win, "name": name, "rel": rel,
                                         "seen": 1, "first": _now(), "last": _now()}
        _esave(d)
        return {"ok": True, "same": None, "first": True, "after": rel, "tol": tol,
                "why": "首次记录（没有旧指纹可比）"}
    old = it.get("rel") or []
    if len(old) < 4:
        it["rel"] = rel
        it["seen"] = int(it.get("seen") or 0) + 1
        it["last"] = _now()
        _esave(d)
        return {"ok": True, "same": None, "before": old, "after": rel, "tol": tol,
                "why": "旧记录不完整，重新记"}
    delta = max(abs(rel[i] - float(old[i])) for i in range(4))
    same = delta <= tol
    it["seen"] = int(it.get("seen") or 0) + 1
    it["last"] = _now()
    it["last_delta"] = round(delta, 4)
    if not same:
        it["moved_from"] = old
        # 位置变了就照新的记：不然后面对同一个新界面每次都报「变了」，守卫会变成拦路虎。
        it["rel"] = rel
    _esave(d)
    return {"ok": True, "same": same, "before": old, "after": rel,
            "delta": round(delta, 4), "tol": tol,
            "why": "还是上次那个（偏差 %.3f）" % delta if same else
                   "位置变了（偏差 %.3f > %.3f）：可能换了控件或窗口挪了" % (delta, tol)}


def elem_recall(win, name):
    d = _eload()
    return (d.get("items") or {}).get(_key(win, name))


def main():
    cmd = (sys.argv[1] if len(sys.argv) > 1 else "list").lower()
    if cmd == "elem":
        md = {}
        i = 2
        while i < len(sys.argv) - 1:
            if sys.argv[i].startswith("--"):
                md[sys.argv[i][2:]] = sys.argv[i + 1]
                i += 2
            else:
                i += 1
        win = md.get("window") or ""
        name = md.get("name") or ""
        rel = md.get("rel")
        if rel:
            try:
                rel = [float(x) for x in rel.split(",")]
            except Exception:
                rel = None
        print(json.dumps(elem_note(win, name, rel), ensure_ascii=False))
        return 0
    if cmd == "list":
        d = _load()
        rows = []
        for k, it in (d.get("items") or {}).items():
            rows.append({"window": it.get("window"), "name": it.get("name"),
                         "at": it.get("at"), "hits": it.get("hits"), "source": it.get("source"),
                         "made": it.get("made"), "used": it.get("used")})
        print(json.dumps({"ok": True, "n": len(rows), "items": rows}, ensure_ascii=False))
        return 0
    if cmd == "forget":
        nm = None
        wd = None
        for i, a in enumerate(sys.argv):
            if a == "--name" and i + 1 < len(sys.argv):
                nm = sys.argv[i + 1]
            if a == "--window" and i + 1 < len(sys.argv):
                wd = sys.argv[i + 1]
        n = forget(nm, wd)
        print(json.dumps({"ok": True, "removed": n}, ensure_ascii=False))
        return 0
    if cmd == "clear":
        _save({"version": 1, "items": {}})
        print(json.dumps({"ok": True, "cleared": True}, ensure_ascii=False))
        return 0
    print(json.dumps({"ok": False, "why": "用法：轨迹.py list|forget --name X [--window Y]|clear"},
                     ensure_ascii=False))
    return 2


if __name__ == "__main__":
    sys.exit(main())
