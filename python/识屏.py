# 识屏.py —— 屏幕文字的本地识别（2026-11-28 加，给自绘区/图片字兜底）
# 为什么要有它：UIA 和 CDP 都读不到「画在 canvas 里的字」（同花顺 K 线/盘口、截图、图片按钮），
# 而这类界面以前只能靠模板匹配猜位置。这里用本地 OCR 把一块屏幕区域变成「文字 + 框」，
# 上层（脊髓统.py 的 find/verify）就能按可见文本找落点、按文本验结果。
#
# 2026-11-30：加 Windows 自带 OCR 快路（winsdk）。同一张 2593×1401 的 DSH 窗口，
# Windows OCR 297ms / 64 行，RapidOCR 3–4 秒——差一个数量级，慢 OCR 是 find 超时的主因之一。
# 另外 PrintWindow 失败（UWP/Chromium 常见）时退回截屏幕，而不是直接回「0 行」。
#
# 用法：
#   python 识屏.py --window 计算器            # 整窗识别，打印 JSON
#   python 识屏.py --rect 0,0,800,600         # 指定屏幕区域
#   python 识屏.py --window 计算器 --text 7   # 只报含「7」的行
#   python 识屏.py --window 设置 --engine rapid   # 指定引擎（auto|windows|rapid）
#
# 依赖：rapidocr_onnxruntime（本地模型，不联网、不花钱）；winsdk（Windows OCR，可选但优先）。

import argparse
import json
import os
import sys
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
_ENGINE = None
_ENGINE_ERR = ""
_WIN_ENGINE = None
_WIN_ENGINE_ERR = ""


def _engine():
    """懒加载 RapidOCR 引擎（一次加载，进程内复用）。"""
    global _ENGINE, _ENGINE_ERR
    if _ENGINE is not None:
        return _ENGINE
    try:
        from rapidocr_onnxruntime import RapidOCR
    except Exception as e:  # 没装就如实说，不假装能识别
        _ENGINE_ERR = "没装 rapidocr_onnxruntime：%s" % e
        return None
    try:
        _ENGINE = RapidOCR()
    except Exception as e:
        _ENGINE_ERR = "OCR 引擎加载失败：%s" % e
        return None
    return _ENGINE


def _win_engine():
    """Windows 自带 OCR（winsdk）。语言跟系统用户配置走，中文环境是 zh-Hans-CN。"""
    global _WIN_ENGINE, _WIN_ENGINE_ERR
    if _WIN_ENGINE is not None:
        return _WIN_ENGINE
    try:
        from winsdk.windows.media.ocr import OcrEngine
    except Exception as e:
        _WIN_ENGINE_ERR = "没装 winsdk：%s" % e
        return None
    try:
        eng = OcrEngine.try_create_from_user_profile_languages()
        if eng is None:
            _WIN_ENGINE_ERR = "Windows OCR 没有可用语言包（系统没装 OCR 语言）"
            return None
        _WIN_ENGINE = eng
    except Exception as e:
        _WIN_ENGINE_ERR = "Windows OCR 加载失败：%s" % e
        return None
    return _WIN_ENGINE


def _engine_choice():
    """auto：有 Windows OCR 就用它（快 10 倍），没有退 RapidOCR；也可用环境变量强制。"""
    v = os.environ.get("SPINE_OCR_ENGINE", "auto").strip().lower()
    if v in ("windows", "win"):
        return "windows"
    if v in ("rapid", "rapidocr"):
        return "rapid"
    return "windows" if _win_engine() is not None else "rapid"


def _grab(box):
    from PIL import ImageGrab
    im = ImageGrab.grab(bbox=(int(box[0]), int(box[1]), int(box[2]), int(box[3])))
    return im.convert("RGB")


def capture_window(hwnd):
    """把窗口画到内存里再识别，而不是截屏幕：
    屏幕截图会读到压在目标窗口上面的别的窗口（2026-11-28 实测：OCR 把计算器/Edge 的字读到画布窗口里）。
    PrintWindow(PW_RENDERFULLCONTENT=2) 能拿到被遮挡窗口自己的画面。失败返回 (None, why)。
    2026-11-30：PrintWindow 失败时退回截该窗口矩形（via=screen-fallback），至少能读到画面；
    回执里写清 via，调用方知道「这可能混进上层窗口的字」。"""
    try:
        import ctypes
        from ctypes import wintypes
        from PIL import Image
        u = ctypes.windll.user32
        g = ctypes.windll.gdi32
        u.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        u.GetWindowDC.argtypes = [wintypes.HWND]
        u.GetWindowDC.restype = wintypes.HDC
        u.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
        u.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
        u.PrintWindow.restype = wintypes.BOOL
        g.CreateCompatibleDC.argtypes = [wintypes.HDC]
        g.CreateCompatibleDC.restype = wintypes.HDC
        g.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
        g.CreateCompatibleBitmap.restype = wintypes.HBITMAP
        g.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
        g.SelectObject.restype = wintypes.HGDIOBJ
        g.DeleteObject.argtypes = [wintypes.HGDIOBJ]
        g.DeleteDC.argtypes = [wintypes.HDC]
        g.GetDIBits.argtypes = [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT,
                                ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]
        g.GetDIBits.restype = ctypes.c_int
        # 服务侧传过来的 hwnd 可能是无符号 64 位，直接给 c_int 会 OverflowError
        h = wintypes.HWND(int(hwnd) & 0xFFFFFFFF)
        rect = wintypes.RECT()
        if not u.GetWindowRect(h, ctypes.byref(rect)):
            return None, "拿不到窗口矩形"
        w, hgt = rect.right - rect.left, rect.bottom - rect.top
        if w < 8 or hgt < 8:
            return None, "窗口太小（%dx%d）" % (w, hgt)
        _wr = [int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)]
        hdc = u.GetWindowDC(h)
        if not hdc:
            return None, "拿不到窗口 DC"
        mdc = g.CreateCompatibleDC(hdc)
        bmp = g.CreateCompatibleBitmap(hdc, w, hgt)
        g.SelectObject(mdc, bmp)
        ok = u.PrintWindow(h, mdc, 2)  # PW_RENDERFULLCONTENT
        # 取像素
        class BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG),
                        ("biHeight", wintypes.LONG), ("biPlanes", wintypes.WORD),
                        ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                        ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                        ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
                        ("biClrImportant", wintypes.DWORD)]
        bi = BITMAPINFOHEADER()
        bi.biSize = ctypes.sizeof(bi)
        bi.biWidth, bi.biHeight = w, -hgt
        bi.biPlanes, bi.biBitCount, bi.biCompression = 1, 32, 0
        buf = ctypes.create_string_buffer(w * hgt * 4)
        got = g.GetDIBits(mdc, bmp, 0, hgt, buf, ctypes.byref(bi), 0)
        g.DeleteObject(bmp)
        g.DeleteDC(mdc)
        u.ReleaseDC(h, hdc)
        if not ok or not got:
            # UWP/部分 Chromium 第一次 PrintWindow 只回白图；先把窗口置前再试一次
            # （实测设置页：失败时 0 行 → 置前重试后能读到 11 行）。仍失败才截屏幕。
            try:
                u.SetForegroundWindow(h)
                time.sleep(0.12)
                hdc2 = u.GetWindowDC(h)
                if hdc2:
                    mdc2 = g.CreateCompatibleDC(hdc2)
                    bmp2 = g.CreateCompatibleBitmap(hdc2, w, hgt)
                    g.SelectObject(mdc2, bmp2)
                    ok2 = u.PrintWindow(h, mdc2, 2)
                    buf2 = ctypes.create_string_buffer(w * hgt * 4)
                    got2 = g.GetDIBits(mdc2, bmp2, 0, hgt, buf2, ctypes.byref(bi), 0)
                    g.DeleteObject(bmp2)
                    g.DeleteDC(mdc2)
                    u.ReleaseDC(h, hdc2)
                    if ok2 and got2:
                        im2 = Image.frombuffer("RGBA", (w, hgt), buf2, "raw", "BGRA", 0, 1).convert("RGB")
                        return im2, {"ms": 0, "size": [w, hgt], "via": "printwindow-after-focus",
                                     "rect": _wr,
                                     "note": "第一次 PrintWindow 失败（ok=%s got=%s），置前后重试成功" % (ok, got)}
            except Exception:
                pass
            # PrintWindow 拿不到（UWP/部分 Chromium）：退回截该窗口矩形。
            # 只有窗口是前台/没被压住时才是「它自己的画面」，所以 via 里说清。
            try:
                im = _grab(_wr)
                return im, {"ms": 0, "size": [w, hgt], "via": "screen-fallback",
                            "rect": _wr, "note": "PrintWindow 失败（ok=%s got=%s），改截屏幕" % (ok, got)}
            except Exception as e2:
                return None, "PrintWindow 失败（ok=%s got=%s）且截屏也失败：%s" % (ok, got, e2)
        im = Image.frombuffer("RGBA", (w, hgt), buf, "raw", "BGRA", 0, 1).convert("RGB")
        return im, {"ms": 0, "size": [w, hgt], "via": "printwindow", "rect": _wr}
    except Exception as e:
        return None, "窗口截图失败：%s" % e


def _ocr_windows(im, min_score=0.0):
    """Windows OCR。返回 [{text, score, box, center, words}]（坐标相对 im 左上角）。
    中文会按字加空格（'新 会 话'），所以匹配前统一去空白；words 用来还原每个词的框。"""
    from winsdk.windows.foundation import AsyncStatus
    from winsdk.windows.graphics.imaging import SoftwareBitmap, BitmapPixelFormat
    from winsdk.windows.security.cryptography import CryptographicBuffer
    eng = _win_engine()
    if eng is None:
        return None, _WIN_ENGINE_ERR
    rgba = im.convert("RGBA")
    w, h = rgba.size
    data = rgba.tobytes()
    try:
        buf = CryptographicBuffer.create_from_byte_array(bytearray(data))
    except TypeError:
        buf = CryptographicBuffer.create_from_byte_array(list(data))
    sb = SoftwareBitmap.create_copy_from_buffer(buf, BitmapPixelFormat.BGRA8, int(w), int(h))
    # winsdk 的 IAsyncOperation 在这里不能直接给 asyncio.run（不是 coroutine），
    # 用「轮询 status + get_results」同步等，2ms 一查，失败如实抛。
    op = eng.recognize_async(sb)
    t_end = time.time() + 8.0
    while op.status == AsyncStatus.STARTED:
        if time.time() > t_end:
            raise TimeoutError("Windows OCR 8 秒没回")
        time.sleep(0.002)
    if op.status != AsyncStatus.COMPLETED:
        raise RuntimeError("Windows OCR 失败（status=%s）" % op.status)
    res = op.get_results()
    items = []
    for line in res.lines:
        words = []
        for wd in line.words:
            r = wd.bounding_rect
            l, t = int(r.x), int(r.y)
            ww, hh = int(r.width), int(r.height)
            words.append({"text": str(wd.text), "box": [l, t, ww, hh]})
        if not words:
            continue
        l = min(x["box"][0] for x in words)
        t = min(x["box"][1] for x in words)
        r2 = max(x["box"][0] + x["box"][2] for x in words)
        b2 = max(x["box"][1] + x["box"][3] for x in words)
        ww, hh = r2 - l, b2 - t
        items.append({"text": str(line.text), "score": 1.0,
                      "box": [l, t, ww, hh], "center": [l + ww // 2, t + hh // 2],
                      "words": words})
    items.sort(key=lambda x: (x["box"][1], x["box"][0]))
    return items, None


def ocr_box(box, min_score=0.45, hwnd=None, engine=None):
    """识别屏幕区域 box=(l,t,r,b)，返回 [{text, score, box:[l,t,w,b], center:[x,y]}]（屏幕物理像素）。
    给了 hwnd 就用窗口自身画面（被遮挡也准）；否则截屏幕。
    engine: auto（默认，Windows OCR 优先）/ windows / rapid。"""
    box = [int(x) for x in box]
    ox, oy = box[0], box[1]
    if hwnd:
        im, imeta = capture_window(hwnd)
        if im is None:
            return None, imeta
        # 窗口画面是整个窗口；调用方给的 box 可能只是其中一块 → 按屏幕坐标裁出来
        wr = imeta.get("rect") or [0, 0, im.size[0], im.size[1]]
        cx, cy = box[0] - wr[0], box[1] - wr[1]
        cw, ch = box[2] - box[0], box[3] - box[1]
        if cw > 0 and ch > 0 and (cx or cy or cw != im.size[0] or ch != im.size[1]):
            try:
                im = im.crop((max(0, cx), max(0, cy), max(1, cx + cw), max(1, cy + ch)))
                ox, oy = box[0], box[1]
            except Exception:
                pass
    else:
        w, h = box[2] - box[0], box[3] - box[1]
        if w < 8 or h < 8:
            return [], "区域太小"
        im = _grab(box)
        imeta = {"via": "screen", "rect": box}
    t0 = time.time()
    choice = engine if engine in ("windows", "rapid") else _engine_choice()
    items = None
    errs = []
    via = imeta.get("via")
    if choice == "windows":
        try:
            items, werr = _ocr_windows(im)
            if items is None:
                errs.append("windows: %s" % werr)
        except Exception as e:
            errs.append("windows: %s" % e)
    if not items and choice == "windows" and engine != "windows":
        errs.append("windows: 读到 0 行")
        items = None
    if items is None:
        eng = _engine()
        if eng is None:
            return None, _ENGINE_ERR if not errs else ("%s; %s" % ("; ".join(errs), _ENGINE_ERR))
        try:
            out, _elapse = eng(im)
        except Exception as e:
            return None, "OCR 识别失败：%s" % ("; ".join(errs + [str(e)]))
        items = []
        for row in out or []:
            # rapidocr 返回 [box(4点), text, score]
            try:
                pts, text, score = row[0], row[1], float(row[2])
            except Exception:
                continue
            if not text:
                continue
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            l = int(min(xs))
            t = int(min(ys))
            ww = int(max(xs) - min(xs))
            hh = int(max(ys) - min(ys))
            items.append({"text": str(text), "score": round(score, 3),
                          "box": [l, t, ww, hh], "center": [l + ww // 2, t + hh // 2]})
        items.sort(key=lambda x: (x["box"][1], x["box"][0]))
        choice = "rapid"
    # 统一到屏幕坐标 + 过滤低分（Windows OCR 没有分数，给 1.0）
    out_items = []
    for it in items:
        if float(it.get("score", 1.0)) < min_score:
            continue
        it2 = dict(it)
        l, t, ww, hh = it["box"]
        it2["box"] = [ox + l, oy + t, ww, hh]
        it2["center"] = [ox + l + ww // 2, oy + t + hh // 2]
        if it.get("words"):
            it2["words"] = [{"text": x["text"],
                             "box": [ox + x["box"][0], oy + x["box"][1], x["box"][2], x["box"][3]]}
                            for x in it["words"]]
        out_items.append(it2)
    return out_items, {"ms": int((time.time() - t0) * 1000), "n": len(out_items), "via": via,
                       "engine": choice, "errs": errs or None}


def _norm(t):
    """去空白并给出「规范化字符 → 原字符下标」的映射（Windows OCR 中文按字加空格）。"""
    s = str(t or "")
    idx = [i for i, ch in enumerate(s) if not ch.isspace()]
    return "".join(s[i] for i in idx), idx


def _sub_center(it, want):
    """一行 OCR 里挤着好几个词时（「文件编辑渲染窗口帮助」），按字符位置估目标词的中心。
    直接取整行中心会点到隔壁菜单——2026-11-29 Blender 实测点「文件」弹出来的是「渲染」。
    有 words（Windows OCR）时按词的框取并集，比按比例估准。"""
    t = str(it.get("text", "")).strip()
    nline, _ = _norm(t)
    nwant, _ = _norm(want)
    if not nwant or nline == nwant:
        return it["center"]
    i = nline.find(nwant)
    if i < 0:
        return it["center"]
    words = it.get("words") or []
    if words:
        # 把 words 拼成原文，找到目标词覆盖的字符区间 → 取相交词的框并集
        pos = 0
        spans = []
        for wd in words:
            wt = str(wd["text"])
            spans.append((pos, pos + len(wt), wd["box"]))
            pos += len(wt)
        _, idx = _norm(t)
        lo = idx[i] if i < len(idx) else 0
        hi = idx[i + len(nwant) - 1] + 1 if i + len(nwant) - 1 < len(idx) else len(t)
        hit = [bx for (a, b, bx) in spans if b > lo and a < hi]
        if hit:
            l = min(b[0] for b in hit)
            tp = min(b[1] for b in hit)
            r = max(b[0] + b[2] for b in hit)
            bt = max(b[1] + b[3] for b in hit)
            return [(l + r) // 2, (tp + bt) // 2]
    l, tp, ww, hh = it["box"]
    n = max(1, len(nline))
    x0 = l + ww * (i / n)
    x1 = l + ww * ((i + len(nwant)) / n)
    return [int(round((x0 + x1) / 2)), tp + hh // 2]


def find_text(box, want, exact=False, min_score=0.45, hwnd=None, engine=None):
    """在一块区域里找文字：返回 (命中项 list, meta)。exact=True 要整行相等，否则包含。
    比较前统一去空白，所以「新会话」能对上 OCR 的「新 会 话」。
    命中项的 center 已按目标词在行内的位置换算，可以直接当落点用。"""
    items, meta = ocr_box(box, min_score=min_score, hwnd=hwnd, engine=engine)
    if items is None:
        return None, meta
    nwant, _ = _norm(str(want or "").strip())
    if not nwant:
        return [], meta
    hits = []
    for it in items:
        nline, _ = _norm(it["text"])
        ok = (nline == nwant) if exact else (nwant in nline)
        if not ok:
            continue
        it2 = dict(it)
        if nline != nwant:
            it2["center"] = _sub_center(it, want)
            it2["sub"] = {"row": it["text"], "at": nline.find(nwant), "of": len(nline)}
        hits.append(it2)
    return hits, meta


def _win_box(title):
    import 目标 as T
    w, why = T.pick_window(title or "")
    if not w:
        return None, why
    l, t, ww, hh = w["rect"]          # pick_window 给的是 [左,上,宽,高]，这里统一成 [左,上,右,下]
    return [int(l), int(t), int(l) + int(ww), int(t) + int(hh)], None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--window", default="")
    ap.add_argument("--hwnd", type=int, default=0)
    ap.add_argument("--rect", default="")
    ap.add_argument("--text", default="")
    ap.add_argument("--exact", action="store_true")
    ap.add_argument("--min-score", type=float, default=0.45)
    ap.add_argument("--engine", default="auto", choices=["auto", "windows", "rapid"])
    a = ap.parse_args()
    if a.rect:
        box = [int(x) for x in a.rect.split(",")]
    elif a.window:
        box, err = _win_box(a.window)
        if not box:
            print(json.dumps({"ok": False, "why": err}, ensure_ascii=False))
            return 1
        if not a.hwnd:                     # 按窗口截（被遮挡/出屏也读得到），别退回整屏
            try:
                import 目标 as _T
                _w2, _ = _T.pick_window(a.window)
                a.hwnd = int((_w2 or {}).get("hwnd") or 0)
            except Exception:
                a.hwnd = 0
    else:
        print(json.dumps({"ok": False, "why": "要 --window 或 --rect"}, ensure_ascii=False))
        return 2
    eng = None if a.engine == "auto" else a.engine
    if a.text:
        hits, meta = find_text(box, a.text, exact=a.exact, min_score=a.min_score, engine=eng, hwnd=a.hwnd or None)
        if hits is None:
            print(json.dumps({"ok": False, "why": meta}, ensure_ascii=False))
            return 1
        print(json.dumps({"ok": bool(hits), "n": len(hits), "hits": hits[:8], "meta": meta,
                          "box": box}, ensure_ascii=False))
        return 0 if hits else 9
    items, meta = ocr_box(box, min_score=a.min_score, engine=eng, hwnd=a.hwnd or None)
    if items is None:
        print(json.dumps({"ok": False, "why": meta}, ensure_ascii=False))
        return 1
    print(json.dumps({"ok": True, "box": box, "meta": meta, "items": items[:40]},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
