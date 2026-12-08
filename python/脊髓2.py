# 脊髓2.py —— 融合定位：模板 → 几何 → 检测器（三源合并，输出带来源与分数）
# 用法: python 脊髓2.py locate --kind input_box [--tpl 模板.png] [--json]
import os
import re, sys, json, time, importlib.util
import numpy as np, cv2
from PIL import ImageGrab
BASE = r"D:\嘎嘎大鱼"
HERE = os.path.dirname(os.path.abspath(__file__))
W = os.path.join(BASE, "训练", "ui-detect", "det", "runs", "ui3", "weights", "best.pt")
SHOTS = os.path.join(BASE, "训练", "ui-detect", "shots", "_手眼")
KIND2CLS = {"input_box": 0, "overlay": 1}
_m = None

def imp(name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(HERE, name + ".py"))
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m); return m

def grab():
    """内存截图（BGR），不落盘——落盘一张 2560x1440 PNG 要 ~1 秒，是之前 1.3s 的主因"""
    im = ImageGrab.grab(all_screens=True)
    return cv2.cvtColor(np.array(im), cv2.COLOR_RGB2BGR)

def grab_rect(wr):
    """只截一块（前台窗口）并返回 (BGR, (ox, oy))——2026-11-19：整屏检测 8.7s 的瓶颈就在面积"""
    im = ImageGrab.grab(all_screens=True)
    x, y, w, h = [int(v) for v in wr]
    x = max(0, x); y = max(0, y)
    arr = cv2.cvtColor(np.array(im.crop((x, y, x + w, y + h))), cv2.COLOR_RGB2BGR)
    return arr, (x, y)


def hwnd_by_title(title):
    """按标题片段找顶层窗口 hwnd（2026-11-19：用于 PrintWindow 抓被遮挡窗口）"""
    import ctypes
    from ctypes import wintypes
    u = ctypes.windll.user32
    u.SetProcessDPIAware()
    found = []
    EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(hwnd, lparam):
        if u.IsWindowVisible(hwnd):
            n = u.GetWindowTextLengthW(hwnd)
            if n:
                buf = ctypes.create_unicode_buffer(n + 1)
                u.GetWindowTextW(hwnd, buf, n + 1)
                if title.lower() in buf.value.lower():
                    found.append(hwnd)
        return True
    u.EnumWindows(EnumProc(cb), 0)
    return found[0] if found else None


def grab_printwindow(title):
    """PrintWindow 抓窗口自身内容：被别的窗口压住也能拿到（不依赖前台）"""
    import importlib.util as _il
    hwnd = hwnd_by_title(title)
    if not hwnd:
        return None, None, None
    spec = _il.spec_from_file_location("wincap", r"D:\嘎嘎大鱼\工具\_归档\win_cap.py")
    wc = _il.module_from_spec(spec); spec.loader.exec_module(wc)
    got = wc.grab(hwnd)
    if not got:
        return None, None, None
    img, ok = got
    if not ok:
        return None, None, None
    import ctypes
    from ctypes import wintypes
    u = ctypes.windll.user32
    r = wintypes.RECT(); u.GetWindowRect(hwnd, ctypes.byref(r))
    arr = cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR)
    return arr, (r.left, r.top), hwnd


def downscale(arr, fx=0.5):
    """几何扫描对分辨率不敏感，缩小一半再扫，快 3-4 倍（2026-11-19）"""
    small = cv2.resize(arr, None, fx=fx, fy=fx, interpolation=cv2.INTER_AREA)
    return small, (1.0 / fx)


def cap():
    os.makedirs(SHOTS, exist_ok=True)
    p = os.path.join(SHOTS, "_sy2.png")
    ImageGrab.grab(all_screens=True).save(p)
    return p

def rd(p): return cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)

def from_template(tpl_path, img_path):
    he = imp("手眼")
    r = he.locate(img_path, tpl_path, 0.8, "color")
    if r.get("ok"): return [{"box": r["box"], "score": r.get("score"), "src": "template_color"}]
    r = he.locate(img_path, tpl_path, 0.85, "edge")
    if r.get("ok"): return [{"box": r["box"], "score": r.get("score"), "src": "template_edge"}]
    return []

def from_geom(kind, img_path, img_arr=None):
    hq = imp("启发"); img = img_arr if img_arr is not None else rd(img_path)
    if kind == "input_box": c = hq.find_input_box(img)
    elif kind == "overlay": c = [b[:4] for b in (hq.find_overlay(img) or [])]
    elif kind == "close_btn": c = hq.find_close_btn(img, (hq.find_overlay(img) or [[0,0,1,1]])[0][:4])
    else: c = []
    return [{"box": list(b), "score": None, "src": "geometry"} for b in (c or [])]

def from_det(kind, img_path=None, conf=0.25, img_arr=None):
    global _m
    if kind not in KIND2CLS or not os.path.exists(W): return []
    if _m is None:
        from ultralytics import YOLO
        _m = YOLO(W)
    img = img_arr if img_arr is not None else rd(img_path)
    res = _m.predict(img, imgsz=640, conf=conf, verbose=False, device=0)[0]
    out = []
    for b in res.boxes:
        if int(b.cls.item()) != KIND2CLS[kind]: continue
        x, y, w, h = [float(v) for v in b.xywh[0]]
        out.append({"box": [round(x - w / 2), round(y - h / 2), round(w), round(h)],
                    "score": round(float(b.conf.item()), 3), "src": "detector"})
    out.sort(key=lambda z: -z["score"])
    return out

OMNI = r"E:\models\OmniParser-v2\icon_detect\model.pt"
_mi = None

def from_icons(img_arr=None, conf=0.25, want=40):
    """OmniParser icon_detect：找「能点的图标/按钮」（我们自训检测器没有这一类）"""
    global _mi
    if not os.path.exists(OMNI): return []
    if _mi is None:
        from ultralytics import YOLO
        _mi = YOLO(OMNI)
    arr = img_arr if img_arr is not None else grab()
    res = _mi.predict(arr, imgsz=640, conf=conf, verbose=False, device=0)[0]
    out = []
    for b in res.boxes:
        x, y, w, h = [float(v) for v in b.xywh[0]]
        out.append({"box": [round(x-w/2), round(y-h/2), round(w), round(h)],
                    "score": round(float(b.conf.item()), 3), "src": "omni_icon"})
    out.sort(key=lambda z: -z["score"])
    return out[:want]

def perceive(seconds=3.0, every=0.25, kind=None):
    """实时定位感知：连续抓帧+检测，用 IoU 做跨帧跟踪，返回每个目标的轨迹。
    这就是「边看边知道它在哪」，不是每次现找一次。"""
    kinds = [kind] if kind else ["input_box", "overlay"]
    use_icons = ("icon" in kinds)
    t_end = time.time() + float(seconds)
    tracks = []          # [{id, kind, boxes:[{t, box}], score}]
    frames = 0
    while time.time() < t_end:
        t0 = time.time()
        arr = grab()
        frames += 1
        found = []
        for k in kinds:
            if k == "icon":
                for c in from_icons(img_arr=arr, want=25):
                    found.append((k, c))
            else:
                for c in from_det(k, None, img_arr=arr):
                    found.append((k, c))
        for k, c in found:
            box = c["box"]
            best, best_iou = None, 0.3
            for tr in tracks:
                if tr["kind"] != k: continue
                last = tr["boxes"][-1]["box"]
                i = _iou(box, last)
                if i > best_iou: best, best_iou = tr, i
            if best is None:
                tracks.append({"id": "t%d" % (len(tracks) + 1), "kind": k,
                               "boxes": [{"t": round(time.time() - t0, 2), "box": box}],
                               "score": c.get("score")})
            else:
                best["boxes"].append({"t": round(time.time() - t0, 2), "box": box})
                best["score"] = max(best.get("score") or 0, c.get("score") or 0)
        time.sleep(max(0.0, every - (time.time() - t0)))
    return {"ok": True, "seconds": seconds, "frames": frames,
            "tracks": [{"id": t["id"], "kind": t["kind"], "seen": len(t["boxes"]),
                        "score": t["score"], "last_box": t["boxes"][-1]["box"],
                        "moved": (t["boxes"][0]["box"] != t["boxes"][-1]["box"])} for t in tracks][:30]}

def _iou(a, b):
    x1, y1 = max(a[0], b[0]), max(a[1], b[1]); x2, y2 = min(a[0]+a[2], b[0]+b[2]), min(a[1]+a[3], b[1]+b[3])
    inter = max(0, x2-x1) * max(0, y2-y1)
    return inter / float(a[2]*a[3] + b[2]*b[3] - inter + 1e-9)

def locate(kind=None, tpl=None, img_path=None, want=3, window=None, models=None):
    """优先级（2026-11-18 23:4x 改）：模板 → 检测器(conf>=0.5) → 几何。
    几何只在检测器没给或给得弱时才跑——它比模型慢 100 倍以上。
    2026-11-22（控制台 v2）：models={"ui_detect":bool,"omni_icon":bool} 可在线关掉模型，
    关掉后只剩模板/几何/UIA 兜底，每次请求生效，不用重启 8811。"""
    if isinstance(models, dict):
        use_det = bool(models.get("ui_detect", True))
        use_icons = bool(models.get("omni_icon", True))
    else:
        use_det = True if models is None else bool(models)
        use_icons = use_det
    off = (0, 0)
    _pw_done = False
    # 2026-11-19（测试员乙）：--window 写了不存在的名字时，禁止静默退到前台窗口并报 ok=true
    if window and window != "@fg" and hwnd_by_title(window) is None:
        return {"img": None, "kind": kind, "tpl": tpl, "ok": False,
                "why": "找不到窗口「%s」：名字写错或窗口已关（不会退到前台窗口）" % window,
                "used": ["window_not_found"], "candidates": []}
    if window and window != "@fg":
        # 同名多窗口时明确报出来，别默默取第一个（测试员甲实测两个记事本并存）
        import ctypes
        from ctypes import wintypes as _wt
        _u = ctypes.windll.user32
        _hits = []
        _EP = ctypes.WINFUNCTYPE(_wt.BOOL, _wt.HWND, _wt.LPARAM)
        def _cb(h, l):
            if _u.IsWindowVisible(h):
                n = _u.GetWindowTextLengthW(h)
                if n:
                    b = ctypes.create_unicode_buffer(n + 1)
                    _u.GetWindowTextW(h, b, n + 1)
                    if window.lower() in b.value.lower():
                        _hits.append(b.value)
            return True
        _u.EnumWindows(_EP(_cb), 0)
        if len(_hits) > 1:
            return {"img": None, "kind": kind, "tpl": tpl, "ok": False,
                    "why": "窗口名「%s」命中 %d 个，请写更精确的名字" % (window, len(_hits)),
                    "used": ["ambiguous_window"], "candidates": [], "matches": _hits[:5]}
        # 2026-11-19：先用 PrintWindow 抓窗口自身内容（被遮挡也行），失败再退回屏幕裁图
        _arr, _off, _hwnd = grab_printwindow(window)
        if _arr is not None:
            arr, off = _arr, _off
            window = window + "(printwindow)"
            _pw_done = True
    if not _pw_done and window == "@fg":
        # 直接用前台窗口的矩形（标题可能为空，比如 Qt/自绘窗口）
        try:
            import ctypes
            from ctypes import wintypes
            u = ctypes.windll.user32
            u.SetProcessDPIAware()
            h = u.GetForegroundWindow()
            rc = wintypes.RECT()
            u.GetWindowRect(h, ctypes.byref(rc))
            arr, off = grab_rect((rc.left, rc.top, rc.right - rc.left, rc.bottom - rc.top))
            window = "@fg"
        except Exception:
            arr = grab()
    elif window and not _pw_done:
        try:
            probe = imp("探针")
            wr = probe.win_rect(window)
        except Exception:
            wr = None
        if wr:
            arr, off = grab_rect(wr)
        else:
            # 找不到那个窗口（隐藏/已关）→ 退回前台窗口矩形，别扫全屏
            try:
                import ctypes
                from ctypes import wintypes
                u = ctypes.windll.user32
                u.SetProcessDPIAware()
                h = u.GetForegroundWindow()
                rc = wintypes.RECT()
                u.GetWindowRect(h, ctypes.byref(rc))
                if rc.right - rc.left > 50 and rc.bottom - rc.top > 50:
                    arr, off = grab_rect((rc.left, rc.top, rc.right - rc.left, rc.bottom - rc.top))
                else:
                    arr = grab()
            except Exception:
                arr = grab()
    elif not _pw_done:
        arr = grab()
    import os as _os
    if _os.environ.get("_DBG_CAP"):
        print("DBG _pw_done=%s window=%r arr=%s off=%s" % (_pw_done, window, getattr(arr, "shape", None), off), flush=True)
    p = img_path or None      # 只有走模板时才需要落盘
    cands = []
    src_note = []
    if tpl:
        # 2026-11-20 红队：给了 window 时 arr 是「窗口裁图」，但 from_template 原来去吃 cap()（整屏），
        # 坐标系不一致 → 再加一次 off 就成了双加偏移（真值 45,215 返回 122,247）。
        # 现在把已裁好的 arr 落盘给它，保证两边同一坐标系，off 只加一次。
        _tp = p
        if not _tp and arr is not None:
            try:
                import tempfile as _tf
                _tp = _os.path.join(_tf.gettempdir(), "_jisui2_cap.png")
                import cv2 as _cv
                _cv.imwrite(_tp, arr)
            except Exception:
                _tp = None
        tc = from_template(tpl, _tp or cap())
        if tc:
            cands += tc; src_note.append("template")
    if kind:
        dc = from_det(kind, None, img_arr=arr) if use_det else []
        strong = [c for c in dc if (c.get("score") or 0) >= 0.5]
        if strong:
            cands += strong; src_note.append("detector")
        else:
            small, k = downscale(arr, 0.5)
            gc = from_geom(kind, None, img_arr=small)
            for c in gc:
                b = c.get("box")
                if b: c["box"] = [int(b[0]*k), int(b[1]*k), int(b[2]*k), int(b[3]*k)]
            cands += gc; src_note.append("geometry@0.5")
            if dc: cands += dc[:1]; src_note.append("detector_weak")
    # 2026-11-19：按 kind 过滤——输入框本来就又宽又扁（不能当容器否掉），按钮类才要叶子尺寸
    if kind and cands:
        try:
            _h, _w = arr.shape[:2]
            if kind == 'input_box':
                # 2026-11-19（测试员乙）：查找栏这类正常输入框没那么宽，硬卡 30% 会全排掉
                _minw = max(120, _w * 0.12)
                cands = [c for c in cands if 20 <= (c['box'][3] or 0) <= 200 and (c['box'][2] or 0) >= _minw]
                src_note.append('input_box_rule')
            else:
                lim = _w / 3.0
                small2 = [c for c in cands if (c['box'][2] or 0) <= lim]
                if small2:
                    cands = small2
                    src_note.append('leaf_filter')
                else:
                    cands = []
                    src_note.append('rejected_container_only')
        except Exception:
            pass

    # 2026-11-19（测试员乙）：本地窗口的输入框（查找栏/编辑框）检测器根本没见过 → 用 UIA 的 Edit 控件兜底
    if kind == 'input_box' and not cands:
        try:
            import uiautomation as _ua2
            _ua2.SetGlobalSearchTimeout(0.8)
            _hw = hwnd_by_title((window or "").replace("(printwindow)", ""))
            if _hw:
                _win2 = _ua2.ControlFromHandle(_hw)
                _edits = []
                for _ctl in _win2.GetChildren():
                    try:
                        if _ctl.ControlTypeName == 'EditControl':
                            _edits.append(_ctl)
                        else:
                            for _sub in _ctl.GetChildren():
                                if _sub.ControlTypeName == 'EditControl':
                                    _edits.append(_sub)
                    except Exception:
                        pass
                for _e in _edits[:4]:
                    _r2 = _e.BoundingRectangle
                    if _r2 is None or _r2.width() < 40 or _r2.height() < 15:
                        continue
                    cands.append({"box": [_r2.left - off[0], _r2.top - off[1], _r2.width(), _r2.height()],
                                  "score": 0.85, "src": "uia_edit", "role": "EditControl",
                                  "text": (_e.Name or "").strip()[:60]})
                if cands:
                    src_note.append("uia_edit")
        except Exception:
            pass
    # 2026-11-19（测试员甲）：PrintWindow 图尺寸对、内容也在，但检测器召回低于屏幕裁图
    # （同窗口 printwindow 0 个 vs 屏幕裁图 1 个 score 0.706）→ 检测不到时回退屏幕裁图重试一次
    _cap_src = "printwindow" if _pw_done else ("screen" if window else "fullscreen")
    if kind and not cands and _pw_done and use_det:
        try:
            _probe = imp("探针")
            _wr = _probe.win_rect(window.replace("(printwindow)", ""))
        except Exception:
            _wr = None
        # 只在目标窗口处于前台时回退：被别的窗口盖住时，屏幕裁图截到的是盖住它的那个窗口
        _fg_ok = False
        try:
            import ctypes as _ct
            _u2 = _ct.windll.user32
            _hw = hwnd_by_title(window.replace("(printwindow)", ""))
            _fg_ok = bool(_hw) and _u2.GetForegroundWindow() == _hw
        except Exception:
            _fg_ok = False
        if _wr and _fg_ok:
            _arr2, _off2 = grab_rect(_wr)
            _dc2 = from_det(kind, None, img_arr=_arr2)
            _ok2 = [c for c in _dc2 if (c.get("score") or 0) >= 0.5]
            if _ok2:
                for c in _ok2:
                    b = c.get("box")
                    # 统一成「窗口内坐标」，后面还要统一加 off
                    if b: c["box"] = [b[0] - off[0], b[1] - off[1], b[2], b[3]]
                cands += _ok2
                src_note.append("printwindow_fallback_screen")
                _cap_src = "printwindow+screen"
        elif _wr and not _fg_ok:
            src_note.append("fallback_skipped_not_foreground")
    def iou(a, b):
        x1, y1 = max(a[0], b[0]), max(a[1], b[1]); x2, y2 = min(a[0] + a[2], b[0] + b[2]), min(a[1] + a[3], b[1] + b[3])
        inter = max(0, x2 - x1) * max(0, y2 - y1)
        return inter / float(a[2] * a[3] + b[2] * b[3] - inter + 1e-9)
    keep = []
    for c in sorted(cands, key=lambda z: -(z["score"] if z["score"] is not None else 0.5)):
        if not any(iou(c["box"], k["box"]) > 0.7 for k in keep): keep.append(c)
    # 2026-11-19：给候选补语义（role + 文本）——只给 box 没有意义，判断点哪个还得靠猜
    try:
        import uiautomation as _ua
        _ua.SetGlobalSearchTimeout(0.5)
        for c in keep:
            b = c.get("box") or [0, 0, 0, 0]
            try:
                ctl = _ua.ControlFromPoint(int(b[0] + b[2] / 2), int(b[1] + b[3] / 2))
                if ctl is not None:
                    c["role"] = ctl.ControlTypeName or ""
                    c["text"] = (ctl.Name or "").strip()[:60]
            except Exception:
                pass
            c.setdefault("role", "")
            c.setdefault("text", "")
    except Exception:
        pass
    if off != (0, 0):
        for c in keep:
            b = c.get("box")
            if b: c["box"] = [b[0] + off[0], b[1] + off[1], b[2], b[3]]
    res = {"img": p, "kind": kind, "tpl": tpl, "ok": bool(keep), "used": src_note,
            "window": window, "offset": list(off), "candidates": keep[:want],
            "models": {"ui_detect": use_det, "omni_icon": use_icons},
            "size": {"w": int(arr.shape[1]), "h": int(arr.shape[0])},
            "coord": "capture_hw=[高,宽]（numpy shape，不是[宽,高]）；offset=窗口左上角屏幕坐标；candidates[].box 已加 offset，是屏幕物理像素（150% 缩放，物理=逻辑×1.4988）；点中心 = box[0]+box[2]/2, box[1]+box[3]/2", "capture": list(arr.shape[:2]), "capture_src": _cap_src}
    if not keep and kind:
        # 2026-11-19：两类手段都没命中时给出明确原因，别让我再猜「是不是被挡住了」
        _cls = ""
        try:
            import ctypes as _c3
            _h3 = hwnd_by_title((window or "").replace("(printwindow)", ""))
            if _h3:
                _b3 = _c3.create_unicode_buffer(256)
                _c3.windll.user32.GetClassNameW(_h3, _b3, 256)
                _cls = _b3.value
        except Exception:
            _cls = ""
        if _cls and any(k in _cls for k in ("Notepad", "ApplicationFrameWindow", "WinUIDesktopWin32WindowClass")):
            res["why"] = "本地窗口里没检测到符合输入框尺寸的控件（这类窗口可用 elements --window <名> 看 UIA 控件清单）"
        else:
            res["why"] = "检测器和几何都没命中（网页/Electron 界面建议改用 CDP 读 DOM）"
    return res
def locate_text(text, window=None, want=3, fuzzy=0.6):
    """2026-11-19：按文字找元素——Windows 自带 OCR（离线/免费/中文），返回屏幕坐标的框"""
    import importlib.util as _il
    arr, off, hwnd = (None, None, None)
    if window and window != "@fg":
        arr, off, hwnd = grab_printwindow(window)
    if arr is None:
        arr = grab(); off = (0, 0)
    from PIL import Image
    im = Image.fromarray(arr[:, :, ::-1])
    spec = _il.spec_from_file_location("win_ocr", r"D:\嘎嘎大鱼\工具\win_ocr.py")
    oc = _il.module_from_spec(spec); spec.loader.exec_module(oc)
    lines = oc.ocr_pil(im)
    def norm(s):
        return re.sub(r"[\s\u3000]", "", s or "")
    tgt = norm(text)
    cands = []
    for l in lines:
        lt = norm(l.get("text") or "")
        if not lt:
            continue
        score = 1.0 if tgt and tgt in lt else 0.0
        if score == 0.0 and tgt and lt:
            import difflib
            score = difflib.SequenceMatcher(None, tgt, lt).ratio()
        if score >= fuzzy:
            cands.append({"box": [l["x"] + off[0], l["y"] + off[1], l["w"], l["h"]],
                          "score": round(score, 3), "text": l.get("text"), "src": "ocr"})
    cands.sort(key=lambda c: -c["score"])
    res = {"kind": "text", "text": text, "ok": bool(cands), "window": window,
           "offset": list(off or (0, 0)), "candidates": cands[:want],
           "size": {"w": int(arr.shape[1]), "h": int(arr.shape[0])},
            "coord": "capture_hw=[高,宽]（numpy shape，不是[宽,高]）；offset=窗口左上角屏幕坐标；candidates[].box 已加 offset，是屏幕物理像素（150% 缩放，物理=逻辑×1.4988）；点中心 = box[0]+box[2]/2, box[1]+box[3]/2", "capture": list(arr.shape[:2]), "capture_src": "printwindow" if hwnd else "screen",
           "ocr_lines": len(lines)}
    if not cands:
        res["why"] = "OCR 里没有匹配「%s」的文字（共 %d 行）" % (text, len(lines))
    return res


def main():
    kind = None; tpl = None
    if "--kind" in sys.argv: kind = sys.argv[sys.argv.index("--kind") + 1]
    winarg = sys.argv[sys.argv.index("--window") + 1] if "--window" in sys.argv else None
    if "--tpl" in sys.argv: tpl = sys.argv[sys.argv.index("--tpl") + 1]
    t0 = time.time()
    if "--text" in sys.argv:
        txt = sys.argv[sys.argv.index("--text") + 1]
        r = locate_text(txt, window=winarg)
        print(json.dumps(r, ensure_ascii=False))
        return
    r = locate(kind, tpl, window=winarg, models=(False if "--no-model" in sys.argv else None))
    r["ms"] = int((time.time() - t0) * 1000)
    print(json.dumps(r, ensure_ascii=False))
    return 0 if r["ok"] else 1

if __name__ == "__main__": sys.exit(main())