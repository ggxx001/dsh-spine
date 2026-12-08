# 语义.py —— 脊髓的第二只眼：先问系统「这控件叫什么」；问不到就明确说没有，退回像素
# 用法: python 语义.py tree --window 钉钉 [--depth 2] | find --name 发送 | click --name 发送
import sys, json, time, argparse
import ctypes
from ctypes import wintypes
import uiautomation as auto

auto.SetGlobalSearchTimeout(2.0)

# ==== 2026-11-24（t27）Win32 兜底：UIA 找不到标题栏按钮（Win11 记事本）时用窗口消息做 ====
# 回执里 mode 字段写明是 "uia" 还是 "win32" 命中。
user32 = ctypes.WinDLL("user32", use_last_error=True)
_ENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
user32.EnumWindows.argtypes = [_ENUMPROC, wintypes.LPARAM]
user32.EnumWindows.restype = wintypes.BOOL
user32.IsWindowVisible.argtypes = [wintypes.HWND]; user32.IsWindowVisible.restype = wintypes.BOOL
user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]; user32.GetWindowTextLengthW.restype = ctypes.c_int
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.PostMessageW.restype = wintypes.BOOL
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]; user32.ShowWindow.restype = wintypes.BOOL
user32.IsZoomed.argtypes = [wintypes.HWND]; user32.IsZoomed.restype = wintypes.BOOL
user32.IsIconic.argtypes = [wintypes.HWND]; user32.IsIconic.restype = wintypes.BOOL
user32.IsWindow.argtypes = [wintypes.HWND]; user32.IsWindow.restype = wintypes.BOOL
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
WM_CLOSE = 0x0010
WM_SYSCOMMAND = 0x0112
SW = {"maximize": 3, "minimize": 6, "restore": 9}          # SW_MAXIMIZE / SW_MINIMIZE / SW_RESTORE
SC = {"maximize": 0xF030, "minimize": 0xF020, "restore": 0xF120}
ACTIONS = {"最大化": "maximize", "还原": "restore", "最小化": "minimize", "关闭": "close",
           "maximize": "maximize", "restore": "restore", "minimize": "minimize", "close": "close"}

def _win32_windows(pid=0, pattern=""):
    """EnumWindows 找可见顶层窗（pid 与 pattern 都是可选过滤）"""
    hits = []
    def _cb(h, l):
        if not user32.IsWindowVisible(h): return True
        n = user32.GetWindowTextLengthW(h)
        if n <= 0: return True
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(h, buf, n + 1)
        pidv = wintypes.DWORD(); user32.GetWindowThreadProcessId(h, ctypes.byref(pidv))
        if pid and pidv.value != pid: return True
        if pattern and pattern.lower() not in buf.value.lower(): return True
        hits.append({"hwnd": int(h), "title": buf.value, "pid": pidv.value})
        return True
    user32.EnumWindows(_ENUMPROC(_cb), 0)
    return hits

def _hwnd_for(window="", pid=0):
    """先 pid+标题，再只按标题，最后只按 pid（Win11 记事本会另起进程，launched_pid 常过期）"""
    for kw in ({"pid": pid, "pattern": window}, {"pid": 0, "pattern": window}, {"pid": pid, "pattern": ""}):
        if not kw["pid"] and not kw["pattern"]:
            continue
        hits = _win32_windows(**kw)
        if hits:
            return hits[0], len(hits)
    return None, 0

def _rect4(h):
    r = wintypes.RECT()
    if user32.GetWindowRect(h, ctypes.byref(r)):
        return [r.left, r.top, r.right - r.left, r.bottom - r.top]
    return [0, 0, 0, 0]

def _state_ok(h, action):
    try:
        if action == "maximize": return bool(user32.IsZoomed(h))
        if action == "minimize": return bool(user32.IsIconic(h))
        if action == "restore": return (not user32.IsZoomed(h)) and (not user32.IsIconic(h))
        if action == "close": return not bool(user32.IsWindow(h))
    except Exception:
        return False
    return False

def _wait_state(h, action, secs=1.5):
    t0 = time.time()
    while time.time() - t0 < secs:
        if _state_ok(h, action): return True
        time.sleep(0.06)
    return _state_ok(h, action)

def win32_action(action, window="", pid=0):
    """UIA 没有可用控件时的兜底：maximize/restore/minimize 走 ShowWindow+WM_SYSCOMMAND，close 走 WM_CLOSE"""
    t0 = time.time()
    tgt, n = _hwnd_for(window, pid)
    if not tgt:
        return {"ok": False, "mode": "win32", "action": action, "clicked": False,
                "why": "Win32 也找不到窗口（--window/--pid 都没命中）", "window": window or None, "pid": pid or None}
    h = tgt["hwnd"]
    rect0 = _rect4(h)
    if action == "close":
        user32.PostMessageW(h, WM_CLOSE, 0, 0)
        ok = _wait_state(h, "close", 2.0)
        note = "Win32 兜底：WM_CLOSE"
    else:
        user32.ShowWindow(h, SW[action])
        ok = _wait_state(h, action, 0.8)
        if not ok:
            user32.PostMessageW(h, WM_SYSCOMMAND, SC[action], 0)
            ok = _wait_state(h, action, 1.5)
        note = "Win32 兜底：ShowWindow(SW_%s)%s" % (action.upper(), "" if _state_ok(h, action) else " + WM_SYSCOMMAND")
    rect1 = _rect4(h) if (action == "close" and ok is False) or action != "close" else [0, 0, 0, 0]
    return {"ok": bool(ok), "clicked": True, "mode": "win32", "action": action,
            "name": {"maximize": "最大化", "restore": "还原", "minimize": "最小化", "close": "关闭"}.get(action, action),
            "hwnd": h, "window": tgt["title"][:80], "matches": n,
            "rect": rect1 or rect0, "rect_before": rect0,
            "pick": ("多命中取最上层" if n > 1 else "唯一命中"),
            "changed": bool(ok), "verified": bool(ok), "ms": int((time.time() - t0) * 1000),
            "note": note + ("；已回读状态确认" if ok else "；回读状态没变，别当成功")}

# 2026-11-27（剪辑师报 elements 在记事本上挂死 120 秒后定位到）：UIA 的 GetRootControl().GetChildren()
# 会把整台机器的顶层窗口统统问一遍，只要有一个 provider 不响应（隐藏的 UWP/交易端/挂起窗）就卡两分钟。
# 实测 Notepad 上 root.GetChildren() 单独花了 120.3 秒，而 ctypes EnumWindows + ControlFromHandle 只要 0.2 秒。
# 所以窗口定位一律先走 Win32 句柄，只有 Win32 一个都找不到时才回退老的 UIA 全树（保底）。
user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetClassNameW.restype = ctypes.c_int

def _proc_name(pid):
    try:
        import psutil
        return psutil.Process(pid).name()
    except Exception:
        return ""

def _win32_pick(pattern="", cls="", proc=""):
    """EnumWindows 按标题/类名/进程名筛顶层可见窗，返回 [{hwnd,title,cls,pid}]（不碰 UIA）"""
    hits = []
    def _cb(h, l):
        if not user32.IsWindowVisible(h): return True
        n = user32.GetWindowTextLengthW(h)
        if n <= 0: return True
        b = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(h, b, n + 1)
        cb = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(h, cb, 256)
        pidv = wintypes.DWORD()
        user32.GetWindowThreadProcessId(h, ctypes.byref(pidv))
        if pattern and pattern.lower() not in b.value.lower(): return True
        if cls and cls.lower() not in cb.value.lower(): return True
        if proc and proc.lower() not in _proc_name(pidv.value).lower(): return True
        hits.append({"hwnd": int(h), "title": b.value, "cls": cb.value, "pid": pidv.value})
        return True
    user32.EnumWindows(_ENUMPROC(_cb), 0)
    return hits

def top_windows():
    root = auto.GetRootControl()
    return [w for w in root.GetChildren() if w.Name or w.ClassName]

def pick_pid(pid):
    """先 ctypes 按 pid 找（快），找不到再回退 UIA 全树"""
    if pid:
        hits = [h for h in _win32_pick() if h["pid"] == pid]
        if hits:
            try:
                c = auto.ControlFromHandle(hits[0]["hwnd"])
                if c: return c
            except Exception:
                pass
    for w in top_windows():
        try:
            if w.ProcessId == pid: return w
        except Exception: pass
    return None

def resolve_ambiguous(ambiguous, window="", cls="", proc=""):
    """同名窗口择优：精确同名优先，否则取最上层（_win32_pick 的顺序）。
    返回 (control, picked_title, choices, why)。供 tree 用；不抛。"""
    cands = []
    for c in (ambiguous or []):
        if isinstance(c, str):
            cands.append(c)
        elif isinstance(c, dict):
            cands.append(str(c.get("name") or ""))
        elif c is not None:
            cands.append(str(c))
    cands = [c for c in cands if c]
    if not cands:
        return None, None, [], "候选为空"
    want = str(window or "").strip().lower()
    ex = [c for c in cands if c.strip().lower() == want]
    title = (ex or cands)[0]
    picks = _win32_pick(title, cls, proc) or []
    if not picks:
        return None, title, cands, "挑出的窗口不在可见列表里"
    try:
        ctl = auto.ControlFromHandle(picks[0]["hwnd"])
    except Exception as e:
        return None, title, cands, "ControlFromHandle 失败：%s" % e
    if not ctl:
        return None, title, cands, "取不到窗口控件"
    return ctl, title, cands, None

def pick(pattern, cls="", proc=""):
    """按标题/类名模糊挑一个顶层窗口（2026-11-19：不区分大小写，支持 --cls/--process；多命中时报歧义）
    2026-11-27：先走 Win32 句柄 + ControlFromHandle（毫秒级），避开 UIA 全树枚举卡住的风险。"""
    _hits = _win32_pick(pattern, cls, proc)
    if len(_hits) > 1:
        return {"__ambiguous__": [h["title"] for h in _hits]}
    if _hits:
        try:
            c = auto.ControlFromHandle(_hits[0]["hwnd"])
            if c: return c
        except Exception:
            pass
    hits = []
    for w in top_windows():
        nm = ((w.Name or "") + "|" + (w.ClassName or ""))
        if pattern and pattern.lower() not in nm.lower():
            continue
        if cls and cls.lower() not in (w.ClassName or "").lower():
            continue
        if proc:
            try:
                if proc.lower() not in (w.ProcessId and __import__('psutil').Process(w.ProcessId).name() or "").lower():
                    continue
            except Exception:
                try:
                    import psutil
                    if proc.lower() not in psutil.Process(w.ProcessId).name().lower():
                        continue
                except Exception:
                    continue
        hits.append(w)
    if len(hits) > 1:
        return {"__ambiguous__": [h.Name for h in hits]}
    return hits[0] if hits else None

_TREE_STATE = {"cut": False, "deadline": 0.0}

def walk(ctrl, depth, out, max_nodes=200):
    """2026-11-27：加时间预算（_TREE_STATE.deadline）。单个 GetChildren 卡住拦不了（那要靠外层进程超时），
    但树很深/节点很多时能在预算处停下并标 truncated，别让调用方等到进程超时。"""
    if len(out) >= max_nodes: return
    if _TREE_STATE["deadline"] and time.time() > _TREE_STATE["deadline"]:
        _TREE_STATE["cut"] = True; return
    try:
        kids = ctrl.GetChildren()
    except Exception:
        return
    for c in kids:
        if _TREE_STATE["deadline"] and time.time() > _TREE_STATE["deadline"]:
            _TREE_STATE["cut"] = True; return
        try:
            rect = c.BoundingRectangle
        except Exception:
            rect = None
        out.append({"type": c.ControlTypeName, "name": (c.Name or "")[:40],
                    "visible": bool(rect and rect.right > rect.left and rect.bottom > rect.top),
                    "auto_id": (c.AutomationId or "")[:24], "cls": (c.ClassName or "")[:24],
                    "rect": [rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top] if rect else [0,0,0,0]})
        if depth > 1: walk(c, depth - 1, out, max_nodes)

def state_of(ctrl):
    """取一个可判定的状态快照（2026-11-19：点完别让人靠像素猜）"""
    st = {}
    try:
        r = ctrl.BoundingRectangle
        st["rect"] = [r.left, r.top, r.right - r.left, r.bottom - r.top] if r else None
        st["enabled"] = bool(ctrl.IsEnabled)
        st["visible"] = not ctrl.IsOffscreen
    except Exception:
        pass
    for attr in ("GetToggleState", "GetValuePattern"):
        try:
            v = getattr(ctrl, attr)()
            st[attr] = str(v)[:40]
        except Exception:
            pass
    try:
        f = auto.GetFocusedControl()
        st["focus"] = ((f.ControlTypeName or "") + ":" + (f.Name or ""))[:60] if f else None
    except Exception:
        pass
    return st


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd")
    ap.add_argument("--window", default="")
    ap.add_argument("--name", default="")
    ap.add_argument("--depth", type=int, default=2)
    ap.add_argument("--pid", type=int, default=0)
    ap.add_argument("--cls", default="")
    ap.add_argument("--process", default="")
    ap.add_argument("--only-visible", action="store_true")
    ap.add_argument("--action", default="", help="maximize/restore/minimize/close（可代替 --name 的中文名）")
    ap.add_argument("--timeout-ms", type=int, default=8000, help="tree 的枚举时间预算（毫秒，默认 8000）")
    a = ap.parse_args()
    if a.cmd == "windows":
        print(json.dumps([{"name": (w.Name or "")[:40], "cls": w.ClassName} for w in top_windows()], ensure_ascii=False))
        return 0
    if a.cmd == "tree":
        w = pick_pid(a.pid) if a.pid else pick(a.window, a.cls, a.process)
        _picked = None
        _choices = []
        if isinstance(w, dict):
            # 2026-11-28.48：同名窗口自己择优（精确同名 > 最上层），不把选择推回给会话。
            w, _pick_title, _choices, _why = resolve_ambiguous(w.get("__ambiguous__"), a.window, a.cls, a.process)
            if w is None:
                print(json.dumps({"ok": False, "why": "同名窗口挑不出来：" + str(_why),
                                  "picked": _pick_title, "choices": _choices}, ensure_ascii=False))
                return 1
        if not w:
            print(json.dumps({"ok": False, "why": "没找到窗口：" + a.window}, ensure_ascii=False))
            return 1
        out = []
        _t0 = time.time()
        _budget = max(0.5, float(getattr(a, "timeout_ms", 8000) or 8000) / 1000.0)
        _TREE_STATE["cut"] = False
        _TREE_STATE["deadline"] = _t0 + _budget
        walk(w, a.depth, out)
        _cut = bool(_TREE_STATE["cut"])
        named = [n for n in out if n["name"]]
        _sum = {"ok": True, "window": w.Name, "cls": w.ClassName, "nodes": len(out),
                "named": len(named), "sample": named[:12],
                "ms": int((time.time() - _t0) * 1000),
                "truncated": _cut or len(out) >= 200,
                "degraded": ("timeout" if _cut else None),
                "degraded_note": ("枚举到 %.1fs 预算点就停了，返回的是已拿到的部分；窄一点用 --depth 或 --timeout-ms" % _budget) if _cut else None,
                "nodes_all": [{"type": n.get("type"), "name": (n.get("name") or "")[:40], "rect": n.get("rect")} for n in named]}
        if _picked is None and _choices:
            _sum["window_pick"] = ("exact" if str(_sum["window"]).strip().lower() == str(a.window).strip().lower() else "topmost")
            _sum["window_choices"] = _choices
        print(json.dumps(_sum, ensure_ascii=False))
        return 0
    if a.cmd in ("find", "click"):
        # 2026-11-24（t27）：UIA 抛错（含 _ctypes.COMError -2147220991）不再打死整步——
        # 记下错误，若是 maximize/restore/minimize/close 就走 Win32 兜底。
        act = ACTIONS.get(((a.action or a.name) or "").strip().lower())
        uia_err = ""
        w = None
        found = None
        try:
            w = pick_pid(a.pid) if a.pid else None
            if not w and (a.window or a.cls or a.process):
                # 2026-11-19：支持 --cls / --process，且名字模糊不区分大小写
                w = pick(a.window, a.cls, a.process)
                if isinstance(w, dict):
                    if a.cmd == "click" and act:
                        # 2026-11-24（t27）：同名窗口多个时，click 不直接失败——交给 Win32 兜底按 z 序取最上层
                        uia_err = "UIA 命中多个同名窗口(%d)" % len(w["__ambiguous__"])
                        w = None
                    else:
                        print(json.dumps({"ok": False, "why": "窗口名命中多个", "matches": w["__ambiguous__"]}, ensure_ascii=False)); return 1
            if w:
                c = w.Control(Name=a.name) if a.name else None
                if c and c.Exists(0.5): found = c
        except Exception as e:
            uia_err = "%s: %s" % (type(e).__name__, str(e)[:100])
            found = None
        if not found:
            if a.cmd == "click" and act:
                res = win32_action(act, a.window, a.pid)
                if uia_err: res["uia_error"] = uia_err
                print(json.dumps(res, ensure_ascii=False))
                return 0 if res.get("ok") else 1
            print(json.dumps({"ok": False, "why": "该窗口没有可用的语义树（或没有这个控件）",
                              "window": (w.Name if w else None), "uia_error": uia_err or None,
                              "fallback": "该动作没有 Win32 兜底（只有 maximize/restore/minimize/close 有）"},
                             ensure_ascii=False))
            return 1
        try:
            r = found.BoundingRectangle
            rect4 = [r.left, r.top, r.right - r.left, r.bottom - r.top] if r else [0, 0, 0, 0]
        except Exception as e:
            rect4 = [0, 0, 0, 0]; uia_err = "%s: %s" % (type(e).__name__, str(e)[:100])
        if a.cmd == "click":
            # 前置检查（测试员乙建议）：rect 非零
            if rect4[2] <= 0 or rect4[3] <= 0:
                if act:
                    res = win32_action(act, a.window, a.pid)
                    res["why_uia"] = "UIA 控件 rect 为零（不可见/不可点）"
                    print(json.dumps(res, ensure_ascii=False))
                    return 0 if res.get("ok") else 1
                print(json.dumps({"ok": False, "why": "目标 rect 为零（不可见/不可点）", "type": found.ControlTypeName,
                                  "name": (found.Name or "")[:30]}, ensure_ascii=False))
                return 1
            try:
                before = state_of(found)
                found.Click()
                time.sleep(0.5)
                after = state_of(found)
            except Exception as e:
                if act:
                    res = win32_action(act, a.window, a.pid)
                    res["uia_error"] = "%s: %s" % (type(e).__name__, str(e)[:100])
                    print(json.dumps(res, ensure_ascii=False))
                    return 0 if res.get("ok") else 1
                print(json.dumps({"ok": False, "why": "UIA 点击抛错", "error": str(e)[:120],
                                  "name": (found.Name or "")[:30]}, ensure_ascii=False))
                return 1
            keys = set(before) | set(after)
            diff = {k: [before.get(k), after.get(k)] for k in keys if before.get(k) != after.get(k)}
            print(json.dumps({"ok": True, "clicked": True, "mode": "uia", "type": found.ControlTypeName,
                              "name": (found.Name or "")[:30], "rect": rect4,
                              "changed": bool(diff), "diff": diff if diff else {},
                              "note": "changed=false 说明点了但状态没变，别当成功"}, ensure_ascii=False))
            return 0
        print(json.dumps({"ok": True, "clicked": False, "mode": "uia", "type": found.ControlTypeName, "name": (found.Name or "")[:30],
                          "rect": rect4}, ensure_ascii=False))
        return 0
    print("未知命令"); return 2

if __name__ == "__main__": sys.exit(main())