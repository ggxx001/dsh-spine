# 动作_本地.py —— 脊髓的本地动作层（2026-11-24）
# 为什么有这个：动作.ps1 每次调用要新起 pwsh（≈370ms）并在里面 Add-Type 编译一段 C#（≈700ms），
# 再 spawn 两次 python（查规则 / 闸门 mark，各 ≈105ms）——点一下要 1.2 秒以上，她嫌慢。
# 这里用 ctypes 直接调 user32：鼠标轨迹/按键/滚轮/粘贴，毫秒级；规则与让位闸仍在 脊髓统.py 里过（那边已经查过）。
# 口径：动作.ps1 仍是后备（SPINE_MOTOR=ps），两边输出同形：一行 JSON。
import os, sys, json, time, ctypes
from ctypes import wintypes

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = r"D:\嘎嘎大鱼"
STOPF = os.path.join(HERE, "STOP")
LOCKF = os.path.join(HERE, "脊髓锁.json")
MINEF = os.path.join(HERE, "我上次动作.json")
HUD_DIR = os.path.join(BASE, "eye-test")
HUD_BEAT = os.path.join(HUD_DIR, "hud_beat.txt")
HUD_ON = os.path.join(HUD_DIR, "hud_on.txt")
HUD_PY = os.path.join(HUD_DIR, "hud_cursor.py")
_HUD = {"last_try": 0.0}

u = ctypes.WinDLL("user32", use_last_error=True)
k32 = ctypes.WinDLL("kernel32", use_last_error=True)

ULONG_PTR = ctypes.c_ulonglong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_ulong


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]


class _U(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _U)]


u.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
u.SendInput.restype = wintypes.UINT
u.SetCursorPos.argtypes = (ctypes.c_int, ctypes.c_int)
u.GetCursorPos.argtypes = (ctypes.POINTER(wintypes.POINT),)
# 剪贴板：必须把句柄按 64 位声明，否则默认 int 会把指针截断 → access violation（2026-11-24 实测）
HGLOBAL = ctypes.c_void_p
k32.GlobalAlloc.argtypes = (wintypes.UINT, ctypes.c_size_t)
k32.GlobalAlloc.restype = HGLOBAL
k32.GlobalLock.argtypes = (HGLOBAL,)
k32.GlobalLock.restype = ctypes.c_void_p
k32.GlobalUnlock.argtypes = (HGLOBAL,)
k32.GlobalUnlock.restype = wintypes.BOOL
u.OpenClipboard.argtypes = (wintypes.HWND,)
u.OpenClipboard.restype = wintypes.BOOL
u.EmptyClipboard.restype = wintypes.BOOL
u.SetClipboardData.argtypes = (wintypes.UINT, HGLOBAL)
u.SetClipboardData.restype = HGLOBAL
u.GetClipboardData.argtypes = (wintypes.UINT,)
u.GetClipboardData.restype = HGLOBAL
u.CloseClipboard.restype = wintypes.BOOL

INPUT_MOUSE, INPUT_KEYBOARD = 0, 1
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
MOUSEEVENTF_WHEEL = 0x0800
VK = {"ENTER": 0x0D, "TAB": 0x09, "ESC": 0x1B, "ESCAPE": 0x1B, "BS": 0x08, "BACKSPACE": 0x08,
      "DEL": 0x2E, "DELETE": 0x2E, "HOME": 0x24, "END": 0x23, "PGUP": 0x21, "PAGEDOWN": 0x22,
      "PGDN": 0x22, "UP": 0x26, "DOWN": 0x28, "LEFT": 0x25, "RIGHT": 0x27, "SPACE": 0x20,
      "CAPSLOCK": 0x14, "INSERT": 0x2D, "INS": 0x2D, "PRTSC": 0x2C, "APPS": 0x5D}
for _i in range(1, 13):
    VK["F%d" % _i] = 0x6F + _i


def _dpi():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            u.SetProcessDPIAware()
        except Exception:
            pass


_dpi()


def _now():
    return time.time()


def _log_i(msg):
    try:
        with open(os.path.join(HERE, "反射日志.txt"), "a", encoding="utf-8") as f:
            f.write(time.strftime("%m-%d %H:%M:%S") + "  " + msg + "\n")
    except Exception:
        pass


def _idle_ms():
    """距她上一次真实输入多少毫秒（注入的 SetCursorPos/mouse_event 不产生输入事件）。"""
    try:
        class LII(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]
        li = LII()
        li.cbSize = ctypes.sizeof(LII)
        if not u.GetLastInputInfo(ctypes.byref(li)):
            return 99999
        return (k32.GetTickCount() - li.dwTime) & 0xFFFFFFFF
    except Exception:
        return 99999


def _mark():
    """记一笔「我刚动过」——闸门.py 用它把我注入的输入和她本人的输入分开。"""
    try:
        json.dump({"at": _now()}, open(MINEF, "w", encoding="utf-8"))
    except Exception:
        pass


def _stop():
    return os.path.exists(STOPF)


# ==== 2026-11-24 运行期加固②：注入前最后一刻检查 STOP ====
# 以前只在 run_cli 入口查一次；长动作（移动 400ms、连续点击、拖拽）中途踩刹车查不到。
# 现在每个「真的要写屏幕」的系统调用前都查：SetCursorPos / SendInput / 粘贴。
# 命中抛 StopInterrupt → run_cli 转成结构化 rc3 {"stopped": true}，并说明鼠标到底动没动。
class StopInterrupt(Exception):
    def __init__(self, why="STOP 急停", moved=False):
        super().__init__(why)
        self.why = why
        self.moved = bool(moved)


_ACT = {"moved": False, "injected": 0}


def _beat():
    """告诉 hud_cursor「我在操作」——它读 hud_beat.txt，5 秒内新鲜就亮「我在操作」。"""
    try:
        with open(HUD_BEAT, "w", encoding="utf-8") as f:
            f.write(str(time.time()))
    except Exception:
        pass


def _ensure_hud():
    """hud_cursor 没在跑就拉起来（它每 150ms 写 hud_on.txt，2 秒内新鲜算活着）。"""
    try:
        if time.time() - os.path.getmtime(HUD_ON) < 2.0:
            return
    except Exception:
        pass
    if time.time() - _HUD["last_try"] < 10.0:
        return
    _HUD["last_try"] = time.time()
    try:
        import subprocess
        exe = sys.executable
        if exe.lower().endswith("python.exe"):
            exe = exe[:-10] + "pythonw.exe"
        subprocess.Popen([exe, HUD_PY], creationflags=0x08000000,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
    except Exception:
        pass


def _stop_or_raise(what="注入"):
    if _stop():
        raise StopInterrupt("STOP 急停（%s 前最后一次检查）" % what, moved=_ACT["moved"])
    _beat()
    _ensure_hud()


def _lock_take():
    try:
        if os.path.exists(LOCKF):
            j = json.load(open(LOCKF, encoding="utf-8"))
            if j.get("pid") != os.getpid() and (_now() - float(j.get("at") or 0)) < 15:
                return False
    except Exception:
        pass
    try:
        json.dump({"pid": os.getpid(), "at": int(_now())}, open(LOCKF, "w", encoding="utf-8"))
    except Exception:
        pass
    return True


def _lock_drop():
    try:
        if os.path.exists(LOCKF):
            os.remove(LOCKF)
    except Exception:
        pass


def _cursor():
    p = wintypes.POINT()
    u.GetCursorPos(ctypes.byref(p))
    return p.x, p.y


def _move_path(x0, y0, x1, y1):
    """最小加加速度轨迹，时长按 Fitts 律夹在 90–420ms（与 输入序列.ps1 同一条曲线）。"""
    import math
    dx, dy = x1 - x0, y1 - y0
    dist = math.hypot(dx, dy)
    dur = int(min(420, max(90, 90 + 70 * math.log(dist / 40 + 1, 2))))
    n = max(6, int(dur / 12))
    pts = []
    for i in range(1, n + 1):
        t = i / n
        s = 10 * t ** 3 - 15 * t ** 4 + 6 * t ** 5
        pts.append((int(round(x0 + dx * s)), int(round(y0 + dy * s))))
    pts[-1] = (x1, y1)
    return pts, dur, dist


def human_move(x, y, ms=0, no_idle=False):
    _stop_or_raise("移动开始")
    x0, y0 = _cursor()
    pts, dur, dist = _move_path(x0, y0, x, y)
    n = len(pts)
    t0 = _now()
    for i, (px, py) in enumerate(pts, 1):
        if i % 3 == 0:
            _stop_or_raise("移动第 %d/%d 步" % (i, n))
            if _idle_ms() < 150 and not no_idle:
                raise RuntimeError("她动了键鼠，让开")
        u.SetCursorPos(px, py)
        _ACT["moved"] = True
        time.sleep(0.012)
    _stop_or_raise("移动到点")
    u.SetCursorPos(int(x), int(y))
    return {"dist": int(dist), "moveMs": int(dur), "steps": n, "realMs": int((_now() - t0) * 1000)}


def _send_mouse(flags, data=0, force=False):
    """force=True 只给「收尾必须发的松开」用（STOP 打断拖拽时要把按键放掉，不能卡住）"""
    if not force:
        _stop_or_raise("SendInput(0x%04x)" % flags)
    inp = INPUT(type=INPUT_MOUSE)
    inp.u.mi = MOUSEINPUT(dx=0, dy=0, mouseData=data & 0xFFFFFFFF, dwFlags=flags, time=0, dwExtraInfo=0)
    u.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
    _ACT["injected"] += 1


def _click_btn(x, y, button="left", count=1):
    mv = human_move(x, y, 120)
    flags = {"right": (0x0008, 0x0010), "middle": (0x0020, 0x0040)}.get(button, (0x0002, 0x0004))
    for _ in range(max(1, int(count))):
        _send_mouse(flags[0])
        time.sleep(0.06)
        try:
            _send_mouse(flags[1])
        except StopInterrupt:
            # 按下之后被 STOP 打断：先把键放掉再抛，别把系统留在「一直按着」的状态
            _send_mouse(flags[1], force=True)
            raise
        time.sleep(0.09)
    _log_i("CLICK %s x%s (%s,%s) move=%sms" % (button, count, x, y, mv["realMs"]))
    return mv


def human_scroll(direction="down", amount=3):
    d = 120 if str(direction).lower() in ("up", "上") else -120
    du = d if d > 0 else (d + (1 << 32))
    for _ in range(max(1, int(amount))):
        _send_mouse(MOUSEEVENTF_WHEEL, du)
        time.sleep(0.08)
    _log_i("SCROLL %s x%s" % (direction, amount))
    return {"dir": direction, "amount": int(amount)}


def _move_rel(dx, dy):
    """相对位移（MOUSEEVENTF_MOVE）：只 SetCursorPos 的话，Unity/部分游戏读不到移动事件。"""
    if not dx and not dy:
        return
    inp = INPUT(type=INPUT_MOUSE)
    inp.u.mi = MOUSEINPUT(dx=int(dx), dy=int(dy), mouseData=0, dwFlags=0x0001, time=0, dwExtraInfo=0)
    u.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


def human_drag(x1, y1, x2, y2, ms=450):
    human_move(x1, y1, 150)
    _send_mouse(0x0002)
    try:
        time.sleep(0.06)
        # 2026-11-30：以前按下就整段瞬移，拖牌类窗口常常「没真正拖起来」。
        # 先小幅破系统拖拽阈值，再分 20+ 步匀速走，落点前停一下，让目标收到完整 drag 序列。
        _move_rel(3 if x2 >= x1 else -3, 2 if y2 >= y1 else -2)
        time.sleep(0.04)
        sx, sy = _cursor()
        dx, dy = x2 - sx, y2 - sy
        ms = max(200, int(ms or 450))
        steps = max(20, min(60, int(ms / 20)))
        for i in range(1, steps + 1):
            t = i / steps
            tx = int(round(sx + dx * t)); ty = int(round(sy + dy * t))
            cx, cy = _cursor()
            _move_rel(tx - cx, ty - cy)
            _ACT["moved"] = True
            if i % 5 == 0:
                _stop_or_raise("拖拽第 %d/%d 步" % (i, steps))
            time.sleep(ms / steps / 1000.0)
        _stop_or_raise("拖拽落点")
        cx, cy = _cursor()
        _move_rel(x2 - cx, y2 - cy)
        time.sleep(0.12)
    finally:
        # 拖拽中途被 STOP 打断也要松开左键（force：不再受 STOP 拦截，否则键会一直按着）
        _send_mouse(0x0004, force=True)
    _log_i("DRAG (%s,%s)->(%s,%s) ms=%s steps=%s" % (x1, y1, x2, y2, ms, steps))
    return {"from": [x1, y1], "to": [x2, y2], "ms": int(ms), "steps": int(steps)}


def _key_event(vk, up=False, scan=0, unicode_char=None, force=False):
    if not force:
        _stop_or_raise("键盘 SendInput")
    inp = INPUT(type=INPUT_KEYBOARD)
    if unicode_char is not None:
        inp.u.ki = KEYBDINPUT(wVk=0, wScan=ord(unicode_char), dwFlags=KEYEVENTF_UNICODE | (KEYEVENTF_KEYUP if up else 0),
                              time=0, dwExtraInfo=0)
    else:
        inp.u.ki = KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=KEYEVENTF_KEYUP if up else 0, time=0, dwExtraInfo=0)
    u.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
    _ACT["injected"] += 1


def normalize_keys(s):
    """与 输入序列.ps1 的 Normalize-Keys 同一套口径：^ % + 前缀、ctrl+shift+s、ENTER→{ENTER}。"""
    t = (s or "").strip()
    if not t:
        return t
    if "{" in t or "}" in t:
        return t
    if t[0] in "^%+~":
        return t
    if "+" in t and not t.endswith("+"):
        parts = t.split("+")
        pre, last = "", parts[-1]
        for p in parts[:-1]:
            pl = p.strip().lower()
            pre += {"ctrl": "^", "alt": "%", "shift": "+", "win": "^%"}.get(pl, "")
        if len(last) == 1:
            return pre + last
        return pre + "{" + last.upper() + "}"
    if len(t) == 1:
        return t
    if t.isalnum():
        return "{" + t.upper() + "}"
    return t


def _vk_for_char(ch):
    r = u.VkKeyScanW(ctypes.c_wchar(ch))
    vk = r & 0xFF
    shift = (r >> 8) & 0xFF
    return (vk, bool(shift & 1))


def human_key(keys):
    norm = normalize_keys(keys)
    if norm != keys:
        _log_i("KEY 规范化: '%s' -> '%s'" % (keys, norm))
    i = 0
    ctrl = alt = shift = win = False
    while i < len(norm):
        ch = norm[i]
        if ch == "^":
            ctrl = True; i += 1; continue
        if ch == "%":
            alt = True; i += 1; continue
        if ch == "+":
            shift = True; i += 1; continue
        if ch == "~":
            win = True; i += 1; continue
        if ch == "{":
            j = norm.find("}", i)
            if j < 0:
                raise ValueError("花括号没闭合：%r" % norm)
            name = norm[i + 1:j].upper()
            i = j + 1
            vk = VK.get(name)
            if vk is None and len(name) == 1:
                vk, need_shift = _vk_for_char(name.lower())
                shift = shift or need_shift
            if vk is None:
                raise ValueError("不认识的键名：%s" % name)
        else:
            vk, need_shift = _vk_for_char(ch)
            shift = shift or need_shift
            i += 1
        mods = []
        if ctrl: mods.append(0x11)
        if alt: mods.append(0x12)
        if shift: mods.append(0x10)
        if win: mods.append(0x5B)
        for m in mods:
            _key_event(m)
            time.sleep(0.012)
        _key_event(vk)
        time.sleep(0.02)
        _key_event(vk, up=True)
        for m in reversed(mods):
            _key_event(m, up=True)
            time.sleep(0.008)
        ctrl = alt = shift = win = False
    _log_i("KEY " + norm)
    return {"keys": norm}


def _clip_get():
    CF_UNICODETEXT = 13
    if not u.OpenClipboard(None):
        return None
    try:
        h = u.GetClipboardData(CF_UNICODETEXT)
        if not h:
            return ""
        p = k32.GlobalLock(h)
        if not p:
            return ""
        try:
            return ctypes.wstring_at(p)
        finally:
            k32.GlobalUnlock(h)
    finally:
        u.CloseClipboard()


def _clip_set(text):
    CF_UNICODETEXT = 13
    GMEM_MOVEABLE = 0x0002
    if not u.OpenClipboard(None):
        return False
    try:
        u.EmptyClipboard()
        data = (text + "\0").encode("utf-16-le")
        h = k32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        if not h:
            return False
        p = k32.GlobalLock(h)
        if not p:
            return False
        ctypes.memmove(p, data, len(data))
        k32.GlobalUnlock(h)
        # 句柄交给系统后不要再释放
        return bool(u.SetClipboardData(CF_UNICODETEXT, h))
    finally:
        u.CloseClipboard()


def human_type(text):
    """走剪贴板粘贴（中文/特殊字符安全），存→贴→尽力恢复，与 输入序列.ps1 一致。"""
    saved, saved_ok = None, False
    try:
        saved = _clip_get()
        saved_ok = True
    except Exception:
        pass
    if not _clip_set(text):
        raise RuntimeError("写剪贴板失败")
    time.sleep(0.12)
    human_key("^v")
    time.sleep(0.25)
    restored = False
    try:
        if saved_ok and saved is not None:
            _clip_set(saved)
            restored = True
    except Exception:
        pass
    _log_i("TYPE %d chars (clipboard); saved=%s restored=%s" % (len(text), saved_ok, restored))
    return {"chars": len(text), "clipboard_saved": saved_ok, "clipboard_restored": restored}


def probe():
    ok = not _stop()
    why = "STOP 急停" if not ok else "闸门通过（本地动作层）"
    return {"ok": ok, "gate": ok, "why": why, "idle_ms": _idle_ms(), "motor": "local"}


MOVING = ("click", "move", "hover", "drag", "scroll", "key", "type", "rclick", "dbl")


def run_cli(argv):
    """与 动作.ps1 同一套参数：-Action click -X 1 -Y 2 [-Button right] [-Count 2] [-Keys ^L] [-Text 你好] ..."""
    def g(name, default=""):
        if name in argv:
            i = argv.index(name)
            if i + 1 < len(argv):
                return argv[i + 1]
        return default

    action = g("-Action", "probe")
    t0 = _now()
    _ACT["moved"] = False
    _ACT["injected"] = 0
    if action in MOVING and _stop():
        return 3, json.dumps({"ok": False, "stopped": True, "why": "STOP 文件存在：本地动作层拒绝"}, ensure_ascii=False)
    if action in MOVING and not _lock_take():
        return 6, json.dumps({"ok": False, "why": "lock_blocked：另一个进程正在驱动", "motor": "local"}, ensure_ascii=False)
    try:
        if action == "probe":
            return 0, json.dumps(probe(), ensure_ascii=False)
        if action == "click":
            out = _click_btn(int(g("-X", "0")), int(g("-Y", "0")), g("-Button", "left"), int(g("-Count", "1")))
        elif action == "move":
            out = human_move(int(g("-X", "0")), int(g("-Y", "0")), 200)
        elif action == "hover":
            out = human_move(int(g("-X", "0")), int(g("-Y", "0")), 260)
            time.sleep(0.7)
        elif action == "drag":
            out = human_drag(int(g("-X", "0")), int(g("-Y", "0")), int(g("-X2", "0")), int(g("-Y2", "0")),
                             int(g("-Ms", "450")))
        elif action == "scroll":
            out = human_scroll(g("-Direction", "down"), int(g("-Amount", "3")))
        elif action == "key":
            out = human_key(g("-Keys", ""))
        elif action == "type":
            out = human_type(g("-Text", ""))
        else:
            return 2, json.dumps({"ok": False, "why": "未知动作：%s" % action}, ensure_ascii=False)
        _mark()
        out.update({"ok": True, "action": action, "motor": "local", "ms": int((_now() - t0) * 1000)})
        return 0, json.dumps(out, ensure_ascii=False)
    except StopInterrupt as e:
        # 加固②：注入前最后一刻踩了刹车 → 结构化 stopped（上层不用去猜 rc 的含义）
        _log_i("STOPPED %s（%s）moved=%s injected=%d" % (action, e.why, e.moved, _ACT["injected"]))
        return 3, json.dumps({"ok": False, "stopped": True, "action": action, "motor": "local",
                              "why": e.why, "moved": bool(e.moved), "injected": _ACT["injected"],
                              "ms": int((_now() - t0) * 1000)}, ensure_ascii=False)
    except Exception as e:
        return 1, json.dumps({"ok": False, "action": action, "motor": "local",
                              "why": str(e)[:200], "ms": int((_now() - t0) * 1000)}, ensure_ascii=False)
    finally:
        if action in MOVING:
            _lock_drop()


if __name__ == "__main__":
    rc, out = run_cli(sys.argv[1:])
    print(out)
    sys.exit(rc)
