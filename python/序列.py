# 序列.py —— 连续操作：按步骤跑「找→过闸→动→验」，每步重新定位（画面变了也不怕）
# 用法: python 序列.py steps.json
# 步骤格式: [{"click":"模板路径"},{"wait":1.0},{"stable":true},{"key":"^v"},{"expect_change":true}]
import sys, os, json, time, subprocess
import os as _os, sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
try:
    import 本地鉴权  # noqa: F401  （给访问 :8811 的请求自动加 token，服务开 SPINE_AUTH=on 时必需）
except Exception:
    pass
import numpy as np, cv2
from PIL import ImageGrab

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

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = r"D:\嘎嘎大鱼"
SHOTS = os.path.join(BASE, "训练", "ui-detect", "shots", "_手眼")
PY = r"C:\Users\28579\AppData\Local\Programs\Python\Python311\python.exe"
NO_WIN = 0x08000000

def log(m): print(m, flush=True)

# ==== 恢复链（2026-11-28 recovery）：失败分类→策略→放弃，失败路径接上 恢复.py ====
try:
    import 恢复 as _恢复
except Exception:
    _恢复 = None
try:
    import 编译 as _编译
except Exception:
    _编译 = None


def _recover_attach(r, i, name, st_text, tr, evidence_path="", target=None):
    """把恢复链判定（分类/策略/放弃）附到失败回执 r 上（原地改）。target 是定位目标短名。"""
    if _恢复 is None:
        return
    cls = _恢复.classify(r)
    # 计数只由 恢复.drive 做（它负责重试与放弃）；这里再记一次会让同目标失败被算成 2 次，
    # 真机上表现为「第一次失败就直接放弃、一次重试都没有」（2026-11-28 18:05 实测踩到）。
    pol = _恢复.retry_policy(cls, name, st_text)
    r["recovery"] = _恢复.receipt(
        cls, ok=False,
        reason=r.get("why") or r.get("note") or "失败",
        next=" → ".join(pol["plan"]),
        evidence_path=evidence_path or r.get("evidence_dir") or "",
        human_required=pol["human_required"],
        target=target, step=i, kind=name, tracker=tr)


def _fail(results, i, r, name, st, tr, evidence_path=""):
    """序列失败收口：附恢复回执 → 入 results → 记日志 → 返回断点。不改变「首次失败即停」语义。"""
    if tr is not None:
        st_text = json.dumps(st, ensure_ascii=False) if isinstance(st, dict) else str(st)
        target = None
        if isinstance(st, dict):
            target = st.get("click") or st.get("click_kind") or st.get("do") or name
        _recover_attach(r, i, name, st_text, tr, evidence_path, target)
    results.append(r)
    log(json.dumps(r, ensure_ascii=False))
    return results, i

def diff_ratio(a, b, pixel_thresh=12):
    """两张图的变化像素占比；任一为空或尺寸不同 → 1.0（保守判为有变化）"""
    if a is None or b is None:
        return 1.0
    if getattr(a, "shape", None) != getattr(b, "shape", None):
        return 1.0
    d = np.abs(a.astype(np.int16) - b.astype(np.int16)).max(axis=2)
    return float((d > pixel_thresh).mean())


def changed_coarse_paths(a_path, b_path, pixel_thresh=12, ratio_thresh=0.01):
    """路径版「有没有变」：桌面上一直有别的窗口在动，静止两帧也有 ~0.28% 差别，阈值取 1%。
       要判「点对了」请用 点到位.py --expect，别用这个。"""
    if not a_path or not b_path:
        return True
    try:
        a = cv2.imdecode(np.fromfile(a_path, dtype=np.uint8), cv2.IMREAD_COLOR)
        b = cv2.imdecode(np.fromfile(b_path, dtype=np.uint8), cv2.IMREAD_COLOR)
    except Exception:
        return True
    if a is None or b is None or a.shape != b.shape:
        return True
    d = np.abs(a.astype(np.int16) - b.astype(np.int16)).max(axis=2)
    return bool((d > pixel_thresh).mean() > ratio_thresh)


def changed_coarse(a, b, pixel_thresh=12, ratio_thresh=0.002, min_pixels=24):
    """粗判「有没有变」：占比过阈 或 变化的像素数≥24（小目标也能被抓到）。
       注意这是**粗信号**，要判定「点对了」请用 点到位.py --expect。"""
    if a is None or b is None or getattr(a, "shape", None) != getattr(b, "shape", None):
        return True
    d = np.abs(a.astype(np.int16) - b.astype(np.int16)).max(axis=2)
    mask = (d > pixel_thresh)
    return bool(mask.mean() > ratio_thresh or int(mask.sum()) >= min_pixels)



# ==== 2026-11-27：effect 观察（与 弧.py 25.18 同一套口径：灰度差 >16 的像素个数）====
# 为什么不用整屏哈希/占比：光标闪烁、桌宠、别的窗口都会动；只看「动作前定死的那块区域」才判得准。
_EFFECT_ON = os.environ.get("SPINE_EFFECT", "1") != "0"
_EFFECT_PX = int(os.environ.get("SPINE_EFFECT_PX", "120") or 120)


def _imread(path):
    if not path:
        return None
    try:
        return cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)
    except Exception:
        return None


def _fg_box():
    """前台窗口矩形（屏幕物理像素）；取不到返回 None"""
    try:
        import ctypes
        from ctypes import wintypes
        u = ctypes.windll.user32
        h = u.GetForegroundWindow()
        if not h:
            return None
        rc = wintypes.RECT()
        if not u.GetWindowRect(h, ctypes.byref(rc)):
            return None
        return (rc.left, rc.top, rc.right, rc.bottom)
    except Exception:
        return None


def _pt_box(pt, half_w=80, half_h=60):
    if not pt:
        return None
    x, y = int(pt[0]), int(pt[1])
    return (x - half_w, y - half_h, x + half_w, y + half_h)


def _diff_px(a, b, box=None, pixel_thresh=16):
    """两张图的灰度差 >pixel_thresh 的像素个数；box=(l,t,r,b) 区域，None=整图。
       任一张读不出、尺寸不一致 → None（unknown，不当成失败）"""
    if a is None or b is None:
        return None
    if box:
        h, w = a.shape[:2]
        l, t, r, btm = [int(v) for v in box]
        l, t = max(0, l), max(0, t)
        r, btm = min(w, r), min(h, btm)
        if r - l < 8 or btm - t < 8:
            return None
        a = a[t:btm, l:r]
        b = b[t:btm, l:r]
    if a.shape != b.shape or a.size == 0:
        return None
    if a.ndim == 3:
        a = cv2.cvtColor(a, cv2.COLOR_BGR2GRAY)
        b = cv2.cvtColor(b, cv2.COLOR_BGR2GRAY)
    d = np.abs(a.astype(np.int16) - b.astype(np.int16))
    return int((d > pixel_thresh).sum())


def _effect_value(before_img, after_img, pt, need_px=None):
    """返回 (effect, px)；region 与 reason 由调用方补。effect ∈ screen/none/unknown"""
    box = _pt_box(pt) or _fg_box()
    px = _diff_px(before_img, after_img, box)
    if px is None:
        return "unknown", None
    return ("screen" if px >= (need_px or _EFFECT_PX) else "none"), px
# ==== effect 观察结束 ====

def cap():
    os.makedirs(SHOTS, exist_ok=True)
    p = os.path.join(SHOTS, time.strftime("%Y%m%d"), time.strftime("%H%M%S") + "-seq.png")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    ImageGrab.grab(all_screens=True).save(p)
    return p

def ahash(p):
    out = subprocess.run([PY, os.path.join(HERE, "脊髓.py"), "hash", p], capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=NO_WIN)
    try: return json.loads(out.stdout).get("hash")
    except Exception: return None

def gate():
    """返回 (ok, why)。why 取 动作.ps1 probe 打出来的后半句，失败时能说清是谁在拦。"""
    out = subprocess.run(["pwsh", "-NoProfile", "-STA", "-File", os.path.join(HERE, "动作.ps1"), "-Action", "probe"], capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=NO_WIN)
    blob = (out.stdout or "") + (out.stderr or "")
    ok = "gate ok=True" in blob
    why = ""
    for ln in blob.splitlines():
        if "gate ok=" in ln:
            why = ln.split("gate ok=", 1)[1].strip()
            break
    return ok, why


def wait_gate(timeout=6.0):
    """连续动作里，上一步是我自己注入的输入，会让「她刚动过」在几秒内为真。
       这里不立刻判失败，而是最多等 timeout 秒（每 0.4s 探一次），超时再报，并把最后一次的 why 带回去。"""
    t0 = time.time()
    why = ""
    while True:
        ok, why = gate()
        if ok:
            return True, why
        if time.time() - t0 >= timeout:
            return False, why
        time.sleep(0.4)

def act(*args):
    out = subprocess.run(["pwsh", "-NoProfile", "-STA", "-File", os.path.join(HERE, "动作.ps1")] + list(args), capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=NO_WIN)
    return out.returncode == 0, ((out.stdout or "") + (out.stderr or "")).strip()[-200:]

def locate(tpl):
    out = subprocess.run([PY, os.path.join(HERE, "手眼.py"), "see", tpl], capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=NO_WIN)
    try:
        for line in (out.stdout or "").splitlines():
            line = line.strip()
            if line.startswith("{"): return json.loads(line)
    except Exception: pass
    return {"ok": False}

def _run_once(steps, base=0, tr=None):
    # 模式：显式 --careful 或清单里出现 gate/发布类 run → 自动 careful（多重验证）
    careful_flags = [s.get("mode") == "careful" or ("gate" in s) or ("run" in s and "投稿" in str(s.get("run"))) for s in steps]
    careful = ("--careful" in sys.argv) or any(careful_flags)
    if base == 0:
        if careful: print("模式：careful（含门禁/投稿/显式要求）", flush=True)
        else: print("模式：fast", flush=True)
    moved = 0; results = []
    _plan = []
    _tr = tr if tr is not None else (_恢复.Tracker() if _恢复 else None)
    for idx, st in enumerate(steps, 1):
        i = base + idx
        name = list(st.keys())[0]
        t0 = time.time()
        # 2026-11-22：急停开关——序列每步前先看 STOP 文件（和 弧.py / 脊髓统.py 同一套开关）
        if os.path.exists(os.path.join(HERE, "STOP")):
            r = {"step": i, "kind": name, "ok": False, "stopped": True,
                 "why": "STOP 文件存在：序列停下（删掉 工具\界面反射\STOP 恢复）"}
            return _fail(results, i, r, name, st, _tr)
        _gok, _gwhy = wait_gate(6.0 if i > 1 else 0.0)
        if not _gok:
            r = {"step": i, "kind": name, "ok": False,
                 "why": "闸门不过（等了 6 秒）：" + (_gwhy or "她还在动键鼠，或允许操作关了")}
            return _fail(results, i, r, name, st, _tr)
        before = cap(); h_before = ahash(before)
        _pre_img = _imread(before) if _EFFECT_ON else None
        _pt = None  # 本次动作的落点（有的话），effect 观察区优先用它
        _rect_plan = None  # 这一行要记的窗口矩形（动作级编译用）
        if "click_kind" in st:
            # 按类别定位 → 点前实时校验 → 点（这是唯一该用的「点容器」方式）
            import urllib.request
            k = st["click_kind"]
            body = json.dumps({"kind": k}).encode()
            req = urllib.request.Request("http://127.0.0.1:8811/locate2", data=body,
                                         headers={"Content-Type": "application/json"})
            loc = json.loads(urllib.request.urlopen(req, timeout=60).read().decode())
            cand = (loc.get("candidates") or [{}])[0]
            box = cand.get("box")
            if not box:
                r = {"step": i, "kind": "click_kind", "ok": False, "why": "没定位到 " + k}
                return _fail(results, i, r, name, st, _tr, evidence_path=before)
            pv = json.dumps({"seconds": 0.4, "every": 0.2}).encode()
            req2 = urllib.request.Request("http://127.0.0.1:8811/perceive", data=pv,
                                          headers={"Content-Type": "application/json"})
            tr = json.loads(urllib.request.urlopen(req2, timeout=60).read().decode())
            x, y, w, h = box
            keep = False
            for tk in tr.get("tracks", []):
                b = tk.get("last_box") or []
                if len(b) != 4: continue
                ix = max(0, min(x+w, b[0]+b[2]) - max(x, b[0])); iy = max(0, min(y+h, b[1]+b[3]) - max(y, b[1]))
                if ix * iy > 0.4 * min(w*h, b[2]*b[3]): keep = True; break
            if not keep:
                r = {"step": i, "kind": "click_kind", "ok": False, "why": "点前校验不过（目标不在跟踪里）"}
                return _fail(results, i, r, name, st, _tr, evidence_path=before)
            _pt = (x + w // 2, y + h // 2)
            ok, msg = act("-Action", "click", "-X", str(x + w // 2), "-Y", str(y + h // 2)); moved += 1
        elif "click_rel" in st:
            # 2026-11-28.23：按窗口相对位置点（端到端链用）。序列原来的 click 只吃模板名。
            import 目标 as _T
            _wt = str(st.get("window") or "")
            _w, _why = (_T.pick_window(_wt) if _wt else (None, "没给 window"))
            if not _w:
                r = {"step": i, "kind": "click_rel", "ok": False, "why": "找不到窗口：%s" % _why}
                return _fail(results, i, r, name, st, _tr, evidence_path=before)
            _l, _t0, _ww, _hh = _w["rect"]
            _rx, _ry = float(st["click_rel"][0]), float(st["click_rel"][1])
            _pt = (int(_l + _ww * _rx), int(_t0 + _hh * _ry))
            _rect_plan = list(_w["rect"])
            ok, msg = act("-Action", "click", "-X", str(_pt[0]), "-Y", str(_pt[1]))
            moved += 1
        elif "click" in st:
            r0 = locate(st["click"])
            if not r0.get("ok"):
                r = {"step": i, "kind": "click", "ok": False, "why": "没定位到模板"}
                return _fail(results, i, r, name, st, _tr, evidence_path=before)
            bx, by, bw, bh = r0["box"]
            _pt = (bx + bw // 2, by + bh // 2)
            ok, msg = act("-Action", "click", "-X", str(_pt[0]), "-Y", str(_pt[1]))
            moved += 1
        elif "move" in st:
            ok, msg = act("-Action", "move", "-X", str(st["move"][0]), "-Y", str(st["move"][1])); moved += 1
        elif "scroll" in st:
            ok, msg = act("-Action", "scroll", "-Direction", st.get("dir", "down"), "-Amount", str(st["scroll"])); moved += 1
        elif "key" in st:
            ok, msg = act("-Action", "key", "-Keys", st["key"]); moved += 1
        elif "type" in st:
            # 2026-11-28.23：打字前必须确认前台就是目标窗口。
            # 起因：目标窗被别的窗口压着，点击落到前台窗，打字也跟着落进去——那是别人的窗口。
            _wt = str(st.get("window") or "")
            if _wt:
                try:
                    import 目标 as _T2
                    _fgw, _ = _T2.pick_window("")
                except Exception:
                    _fgw = None
                _fgt = str((_fgw or {}).get("title") or "")
                if _wt.lower() not in _fgt.lower():
                    r = {"step": i, "kind": "type", "ok": False,
                         "why": "前台不是目标窗口（前台=「%s」），不往里打字" % _fgt}
                    return _fail(results, i, r, name, st, _tr, evidence_path=before)
            ok, msg = act("-Action", "type", "-Text", st["type"]); moved += 1
        elif "gate" in st:
            platform = st["gate"] or "all"
            out = subprocess.run([PY, os.path.join(HERE, "发布门禁.py"), platform], capture_output=True, text=True,
                                 encoding="utf-8", errors="replace", creationflags=NO_WIN, timeout=200)
            blob = ((out.stdout or "") + (out.stderr or "")).strip()
            expect_pass = bool(st.get("expect_pass", True))
            is_pass = ("可以发" in blob)
            ok = (out.returncode == 0) if expect_pass else (out.returncode != 0)
            msg = blob.splitlines()[-1][:120] if blob else "no output"
        elif "run" in st:
            spec = st["run"]
            script = os.path.join(HERE, spec.get("script", ""))
            args = spec.get("args", [])
            out = subprocess.run(["pwsh", "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass", "-File", script] + args,
                                 capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=NO_WIN, timeout=300)
            blob = (out.stdout or "") + (out.stderr or "")
            expect = spec.get("expect")
            ok = (out.returncode == 0) and ((expect in blob) if expect else True)
            msg = ("rc=%d " % out.returncode) + blob.strip()[-120:].replace("\n", " ")
        elif "wait" in st:
            time.sleep(float(st["wait"])); ok, msg = True, "waited"
        elif "stable" in st:
            out = subprocess.run([PY, os.path.join(HERE, "手眼.py"), "stable"], capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=NO_WIN)
            ok = "true" in (out.stdout or "").lower(); msg = "stable"
        elif "expect" in st:
            # 2026-11-28.14：expect = 这一条链自己证明「结果对不对」，不是靠人看屏幕。
            # 写法：{"expect": {"window": "计算器", "text": "显示为 7"}} 或 {"expect": {"window": "计算器", "title": "计算器"}}
            # 判据只有一条：子进程 rc==0（verify 用脊髓自己的证据链），断言失败不重试（它是判据，不是动作）。
            ex = st.get("expect") or {}
            _wtxt = str(ex.get("text") or "")
            _wwin = str(ex.get("window") or "")
            if _wtxt:
                _args = [PY, os.path.join(HERE, "脊髓统.py"), "verify", "--text", _wtxt]
                if _wwin:
                    _args += ["--window", _wwin]
                if ex.get("exact"):
                    _args += ["--exact"]
                if ex.get("by"):
                    _args += ["--by", str(ex["by"])]
                out = subprocess.run(_args, capture_output=True, text=True, encoding="utf-8",
                                     errors="replace", creationflags=NO_WIN)
                ok = (out.returncode == 0)
                _last = [l for l in (out.stdout or "").splitlines() if l.strip().startswith("{")]
                msg = (("expect 成立：看到「%s」" if ok else "expect 不成立：没看到「%s」") % _wtxt)
                if _last:
                    try:
                        _j = json.loads(_last[-1])
                        msg += "（engine=%s，where=%s）" % (_j.get("engine"), _j.get("where"))
                    except Exception:
                        pass
            elif _wwin:
                try:
                    import 目标 as _T
                    _w, _why = _T.pick_window(_wwin)
                except Exception as _e:
                    _w, _why = None, "窗口层不可用：%s" % _e
                ok = bool(_w)
                msg = ("expect 成立：窗口在（%s）" % (_w or {}).get("title")) if ok else ("expect 不成立：%s" % _why)
            else:
                ok, msg = False, "expect 需要 window 或 text"
        else:
            ok, msg = False, "未知步骤 " + name
        time.sleep(0.8)
        after = cap(); h_after = ahash(after)
        # 2026-11-20 红队 F6：整屏哈希会被别的窗口/桌宠带偏，改按变化像素占比判
        changed = changed_coarse_paths(before, after)
        # 2026-11-27（25.25）：effect 与弧同一口径——只量「动作前定死的那块区域」，把「变了多少像素」写进回执
        _eff, _eff_px = ("unknown", None)
        if _EFFECT_ON:
            _eff, _eff_px = _effect_value(_pre_img, _imread(after), _pt, st.get("effect_px"))
        _eff_region = "point" if _pt else ("fg" if _fg_box() else "none")
        expect = st.get("expect_change", None)
        good = ok and (changed if expect is True else True)
        _want_eff = st.get("expect_effect")
        # 2026-11-27（25.27）：点了但界面没变 → 可选重试（默认关，只在步骤显式写 retry_on_none 且 expect_effect=screen 时生效）
        # 2026-11-27（keeper）：重试前先重新定位——click 重 locate(template)、click_kind 重找类别；
        # 重新定位成功点新落点（refind），失败才退回原坐标（same_point）。
        _retried = 0
        _retry_modes = []
        _rtry = int(st.get("retry_on_none") or 0)
        _pt0 = _pt
        while (ok and _EFFECT_ON and _want_eff == "screen" and _eff == "none" and _rtry > 0
               and name in ("click", "click_kind") and _pt):
            _rtry -= 1; _retried += 1
            time.sleep(0.35)
            _rpt = None
            _rmode = "same_point"
            if name == "click":
                _rr = locate(st["click"])
                if _rr.get("ok") and _rr.get("box"):
                    _bx, _by, _bw, _bh = _rr["box"]
                    _rpt = (_bx + _bw // 2, _by + _bh // 2)
            else:  # click_kind：重找类别
                try:
                    import urllib.request as _ur2
                    _body2 = json.dumps({"kind": st["click_kind"]}).encode()
                    _req2 = _ur2.Request("http://127.0.0.1:8811/locate2", data=_body2,
                                         headers={"Content-Type": "application/json"})
                    _loc2 = json.loads(_ur2.urlopen(_req2, timeout=60).read().decode())
                    _box2 = ((_loc2.get("candidates") or [{}])[0]).get("box")
                    if _box2:
                        _x2, _y2, _w2, _h2 = _box2
                        _rpt = (_x2 + _w2 // 2, _y2 + _h2 // 2)
                except Exception:
                    _rpt = None
            if _rpt:
                _rmode = "refind"
                _pt = _rpt
            else:
                _pt = _pt0
            _retry_modes.append(_rmode)
            _ok2, _msg2 = act("-Action", "click", "-X", str(_pt[0]), "-Y", str(_pt[1])); moved += 1
            time.sleep(0.5)
            after = cap(); h_after = ahash(after)
            changed = changed_coarse_paths(before, after)
            _eff, _eff_px = _effect_value(_pre_img, _imread(after), _pt, st.get("effect_px"))
            if not _ok2:
                ok = False
            msg = (msg or "") + " ｜ 重试%d次(%s)后 effect=%s(%s px)" % (_retried, _rmode, _eff, _eff_px)
        if _want_eff in ("screen", "none") and _eff in ("screen", "none") and _eff != _want_eff:
            good = False
            msg = "expect_effect=%s 实际 %s(%s px)" % (_want_eff, _eff, _eff_px)
        if careful and good and name not in ("wait", "stable"):
            # 慢路多一拍：动作后再过一次闸，确认没有误触她正在用的窗口
            subprocess.run(["pwsh", "-NoProfile", "-STA", "-File", os.path.join(HERE, "动作.ps1"), "-Action", "probe"],
                           capture_output=True, creationflags=NO_WIN)
        r = {"step": i, "kind": name, "ok": good, "ms": int((time.time() - t0) * 1000), "changed": changed,
             "effect": _eff, "effect_px": _eff_px, "effect_region": _eff_region,
             "note": msg[:80], "mode": "careful" if careful else "fast", "why": ("" if good else msg[:120]),
             "retried": _retried, "retry_left": max(0, int(st.get("retry_on_none") or 0) - _retried),
             "retry_mode": _retry_modes[-1] if _retry_modes else None,
             "retry_modes": _retry_modes}
        if good and _tr is not None:
            _tr.on_success()
        if not good and _tr is not None:
            _recover_attach(r, i, name, json.dumps(st, ensure_ascii=False), _tr, evidence_path=before)
        results.append(r); log(json.dumps(r, ensure_ascii=False))
        if not good: return results, i
        _plan.append({"i": i, "kind": name, "at": _pt, "window": (st.get("window") or None), "rect": _rect_plan})
    if base == 0 and _编译 is not None and _plan:
        try:
            _编译.remember(_编译.key_of(steps), _plan)
        except Exception:
            pass
    return results, 0


def _fast_run(steps):
    """动作级编译的重放（28.42）：只做 click_rel / wait / type / expect；任何一步不认识就返回 None 整条回退。"""
    import 目标 as _T
    ok, why = _编译.can_replay(_编译.key_of(steps))
    if not ok:
        log("快路不用：%s" % why)
        return None
    plan = _编译.recall(_编译.key_of(steps))
    rows = {r["i"]: r for r in plan["rows"]}
    results = []
    log("快路：按上次成功的落点重放（%d 步）" % len(steps))
    for i, st in enumerate(steps, 1):
        name = list(st.keys())[0]
        t0 = time.time()
        row = rows.get(i) or {}
        if name == "wait":
            time.sleep(float(st["wait"])); okk, msg = True, "waited"
        elif name == "click_rel":
            at = row.get("at")
            if not at:
                return None
            okk, msg = act("-Action", "click", "-X", str(at[0]), "-Y", str(at[1]))
        elif name == "type":
            wt = str(st.get("window") or "")
            if wt:
                w, _w2 = _T.pick_window(wt)
                if not w:
                    return None
                import ctypes
                ctypes.windll.user32.SetForegroundWindow(int(w["hwnd"]))
                time.sleep(0.05)
            okk, msg = act("-Action", "type", "-Text", st["type"])
        elif name == "expect":
            ex = st.get("expect") or {}
            args = [PY, os.path.join(HERE, "脊髓统.py"), "verify"]
            if ex.get("text"):
                args += ["--text", str(ex["text"])]
            if ex.get("window"):
                args += ["--window", str(ex["window"])]
            if ex.get("exact"):
                args += ["--exact"]
            out = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=NO_WIN)
            okk = out.returncode == 0
            msg = "expect " + ("成立" if okk else "不成立")
        else:
            return None  # 有一步不认识，整条回退（不做半快半慢）
        results.append({"step": i, "kind": name, "ok": okk, "ms": int((time.time() - t0) * 1000),
                        "note": (msg or "")[:80], "mode": "compiled"})
        if not okk:
            return results
    _编译.hit(_编译.key_of(steps))
    return results


def run(steps):
    """带跨步恢复的入口（2026-11-28）：失败按策略重试，连续 3 步或同目标定位失败 2 次才停。

    执行仍在 _run_once（原样，不重写动作原语）；这里只决定「要不要从失败步再跑一次」。
    28.42：命令行带 --fast 且这条链编译过、窗口没变，就先走重放。
    """
    if "--fast" in sys.argv and _编译 is not None:
        fast = _fast_run(steps)
        if fast is not None:
            return fast, (0 if all(r.get("ok") for r in fast) else (fast[-1]["step"] if fast else 1))
    if _恢复 is None:
        return _run_once(steps, 0, None)
    out, failed, _tr = _恢复.drive(lambda rest, b, tracker: _run_once(rest, b, tracker), steps)
    if failed and out:
        rec = (out[-1] or {}).get("recovery") or {}
        log("恢复判定：%s / %s（重试 %s 次，上限 %s）→ %s" % (
            rec.get("cls"), rec.get("reason"), rec.get("retries"),
            rec.get("auto_retry"), rec.get("next")))
        if rec.get("backtrack_used") or any(r.get("backtracked") for r in out):
            log("回溯：失败前回放过一次只读步（等/看/确认），写操作没有重放")
    return out, failed

def main():
    if len(sys.argv) < 2: print(__doc__ or "用法见文件头"); return 2
    with open(sys.argv[1], encoding="utf-8") as f: steps = json.load(f)
    log("步数 %d，开始（每步都会重新定位 + 过闸）" % len(steps))
    results, failed = run(steps)
    ok = sum(1 for r in results if r.get("ok"))
    log("完成 %d/%d，%s" % (ok, len(results), ("第 %d 步失败" % failed) if failed else "全部通过"))
    try:
        task_name = sys.argv[sys.argv.index("--task") + 1] if "--task" in sys.argv else os.path.basename(sys.argv[1])
        rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S+08:00"), "kind": "sequence", "name": task_name, "task": task_name,
               "ok": failed == 0, "ms": sum(r.get("ms", 0) for r in results), "extra": {"steps": len(steps), "ok_steps": ok, "failed_step": failed}}
        p = os.path.join(BASE, "训练", "ui-detect", "实验数据.jsonl")
        with open(p, "a", encoding="utf-8") as f: f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception: pass
    return 0 if failed == 0 else 1

if __name__ == "__main__":
    # 2026-11-25.43 整段序列持续亮（含步间空档）
    _H = None
    try:
        import 提示 as _H
        _H.begin("脊髓·序列", os.path.basename(sys.argv[1]) if len(sys.argv) > 1 else "")
    except Exception:
        _H = None
    try:
        sys.exit(main())
    finally:
        try:
            if _H is not None:
                _H.end()
        except Exception:
            pass