# -*- coding: utf-8 -*-
"""input_watch.py —— 低级鼠标/键盘钩子：只统计「真人输入」，把 AI 注入的点击/按键过滤掉。

为什么需要它（2026-11-22）：
  闸门.py 原来靠 GetLastInputInfo，而它**不区分谁按的**——
  我自己注入的点击会被当成「主人在动」，于是下一步把我自己挡住（表现为「她 0.1 秒前还在动键鼠」，
  而她其实没碰）。低级钩子的回调里能拿到 LLMHF_INJECTED / LLKHF_INJECTED 标志，从源头分开。

输出（闸门.py 读这个文件）：
  D:/嘎嘎大鱼/eye-test/user_idle.json
  {"idleSec": 真人空闲秒数, "at": 时间戳ms, "real": 真人事件计数, "any": 全部事件计数}

安全设计：
  - 回调里只更新时间戳（几微秒），绝不做 IO / 异常处理以外的任何事；
  - 回调整体 try/except 包住，抛异常会被 Windows 卸载钩子；
  - 写文件放在独立 daemon 线程，不阻塞消息循环；
  - 收到 Ctrl+C 或进程被杀时钩子自动释放。

用法：
  pythonw input_watch.py        # 常驻（推荐，无窗口）
  python  input_watch.py --once # 只跑 3 秒，验证能拿到事件
"""
import ctypes, ctypes.wintypes as w, json, os, sys, threading, time

IDLE_FILE = r"D:\嘎嘎大鱼\eye-test\user_idle.json"
LOG_FILE = r"D:\嘎嘎大鱼\维护日志\input_watch.log"
LLMHF_INJECTED = 0x00000001
LLKHF_INJECTED = 0x00000010
WH_MOUSE_LL, WH_KEYBOARD_LL = 14, 13

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

# 2026-11-22：last_real 必须初始化成「很久以前」，不能是启动时刻。
# 否则钩子刚起来的 4 秒内 idleSec≈0，闸门会误判「她刚动过」，把我自己挡住。
state = {"last_real": time.time() - 3600, "last_any": time.time() - 3600,
         "count_real": 0, "count_any": 0, "started": time.time()}

class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("pt", POINT), ("mouseData", w.DWORD), ("flags", w.DWORD),
                ("time", w.DWORD), ("dwExtraInfo", ctypes.c_void_p)]

class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("vkCode", w.DWORD), ("scanCode", w.DWORD), ("flags", w.DWORD),
                ("time", w.DWORD), ("dwExtraInfo", ctypes.c_void_p)]

HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, w.WPARAM, w.LPARAM)

# 2026-11-22：必须显式声明参数类型，否则 64 位的 lParam 会被当 c_int 塞，
# 每个事件都抛 OverflowError（被吞掉了，但日志刷屏、钩子有被系统卸载的风险）。
user32.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int, w.WPARAM, w.LPARAM]
user32.CallNextHookEx.restype = ctypes.c_ssize_t
user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, ctypes.c_void_p, w.DWORD]
user32.SetWindowsHookExW.restype = ctypes.c_void_p
user32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
user32.UnhookWindowsHookEx.restype = w.BOOL


def _log(msg):
    try:
        os.makedirs(os.path.dirname(LOG_FILE), exist_ok=True)
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write("%s  %s\n" % (time.strftime("%m-%d %H:%M:%S"), msg))
    except Exception:
        pass


def _mark(injected, real=None):
    """所有钩子事件都走这里。极简：只更新时间戳与计数。
    real 显式给 False 时只涨 any——用来滤掉「手指没动、传感器在抖」的微小位移。"""
    try:
        now = time.time()
        state["count_any"] += 1
        state["last_any"] = now
        if real is None:
            real = not injected
        if real and not injected:
            state["count_real"] += 1
            state["last_real"] = now
    except Exception:
        pass


_WM_MOUSEMOVE = 0x0200
_JITTER_PX = 4          # 4px 内的位移当抖动：无线鼠标/触控板每 3 秒左右会自己动 0.1–1px
_last_pt = {"x": None, "y": None}


def _mouse_proc(nCode, wParam, lParam):
    try:
        if nCode == 0:
            info = ctypes.cast(lParam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
            injected = bool(info.flags & LLMHF_INJECTED)
            real = not injected
            if real and wParam == _WM_MOUSEMOVE:
                x, y = int(info.pt.x), int(info.pt.y)
                lx, ly = _last_pt["x"], _last_pt["y"]
                _last_pt["x"], _last_pt["y"] = x, y
                if lx is not None and abs(x - lx) <= _JITTER_PX and abs(y - ly) <= _JITTER_PX:
                    real = False
            _mark(injected, real)
    except Exception:
        pass
    return user32.CallNextHookEx(None, nCode, wParam, lParam)


def _kbd_proc(nCode, wParam, lParam):
    try:
        if nCode == 0:
            info = ctypes.cast(lParam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
            _mark(bool(info.flags & LLKHF_INJECTED))
    except Exception:
        pass
    return user32.CallNextHookEx(None, nCode, wParam, lParam)


_mouse_cb = HOOKPROC(_mouse_proc)
_kbd_cb = HOOKPROC(_kbd_proc)
_hooks = {}


class _LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", w.UINT), ("dwTime", w.DWORD)]


def _sys_idle_sec():
    li = _LASTINPUTINFO()
    li.cbSize = ctypes.sizeof(li)
    if not user32.GetLastInputInfo(ctypes.byref(li)):
        return None
    return max(0.0, (ctypes.windll.kernel32.GetTickCount() - li.dwTime) / 1000.0)


def _install_hooks():
    """装/重装钩子。低级钩子的回调一旦超过系统 LowLevelHooksTimeout，Windows 会静默摘掉钩子
    且不通知进程——只能自己发现「系统有输入、我这没事件」再装回去。"""
    for h in list(_hooks.values()):
        try:
            user32.UnhookWindowsHookEx(h)
        except Exception:
            pass
    _hooks.clear()
    h1 = user32.SetWindowsHookExW(WH_MOUSE_LL, _mouse_cb, None, 0)
    h2 = user32.SetWindowsHookExW(WH_KEYBOARD_LL, _kbd_cb, None, 0)
    _hooks.update(mouse=h1, kbd=h2)
    _log("装钩子 mouse=%s kbd=%s pid=%d" % (bool(h1), bool(h2), os.getpid()))
    return bool(h1) and bool(h2)


def _rearm_if_dead():
    """系统最近有输入、但本进程事件计数 8 秒没动 → 钩子已死，重装。"""
    now = time.time()
    cnt = state["count_any"]
    if cnt != _rearm_if_dead.last_cnt:
        _rearm_if_dead.last_cnt, _rearm_if_dead.last_t = cnt, now
        return False
    if now - _rearm_if_dead.last_t < 8:
        return False
    idle = _sys_idle_sec()
    if idle is None or idle > 8:
        _rearm_if_dead.last_t = now
        return False
    _log("钩子 8s 没收到事件但系统 8s 内有输入（idle=%.1fs）→ 重装" % idle)
    ok = _install_hooks()
    _rearm_if_dead.last_t = now
    return ok


_rearm_if_dead.last_cnt = 0
_rearm_if_dead.last_t = 0.0


def _writer():
    """独立线程：每秒写一次 user_idle.json（闸门.py 读它）。"""
    while True:
        try:
            _rearm_if_dead()
            now = time.time()
            data = {
                "idleSec": round(max(0.0, now - state["last_real"]), 3),
                "at": int(now * 1000),
                "real": state["count_real"],
                "any": state["count_any"],
                "up": round(now - state["started"], 1),
            }
            os.makedirs(os.path.dirname(IDLE_FILE), exist_ok=True)
            tmp = IDLE_FILE + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
            os.replace(tmp, IDLE_FILE)   # 原子写，闸门那边永远不会读到半个文件
        except Exception:
            pass
        time.sleep(1.0)


def main():
    once = "--once" in sys.argv
    user32.SetProcessDPIAware()   # 不设的话事件坐标是逻辑坐标，和我们其它进程不一致
    if not _install_hooks():
        _log("装钩子失败 err=%s" % ctypes.get_last_error())
        print(json.dumps({"ok": False, "why": "SetWindowsHookEx 失败"}, ensure_ascii=False))
        return 1
    h_mouse, h_kbd = _hooks["mouse"], _hooks["kbd"]
    if not once:
        threading.Thread(target=_writer, daemon=True).start()

    if once:
        t0 = time.time()
        msg = w.MSG()
        while time.time() - t0 < 3.0:
            if user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
            time.sleep(0.01)
        user32.UnhookWindowsHookEx(h_mouse)
        user32.UnhookWindowsHookEx(h_kbd)
        print(json.dumps({"ok": True, "any": state["count_any"], "real": state["count_real"],
                          "idle_real": round(time.time() - state["last_real"], 2)}, ensure_ascii=False))
        return 0

    msg = w.MSG()
    try:
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
    finally:
        user32.UnhookWindowsHookEx(h_mouse)
        user32.UnhookWindowsHookEx(h_kbd)
        _log("钩子已释放")
    return 0


if __name__ == "__main__":
    sys.exit(main())
